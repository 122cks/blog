"""포포몬 인증 파싱 -> 체험단 시트 웹훅 전송.

포포몬은 네이버 로그인 플랫폼이라 브라우저 로그인 시도를 하지
않는다(2026-12-21 사용자 지시). 사용자가 네이버 로그인된 PC
크롬에서 복사한 Cookie 값을 저장소 비밀값 POPOMON_AUTH로 받아
Cookie 헤더로만 사용한다. 값은 코드·로그에 남기지 않고 쿠키
이름만 로그에 남긴다. 비밀값이 없으면 config_missing으로
parseStatus만 전송하고 중단한다. 임시비밀번호 화면(isTemp)으로
떨어지면 세션 만료로 보고 즉시 중단·재시도하지 않으며, 신청
0건으로 기록하지 않는다.

- 신청 목록: 지원현황 URL /next/mycampaign 으로 고정한다
  (2026-12-21 확인). 메인·마이페이지에서 라벨 링크를 탐색하지
  않고 이 경로 1개만 직접 연다. 그 외 경로 추측·후보 순회는
  하지 않으며, 내용 근거가 없으면 신청 0건으로 기록하지 않고
  확인불가로 분리한다.
- 비고: 목록 주소 미확인이라 메인 카드 수집. 메인은 Next.js라
  카드가 SSR <a>가 아닌 RSC 페이로드에만 있을 수 있어 평문 href
  -> RSC "href":"..." -> 맨 캠페인 경로 순으로 추출한다. 메인
  카드 0건이면 메인 응답의 실제 캠페인 목록 링크 1개만 검색
  상한 안에서 추가로 열고(경로 추측 없음), 그래도 스캔 0건이면
  추출 실패 의심으로 not_found 기록한다(ok·실제 없음 아님).
- 후보 기준: 블로그 방문형만, 포함 지역(서울 강서/영등포·부천
  원미 제외·김포·고양·인천 제외구 제외) 경쟁률 5:1 이상 또는
  신청 300명 이상 = 후보, 지역 밖 서울·경기·인천 20:1 이상 =
  추천, 기준 통과 없으면 플랫폼별 최소 1건 추천.
- 후보 스캔 진단: 목록에서 실제로 스캔한 카드 수와 지역·경쟁률·
  채널 등 탈락 사유별 건수를 parseStatus 사유와 counts에 남긴다
  (리뷰노트와 동일). 후보 0건이 실제 없음인지 카드 추출 실패인지
  스캔 0건 여부로 구분하기 위함이며, 추가 접속은 하지 않는다.
- 실행 창: 평일 03:00·12:00 / 주말 06:00·13:00 KST부터 45분. 수동 검증은 POPOMON_FORCE_RUN=1.
- 검색 최대 4회, 상세 최대 8건, 간격 8초. 타임아웃 연결 15초·
  응답 90초, 재시도 없이 즉시 중단·기록. 429·403·제한·캡차는
  즉시 중단·재시도 없음.
"""
import html
import os
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urljoin

import json
import requests

from candidate_filter_common import (
    cap_candidates, gem_first, is_easy_gem,
    is_non_food, regions_for_now, rotate)

BASE_URL = "https://popomon.com"
WEBHOOK_URL = os.environ.get("APPS_SCRIPT_WEBHOOK_URL", "").strip()
AUTH_RAW = os.environ.get("POPOMON_AUTH", "").strip()
AUTH_ENV_NAME = "POPOMON_AUTH"
FORCE_ENV_NAME = "POPOMON_FORCE_RUN"
PLATFORM_NAME = "포포몬"

SCHEDULE_WEEKDAY_KST = ((3, 0), (12, 0))
SCHEDULE_WEEKEND_KST = ((6, 0), (13, 0))
SCHEDULE_WINDOW_MINUTES = 45
MAX_SEARCH_CALLS = 4
MAX_DETAIL_CALLS = 8
REQUEST_DELAY = 8.0

# 화면은 목록을 JSON 주소로 따로 불러온다(2026-12-29 화면 요청 확인).
# pageNum은 쪽 번호가 아니라 시작 위치라 12씩 늘린다. 마감 임박순이라
# 모든 캠페인이 마감 전에 한 번은 앞쪽에 온다.
_LIST_API = ("/api_p/campaign/fetch_getcampaignlist?searchAlign=deadline"
             "&bigRecruitType=Lvisiting&recruitType=visiting"
             "&interestsFilter=RESTAURANT")


def _list_api_url(regions, start):
    return (_LIST_API + "".join(
        "&regionFilter[]=" + quote(r) for r in regions)
        + f"&pageNum={start}&snsSubFilter=")


_REGION_GROUPS = regions_for_now(
    [("강서·영등포", ("서울 > 강서구", "서울 > 영등포구")),
     ("부천", ("경기 > 부천시",))],
    [("부평·계양·서해", ("인천 > 부평구", "인천 > 계양구", "인천 > 서해구")),
     ("김포·고양", ("경기 > 김포시", "경기 > 고양시"))])
SEARCH_URLS = [(f"{name} {start + 1}번째부터", _list_api_url(regions, start))
               for name, regions in _REGION_GROUPS for start in (0, 12)]
# 포포몬은 Next.js(/next/mycampaign)라 메인 카드가 SSR <a>가 아니라
# RSC 페이로드(\"href\":\"/next/campaign/123\")에만 있을 수 있다.
# 평문 href만 보면 스캔 0건이 되므로(2026-12-21 강제 실행) www·
# 복수형(campaigns)·따옴표 없는 href까지 넓히고, 그래도 0건이면
# RSC 정규화본에서 "href":"..."와 맨 경로를 순서대로 찾는다.
CARD_LINK_RE = re.compile(
    r"""href\s*=\s*["']?((?:https?://(?:www\.)?popomon\.com)?"""
    r"""/(?:next/)?campaigns?/(\d+)[^\s"'<>]*)""")
_RSC_CARD_LINK_RE = re.compile(
    r'''"href"\s*:\s*"((?:https?://(?:www\.)?popomon\.com)?'''
    r'''/(?:next/)?campaigns?/(\d+)[^"]*)"''')
_BARE_CARD_LINK_RE = re.compile(
    r"""(?<![\w/-])((?:https?://(?:www\.)?popomon\.com)?"""
    r"""/(?:next/)?campaigns?/(\d+)(?:[?#][^\s"'<>]*)?)""")
CARD_CLASS_MARKER = ""

INCLUDE_TOKENS = ["인천", "부천", "김포", "고양", "일산", "강서", "마곡",
                  "화곡", "발산", "영등포", "여의도", "문래"]
EXCLUDE_TOKENS = ["연수", "송도", "강화", "미추홀", "남동", "영종", "검단",
                  "원미", "종로", "용산", "천호", "광진", "성북", "동작",
                  "서초", "강남", "은평"]
EXCLUDE_TYPES = ["배송", "재택", "기자단", "릴스", "클립", "인스타",
                 "유튜브", "구매평", "제품", "페이백"]
INCLUDE_TOKENS += ["등촌", "가양", "방화", "우장산", "까치산", "신길", "당산", "양평동", "부평", "계양", "청라", "검암", "가정동", "석남", "송내", "소사", "범박", "옥길", "역곡", "원종", "고강", "구래", "풍무", "사우", "걸포", "운양", "화정", "마두", "정발산", "주엽", "행신", "원흥", "삼송", "덕양"]
EXCLUDE_TOKENS += ["주안", "용현", "학익", "구월", "간석", "만수", "동춘", "옥련", "운서", "당하", "논현", "상동", "중동", "춘의", "심곡", "도당", "약대"]
EXCLUDE_TYPES += ["숏폼", "틱톡", "쇼츠", "스레드", "페이스북"]
RESTRICTION_PHRASES = ["비정상적인 접근", "자동입력 방지", "보안문자",
                       "captcha", "Too Many Requests"]
LOGIN_MARKERS = ["/login"]

STOP = False
LAST_REQUEST_AT = 0.0
LAST_FINAL_URL = ""
PARSE_STARTED_AT = ""
STOP_KIND = ""
STOP_REASON = ""


def kst_now():
    return datetime.now(timezone(timedelta(hours=9)))


# --- improve5 공통 견고성 헬퍼 (2026-12-20) ---
_WEBHOOK_ATTEMPTED = False


def _to_int(v):
    """'1,234'·'12명'·12.0·None을 int/None으로. 실패하면 None(크래시 방지)."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return int(v)
    m = re.search(r"-?[\d,]+", str(v))
    if not m:
        return None
    try:
        return int(m.group(0).replace(",", ""))
    except ValueError:
        return None


def _s(v):
    return "" if v is None else str(v).strip()


def _registrable(host):
    host = (host or "").lower().strip(".")
    try:
        host = host.encode("idna").decode("ascii")
    except Exception:
        pass
    parts = host.split(".")
    if len(parts) >= 3 and ".".join(parts[-2:]) in (
            "co.kr", "or.kr", "ne.kr", "go.kr", "ac.kr", "re.kr"):
        return ".".join(parts[-3:])
    return ".".join(parts[-2:]) if len(parts) >= 2 else host


def _same_site_url(url, base=None):
    """인증 헤더를 보낼 수 있는 같은 사이트(등록 도메인) 주소인지."""
    from urllib.parse import urlsplit
    try:
        u = urlsplit(url or "")
        b = urlsplit(base or globals().get("BASE_URL", ""))
    except Exception:
        return False
    if u.scheme not in ("http", "https") or not u.hostname:
        return False
    if not b.hostname:
        return False
    return _registrable(u.hostname) == _registrable(b.hostname)


def _is_login_url(url):
    """경로 구간이 login/signin일 때만 로그인으로 본다(?next=/login 오탐 방지)."""
    from urllib.parse import urlsplit
    try:
        path = urlsplit(url or "").path.lower()
    except Exception:
        return False
    segs = [s for s in re.split(r"[/._-]", path) if s]
    return ("login" in segs or "signin" in segs
            or ("sign" in segs and "in" in segs))


def _fix_encoding(res):
    """선언된 charset은 존중하고, 없을 때만 UTF-8 시도 후 추정한다.

    기존 코드는 apparent_encoding으로 선언 charset까지 덮어써
    EUC-KR 페이지를 깨뜨릴 수 있었고, 제한 문구 검사보다 늦게
    인코딩을 바꿔 한글 문구 검사가 빗나갈 수 있었다.
    """
    try:
        enc = (getattr(res, "encoding", None) or "").lower()
        if enc and enc not in ("iso-8859-1", "latin-1", "ascii"):
            return
        content = getattr(res, "content", b"") or b""
        try:
            content[:200000].decode("utf-8")
            res.encoding = "utf-8"
        except Exception:
            res.encoding = getattr(res, "apparent_encoding", None) or "cp949"
    except Exception:
        pass


_CAPTCHA_CHALLENGE_MARKERS = (
    "cf-challenge", "challenge-platform", "/cdn-cgi/challenge",
    "just a moment", "checking your browser", "verify you are human",
    "are you a robot", "complete the captcha", "enter the captcha",
    "captcha를 입력", "캡차를 입력", "캡차 입력", "사람인지 확인",
    "로봇인지 확인", "unusual traffic")


def _captcha_is_challenge(text):
    """'captcha' 문구 단독은 오탐 의심, 실제 챌린지만 True."""
    low = (text or "").lower()
    if any(m in low for m in _CAPTCHA_CHALLENGE_MARKERS):
        return True
    if any(m in low for m in ("g-recaptcha", "h-captcha", "cf-turnstile")):
        visible = re.sub(r"<(script|style)\b[^>]*>.*?</\1>", " ",
                         text or "", flags=re.I | re.S)
        visible = re.sub(r"<[^>]+>", " ", visible)
        if len(re.sub(r"\s+", " ", visible).strip()) < 300:
            return True
    return False


def _follow_redirects(session, res, url, label):
    """리다이렉트를 직접 따라가며 외부 도메인으로 인증 헤더가 새지 않게 한다.

    requests는 수동 Cookie/Authorization 헤더를 교차 도메인
    리다이렉트에도 그대로 실어 보낼 수 있다. 같은 사이트만
    최대 5회 따라가고, 외부 로그인은 인증 만료로, 그 외 외부
    이동은 중단 없이 빈 결과로 처리한다(호출부가 "" 반환).
    """
    from urllib.parse import urljoin
    seen = {url}
    for _ in range(5):
        if getattr(res, "status_code", 0) not in (301, 302, 303, 307, 308):
            return res
        loc = ""
        try:
            loc = res.headers.get("Location", "") or ""
        except Exception:
            loc = ""
        if not loc:
            return res
        target = urljoin(getattr(res, "url", "") or url, loc)
        if target in seen:
            mark_stop("error", f"{label} 리다이렉트 루프 감지")
            print(f"{label} 리다이렉트 루프 -> 중단", flush=True)
            return None
        seen.add(target)
        if not _same_site_url(target):
            if _is_login_url(target) or "oauth" in target.lower():
                mark_stop("auth_expired",
                          f"{label} 외부 로그인으로 이동 -> 인증 만료 추정")
                print(f"{label} 외부 로그인으로 이동 -> 인증 만료 추정, 중단",
                      flush=True)
            else:
                print(f"{label} 외부 주소로 이동해 따라가지 않습니다"
                      "(인증 헤더 보호).", flush=True)
            return None
        try:
            res = session.get(target, timeout=(15, 90),
                              allow_redirects=False)
        except Exception as exc:
            kind = "timeout" if type(exc).__name__.endswith("Timeout") \
                else "error"
            mark_stop(kind, f"{label} 리다이렉트 요청 실패"
                            f"({type(exc).__name__})")
            print(f"{label} 리다이렉트 요청 실패({type(exc).__name__}) "
                  "-> 중단", flush=True)
            return None
        if "LAST_REQUEST_AT" in globals():
            globals()["LAST_REQUEST_AT"] = time.time()
    mark_stop("error", f"{label} 리다이렉트 5회 초과")
    print(f"{label} 리다이렉트 5회 초과 -> 중단", flush=True)
    return None


# 신청 대기 계열 표식(2026-12-22): 대기중·심사중·선정대기·신청완료·
# 접수완료 등은 선정 전 신청 상태이므로 신청중으로 흡수한다. 단
# '리뷰 심사중'·'체험 대기중'처럼 선정 후 단계일 수 있는 접두어가
# 붙으면 흡수하지 않고 상태 확인불가+진단 토큰으로 남긴다. 긴 표식을
# 앞에 둬 '선정대기'가 '선정'으로, '신청완료'가 '완료'(등록완료)로
# 오판되지 않게 한다.
_PENDING_STATUS_LABELS = ("선정대기중", "선정대기", "발표대기중", "발표대기",
                          "결과대기중", "결과대기", "심사대기중", "심사대기",
                          "신청접수완료", "접수완료", "신청완료",
                          "심사중", "검토중", "접수중", "대기중")
_STATUS_LABELS = ("미선정", "미당첨", "리뷰등록완료", "등록완료",
                  "신청취소", "취소완료", "취소",
                  *_PENDING_STATUS_LABELS,
                  "선정완료", "선정", "당첨", "체험중", "참여중", "진행중",
                  "신청중", "종료", "완료")
_STATUS_LABEL_ALT = "|".join(
    re.escape(x) for x in sorted(_STATUS_LABELS, key=len, reverse=True))


# 카드 부속 문구(2026-12-22 강제 실행 진단): 마감일·신청자수·리뷰 링크/
# 이미지 등록 버튼은 내 신청 상태 표식이 아니다. 가보자 확인불가 토큰이
# 마감·신청 숫자, 링블이 '오늘 마감', 포블로그가 리뷰 링크·이미지 등록
# 계열로 채워져 실제 표식 유무를 가렸다. 부속 문구는 상태 판정과
# 확인불가 토큰에서 제외하되, 그것만으로 신청중/선정/등록완료로
# 단정하지 않는다(fail-closed: 표식 없으면 상태 확인불가 유지).
# 단 '리뷰(링크) 등록완료'는 실제 등록완료 표식이라 제외하지 않고,
# '이미지/사진 등록완료'는 리뷰 등록완료가 아니므로 제외한다.
_ACCESSORY_LINE_RES = tuple(re.compile(p) for p in (
    # 마감·기간·발표일·D-day
    r"^(오늘|내일)마감[\d:]*$",
    r"^(오늘|내일)?마감(임박|예정)?$",
    r"^(신청|모집|리뷰|후기)?마감[:：]?(d-?\d{1,3}|d-day|오늘|내일)?$",
    r"^d-?\d{1,3}(마감)?$", r"^d-day$", r"^마감까지\d{1,3}일$",
    r"^\d{1,3}일(남음|남았.*)$",
    r"^(신청|모집|리뷰|후기|체험)?(마감일?|기간)[:：]?[\d./~:-]+$",
    r"^(신청|모집|리뷰|후기)?마감\d{1,2}월\d{1,2}일$",
    r"^(선정)?발표일?[:：]?[\d./~:-]+$",
    r"^[\d./~-]+(신청|모집|리뷰|후기)?마감$",
    r"^(모집|리뷰|신청|후기)[\d./~-]+$",
    r"^d-day마감$",
    # 신청자수·모집인원 숫자
    r"^신청[\d,]+명?/모집[\d,]+명?$",
    r"^신청[\d,]+/[\d,]+명?$",
    r"^신청자[\d,]+명모집[\d,]+명$",
    r"^[\d,]+/[\d,]+명$",
    r"^[\d,]+명신청중(/[\d,]+명모집)?$",
    r"^신청중[\d,]+명$",
    r"^(신청자?|모집)[\d,]+명$",
    r"^[\d,]+명(신청|모집)$",
    r"^(신청자수|신청인원|신청현황|모집인원)[\d,]+명?"
    r"(/((모집인원|모집)[\d,]+명?))?$",
    r"^[\d,]+명신청(/?[\d,]+명모집)?$",
    # 리뷰 링크·이미지 등록 버튼/단계 (완료 표식 아님)
    r"^(리뷰|후기)(링크|url|주소)?등록(하기)?$",
    r"^(링크|url|주소)등록(하기)?$",
    r"^(이미지|사진|썸네일)등록(하기|완료)?$",
    r"^등록하기$",
    # 신청 버튼·모집 마감/종료 배지 (내 상태 아님)
    r"^신청하기$",
    r"^(신청|모집|접수)마감(완료)?$",
    r"^(신청|모집|접수)종료$",
    r"^캠페인진행중$",
))


# 한 줄에 붙어 나온 부속 문구 조합(예: 리뷰 링크 등록·이미지 등록,
# 오늘 마감 D-day)도 통째로 부속 문구로 본다. '리뷰 링크 등록완료'는
# 등록 뒤 완료가 남아 조합으로 지워지지 않으므로 실제 표식으로 남는다.
_ACCESSORY_PHRASE_RE = re.compile(
    r"(리뷰|후기)(링크|url|주소)?등록(하기)?"
    r"|(링크|url|주소)등록(하기)?"
    r"|(이미지|사진|썸네일)등록(하기|완료)?"
    r"|(오늘|내일)마감|마감(오늘|내일|임박)|d-day|등록하기")


def _is_accessory_line(line):
    """마감일·신청자수·등록 버튼 등 카드 부속 문구인지."""
    compact = re.sub(r"\s+", "", str(line or ""))
    compact = compact.strip("[]()·-|:：!！~").lower()
    if not compact:
        return True
    if any(p.match(compact) for p in _ACCESSORY_LINE_RES):
        return True
    segments = [s for s in re.split(r"[·/|]", compact) if s]
    if len(segments) > 1 and all(
            _is_accessory_line(s) for s in segments):
        return True
    return not _ACCESSORY_PHRASE_RE.sub("", compact).strip("·/|")


def _explicit_status(text):
    """상태 배지/라벨로 보이는 표기만 상태로 인정한다.

    가이드 문장 속 '선정 시', '취소 시 패널티' 같은 단어를
    신청 상태로 오판하지 않기 위함이다. '신청 완료'·'선정 대기중'처럼
    띄어 쓴 배지도 공백을 지워 같은 표식으로 본다.
    """
    t = text or ""
    for line in t.splitlines():
        s = line.strip().strip("[]()·- ")
        s = re.sub(r"^(상태|진행상태|신청상태)\s*[:：]?\s*", "", s)
        compact = re.sub(r"\s+", "", s)
        if _is_accessory_line(compact):
            continue
        for label in _STATUS_LABELS:
            if compact == label:
                return label
            if compact.endswith(label) and len(compact) <= len(label) + 40:
                prefix = compact[:-len(label)]
                if re.search(r"안내|예정|가능|정책|후$|시$", prefix):
                    continue
                if label in _PENDING_STATUS_LABELS and \
                        re.search(r"리뷰|체험|방문", prefix):
                    continue
                # 부속 문구의 접미사 오판 방지: 이미지 등록완료·체험완료·
                # 신청마감완료는 리뷰 등록완료가 아니고, '30명 신청중'은
                # 신청자수이며, 모집종료·캠페인 진행중은 내 상태가 아니다.
                if label in ("등록완료", "완료") and re.search(
                        r"이미지|사진|썸네일|체험|방문|마감|모집", prefix):
                    continue
                if label == "신청중" and re.search(r"명|\d", prefix):
                    continue
                if label == "종료" and re.search(
                        r"(모집|신청|접수)$", prefix):
                    continue
                if label == "진행중" and re.search(r"캠페인|모집", prefix):
                    continue
                return label
    compact_t = re.sub(r"\s+", "", t)
    m = re.search(r"\[(" + _STATUS_LABEL_ALT + r")\]", compact_t)
    if m:
        return m.group(1)
    m = re.search(r"(?:상태|진행상태|신청상태)[:：]("
                  + _STATUS_LABEL_ALT + r")", compact_t)
    return m.group(1) if m else ""

def _type_excluded_text(head, types):
    """선택/가산점 언급(인스타 업로드 시 가산점 등)은 유형 제외로 안 본다."""
    cleaned = re.sub(r"(인스타그램|인스타|릴스|클립|유튜브|틱톡|쇼츠)"
                     r"[^\n]{0,24}(가산점|추가\s*포인트|선택|우대|가능)",
                     " ", head or "")
    return any(t in cleaned for t in types)


def _is_closed_text(head):
    return bool(re.search(
        r"모집마감|모집이\s*마감|신청\s*마감\s*완료|모집\s*마감\s*완료|"
        r"마감되었습니다|마감된\s*캠페인|접수\s*마감|캠페인\s*종료|"
        r"종료되었습니다|모집종료|신청종료|마감\s*완료|접수\s*종료|"
        r"모집\s*완료(?!\s*(?:후|되면|시))", head or ""))


# --- 제공·신청마감 빈칸 사유·마감 경과 제외·제공 추출 보강 (2026-12-24) ---
# 양문숯불갈비(디너의여왕) 사례: 제공·신청마감이 빈칸인 채 마감 지난
# 후보가 리스트에 실렸다. 빈칸 사유를 5종으로 구분해 payload에 싣고,
# 날짜 기준 마감 경과 후보는 판정 앞단과 상세 enrich 뒤에 제외한다.
# 접속 횟수·상한·간격은 바꾸지 않는다.
_OFFER_MONEY_RE = re.compile(
    r"(?:₩|￦)\s*[\d,]+"
    r"|\d[\d,]*\s*(?:만\s*\d\s*천|천|만)?\s*원"
    r"|\d+\s*만\s*(?:상당|원어치)")
_OFFER_GOOD_TEXT_RE = re.compile(
    _OFFER_MONEY_RE.pattern
    + r"|식사권|이용권|체험권|세트|인분|코스|무료|상품권|금액권|자유이용")
_OFFER_LABEL_RE = re.compile(
    r"제공\s*(?:내역|내용|혜택|상품)|협찬\s*상품|진행\s*옵션|리뷰\s*정보|"
    r"체험\s*(?:상품|내역|내용)|지원\s*내역|단독\s*제공|혜택")
_APPLY_DEADLINE_KEYWORDS = [
    "신청 기간", "신청기간", "모집 기간", "모집기간", "접수 기간",
    "접수기간", "신청 마감", "모집 마감", "접수 마감", "마감"]


def _today_kst():
    fn = globals().get("kst_now") or globals().get("get_kst_now")
    if fn:
        return fn().date()
    return datetime.now(timezone(timedelta(hours=9))).date()


def _deadline_date_value(v, today=None):
    """ISO/M/D/M월 D일 표기를 date로. 연도 없으면 오늘과 가장 가까운 연도.

    '12/23'은 12/24에 어제(경과), '1/5'는 12/24에 내년 1/5(유효)로
    읽는다. 날짜로 읽을 수 없으면 None(미확인 후보는 제외하지 않음).
    """
    s = str(v or "").strip()
    if not s:
        return None
    today = today or _today_kst()
    m = re.search(r"(20\d{2})[-./년]\s*(\d{1,2})[-./월]\s*(\d{1,2})", s)
    if m:
        try:
            return datetime(int(m.group(1)), int(m.group(2)),
                            int(m.group(3))).date()
        except ValueError:
            return None
    m = re.fullmatch(r"(\d{1,2})[-./월]\s*(\d{1,2})일?", s)
    if not m:
        return None
    best = None
    for y in (today.year - 1, today.year, today.year + 1):
        try:
            d = datetime(y, int(m.group(1)), int(m.group(2))).date()
        except ValueError:
            continue
        if best is None or abs((d - today).days) < abs((best - today).days):
            best = d
    return best


def _loose_apply_deadline(text):
    """'12.23 마감'·'신청 ~12/23' 같은 느슨한 신청 마감 표기 -> M/D."""
    for line in str(text or "").splitlines():
        if re.search(r"리뷰|후기", line) and not re.search(
                r"신청|모집|접수", line):
            continue
        m = re.search(r"(?<!\d)(\d{1,2})[./](\d{1,2})\s*(?:일)?\s*마감",
                      line)
        if not m and re.search(r"신청|모집|접수|마감", line):
            m = re.search(r"[~\-–—]\s*(\d{1,2})[./](\d{1,2})(?!\d)", line)
        if m:
            try:
                datetime(2028, int(m.group(1)), int(m.group(2)))
            except ValueError:
                continue
            return f"{int(m.group(1))}/{int(m.group(2))}"
    return ""


def _apply_deadline_passed(value, text=""):
    """신청 마감일이 오늘보다 앞이거나 D+ 표기면 True.

    날짜 미확인(value 빈칸·해석 불가)은 False로 기존대로 포함한다.
    """
    if re.search(r"D\s*\+\s*\d|마감까지\s*-\s*\d", text or ""):
        return True
    d = _deadline_date_value(value)
    return bool(d and d < _today_kst())


def _card_apply_end_value(c):
    for k in ("apply_end", "applyEndAt", "apply_deadline"):
        if c.get(k):
            return c[k]
    text = str(c.get("text") or c.get("cardText") or "")[:1500]
    fn = globals().get("extract_deadline")
    if fn:
        v = fn(text, list(_APPLY_DEADLINE_KEYWORDS))
        if v:
            return v
    return _loose_apply_deadline(text)


def _candidate_deadline_passed(c):
    """후보 판정 앞단·상세 enrich 뒤 공통 마감 경과 검사."""
    if not isinstance(c, dict):
        return False
    text = str(c.get("text") or c.get("cardText") or "")[:600]
    if re.search(r"D\s*\+\s*\d", str(c.get("dday") or "") + " " + text):
        return True
    return _apply_deadline_passed(_card_apply_end_value(c))


def _mark_detail_result(c, text):
    """상세 조회 결과를 후보에 표시한다(빈 응답이면 checked를 세우지 않음).

    제공·신청마감·리뷰마감 문구가 상세에 있었는지(hint)를 함께 남겨
    빈칸 사유를 '추출 실패'와 '미표시'로 구분한다.
    """
    if not isinstance(c, dict):
        return False
    if not str(text or "").strip():
        c["_detail_empty"] = True
        c.pop("_detail_checked", None)
        c["_detail_offer_hint"] = c["_detail_apply_hint"] = False
        c["_detail_review_hint"] = False
        return False
    text = str(text)
    c["_detail_checked"] = True
    c["_detail_empty"] = False
    c["_detail_offer_hint"] = bool(
        _OFFER_LABEL_RE.search(text)
        or re.search(_OFFER_MONEY_RE.pattern
                     + r"|식사권|이용권|체험권|상품권|금액권", text))
    c["_detail_apply_hint"] = bool(re.search(
        r"신청\s*(?:기간|마감)|모집\s*(?:기간|마감)|접수\s*(?:기간|마감)"
        r"|마감까지|D\s*[-+]\s*\d|\d{1,2}[./]\d{1,2}\s*(?:일)?\s*마감",
        text))
    c["_detail_review_hint"] = bool(re.search(
        r"리뷰\s*(?:기간|등록|마감)|후기\s*마감|콘텐츠\s*등록"
        r"|포스팅\s*(?:기간|마감|등록)", text))
    return True


def _missing_reason(c, value, hint_key):
    """빈칸 사유 5종 구분. 값이 있으면 빈 문자열."""
    if value:
        return ""
    c = c if isinstance(c, dict) else {}
    if c.get("_detail_empty"):
        return "상세 빈 응답"
    if c.get("_detail_checked"):
        return ("추출 실패(상세에 문구 있음)" if c.get(hint_key)
                else "미표시(상세에 없음)")
    stopped = globals().get("STOP") or globals().get("STOP_REQUESTS")
    return "상세 미조회(중단)" if stopped else "상세 미조회(상한)"


def _benefit_value(c):
    raw = c.get("offer") or c.get("benefit", "")
    fn = globals().get("clean_offer_value")
    if fn:
        return fn(raw)
    return str(raw or "").split("\n")[0].strip()


def _offer_candidate_value(cand):
    """제공 후보 한 줄 정리. 신청/마감 동행 줄은 제공 부분만 분리한다."""
    v = re.sub(r"\s+", " ", str(cand or "")).strip(" :/-·|")
    if not v:
        return ""
    # '8만원 체험권 · 신청 마감 12/23' -> 앞부분, '신청 마감 12/23 ·
    # 8만원 체험권' -> 뒷부분만 제공으로 본다.
    v = re.sub(r"^(?:신청|모집|접수|마감)[^·|,]*[·|,]\s*", "", v).strip()
    v = re.sub(r"[·|/,]?\s*(?:신청|모집|접수)\s*(?:기간|마감)?\b.*$",
               "", v).strip(" :/-·|")
    v = re.sub(r"[·|/,]?\s*마감(?:까지)?\b.*$", "", v).strip(" :/-·|")
    if not v or re.fullmatch(r"[\d,./:~\- ]+", v) or re.fullmatch(
            r"(?:제공\s*(?:내역|내용|혜택|상품)|리뷰\s*정보|"
            r"체험\s*(?:상품|내역|내용)|협찬\s*상품|진행\s*옵션|"
            r"지원\s*내역|단독\s*제공|혜택)", v):
        return ""
    if re.search(r"키워드|가이드|필수\s*확인", v) or re.match(
            r"(?:체험\s*시간|가능\s*시간|방문\s*시간|운영\s*시간|연락처|"
            r"주소|위치|예약|리뷰\s*(?:기간|마감)|신청\s*기간|모집\s*기간)\b",
            v) or re.fullmatch(
            r"(?:월|화|수|목|금|토|일|평일|주말|매일)?"
            r"[\s~\-·,/월화수목금토일]*\d{1,2}:\d{2}\s*[~\-]\s*\d{1,2}:\d{2}",
            v):
        return ""
    fn = globals().get("clean_offer_value")
    val = fn(v) if fn else v[:200]
    return val if len(val) >= 3 else ""


def _offer_from_text(text, fallback=""):
    """상세·카드 텍스트에서 제공 추출(라벨 변형·금액 표기·동행 줄 분리).

    라벨: 제공 내역/내용/혜택/상품, 리뷰 정보, 체험 내용, 지원내역,
    단독 제공, 혜택(짧은 라벨 줄만). 금액: 5천원·3만5천원·₩80,000·
    8만 상당. 라벨이 없으면 신청/마감 동행 줄과 '제공'으로 끝나는
    줄에서 찾는다.
    """
    lines = [l.strip() for l in str(text or "").splitlines() if l.strip()]
    for i, line in enumerate(lines):
        m = _OFFER_LABEL_RE.search(line)
        if not m:
            continue
        if m.group(0).replace(" ", "") == "혜택" and len(line) > 14 \
                and ":" not in line and "：" not in line:
            continue  # 가이드 문장 속 '혜택'은 제공 라벨이 아니다
        rest = line[m.end():].strip(" :/-")
        for cand in ([rest] if rest else []) + lines[i + 1:i + 4]:
            val = _offer_candidate_value(cand)
            if val:
                return val
    for line in lines:
        if re.search(r"신청|모집|접수|마감", line) \
                and _OFFER_GOOD_TEXT_RE.search(line):
            val = _offer_candidate_value(line)
            if val and len(val) <= 50 and not val.startswith("[") \
                    and _OFFER_GOOD_TEXT_RE.search(val):
                return val
    for line in lines:
        if re.search(r"제공\s*$", line) and _OFFER_GOOD_TEXT_RE.search(line):
            val = _offer_candidate_value(line)
            if val:
                return val
    fn = globals().get("clean_offer_value")
    return fn(fallback) if fn else str(fallback or "").split("\n")[0].strip()



def _clean_cookie_header(raw):
    """Cookie: 접두사(대소문자 무관)·감싼 따옴표·개행을 제거한다."""
    v = (raw or "").strip().strip("'\"").strip()
    v = re.sub(r"(?i)^cookie\s*:\s*", "", v)
    v = v.replace("\r", " ").replace("\n", " ").strip().strip("'\"").strip()
    return v.rstrip(";").strip()


def _card_dday_days(text):
    m = re.search(r"D\s*-\s*(\d{1,3})\b", text or "")
    if m:
        return int(m.group(1))
    if re.search(r"D\s*-\s*day|오늘\s*마감", text or "", re.I):
        return 0
    if re.search(r"내일\s*마감", text or ""):
        return 1
    if re.search(r"모레\s*마감", text or ""):
        return 2
    m = re.search(r"마감까지\s*(\d{1,3})\s*일", text or "")
    if m:
        return int(m.group(1))
    m = re.search(r"(\d{1,3})\s*일\s*후\s*마감", text or "")
    return int(m.group(1)) if m else 999


def _applied_blank_count(items):
    return sum(1 for it in items if it.get("link") and (
        not it.get("benefit") or not it.get("reviewEndAt")
        or not it.get("businessGuide") or not it.get("keywords")
        or not it.get("contact") or not it.get("possibleTime")))



_BROKEN_NAME_RE = re.compile(
    r"<|>|&(?:lt|gt|quot|amp|#\d+);"
    r"|\b(?:class|href|style|id|onclick|src)\s*=", re.I)


def _is_broken_name(name):
    """HTML 태그·엔티티·속성 조각이 섞인 업체명인지 여부."""
    return bool(_BROKEN_NAME_RE.search(str(name or "")))


def _sanitize_name(raw, limit=80):
    """업체명/지역/제공에서 태그·엔티티·속성 조각을 걷어낸다.

    이중 이스케이프(&amp;lt;span...&amp;gt;)와 title 속성 속
    이스케이프된 태그가 업체명으로 새는 것을 막는다. 걷어낸 뒤에도
    깨진 조각이 남으면 빈 문자열을 돌려 후보에서 제외한다
    (fail-closed: 깨진 업체명 행을 새로 만들지 않는다).
    """
    s = str(raw or "")
    for _ in range(3):
        prev = s
        s = html.unescape(s)
        s = re.sub(r"<[^>]*>", " ", s)
        if s == prev:
            break
    # JSON/RSC 문자열 꼬리("...","children":...)와 속성 조각 제거
    s = re.split(r'"\s*[,}\]]', s)[0]
    s = re.sub(r"\b(?:class|href|style|id|onclick|title|alt|src)\s*=\s*"
               r"(?:\"[^\"]*\"|'[^']*'|[^\s>]+)", " ", s, flags=re.I)
    s = re.sub(r"</?[a-zA-Z][^>]*$", " ", s)  # 닫히지 않은 태그 꼬리
    s = re.sub(r"\s+", " ", s).strip(" \t\r\n\"'>")
    if len(s) < 2 or _is_broken_name(s):
        return ""
    if s in ("블로그", "방문형", "배송형", "기자단", "인스타", "릴스",
             "클립", "유튜브", "맛집", "카페", "뷰티", "생활", "제품",
             "서비스", "신청하기", "모집", "마감"):
        return ""  # 채널·카테고리 단어만으로는 업체명이 아니다
    return s[:limit].rstrip()


def _merge_cards(old, new):
    """중복 카드 병합: 신청자수·명시 상태·긴 업체명/제공을 우선한다."""
    def score(c):
        # 깨진 HTML 업체명은 길어도 정상 업체명을 이기지 못한다.
        clean_name = _sanitize_name(c.get("name") or "")
        return (1 if _explicit_status(c.get("text") or "") else 0,
                1 if c.get("applicants") is not None else 0,
                1 if clean_name else 0, len(clean_name),
                len(c.get("offer") or ""))
    keep, other = (new, old) if score(new) > score(old) else (old, new)
    for k, v in other.items():
        if not keep.get(k) and v:
            keep[k] = v
    keep["name"] = (_sanitize_name(keep.get("name") or "")
                    or _sanitize_name(other.get("name") or ""))
    keep["region"] = (_sanitize_name(keep.get("region") or "")
                      or _sanitize_name(other.get("region") or ""))
    keep["nameRecovered"] = bool(keep.get("nameRecovered")
                                 or other.get("nameRecovered"))
    keep["nameBroken"] = bool(not keep["name"]
                              and (keep.get("nameBroken")
                                   or other.get("nameBroken")))
    if other.get("text") and other["text"] not in (keep.get("text") or ""):
        # 상태 배지/신청자수가 한쪽에만 있을 수 있어 텍스트를 합친다.
        keep["text"] = ((keep.get("text") or "") + "\n"
                        + other["text"])[:6000]
    return keep



def mark_stop(kind, reason):
    global STOP, STOP_KIND, STOP_REASON
    STOP = True
    if not STOP_KIND:
        STOP_KIND, STOP_REASON = kind, reason


# --- 2026-12-24 개선 1·5·6 공통 헬퍼 ---
# 1) 타임아웃은 재시도 없이 즉시 중단·기록한다(스킬 무재시도 통일).
# 5) 신청중 행 신청자수·경쟁률은 이미 연 상세/후보의 최신값으로
#    갱신하되 빈값으로 기존 실제값을 덮지 않는다. 선정 상세에서는
#    포스팅 가이드도 같은 상세에서 함께 뽑는다(추가 요청 없음).
# 6) 조회 기록에 예정 슬롯이 남게 parseStatus.slot을 채우고, 상태
#    확인불가 카드는 본 표식 후보 토큰을 진단으로 남긴다(비밀값·
#    쿠키 값은 기록하지 않는다).


def _scheduled_slot_label(started=None):
    """실행 시작 시각이 속한 예정 슬롯 표기(예: '평일 04:00 슬롯').

    창을 벗어난 실행(강제 실행·스킵)은 '예정 슬롯 창 밖'으로 구분해
    정기 회차로 오인하지 않게 한다.
    """
    try:
        now = started
        if isinstance(now, str):
            now = datetime.fromisoformat(now) if now else None
        if now is None:
            _fn = globals().get("kst_now") or globals().get("get_kst_now")
            now = _fn() if _fn else None
        if now is None:
            return ""
        weekday = (globals().get("SCHEDULE_WEEKDAY_KST")
                   or globals().get("REVIEWNOTE_SCHEDULE_WEEKDAY_KST") or ())
        weekend = (globals().get("SCHEDULE_WEEKEND_KST")
                   or globals().get("REVIEWNOTE_SCHEDULE_WEEKEND_KST") or ())
        window = (globals().get("SCHEDULE_WINDOW_MINUTES")
                  or globals().get("REVIEWNOTE_SCHEDULE_WINDOW_MINUTES") or 45)
        mins = now.hour * 60 + now.minute
        for day_offset in (0, -1):
            day = now + timedelta(days=day_offset)
            times = weekend if day.weekday() >= 5 else weekday
            cur = mins if day_offset == 0 else mins + 1440
            for h, m in times:
                if h * 60 + m <= cur < h * 60 + m + window:
                    return (f"{'주말' if day.weekday() >= 5 else '평일'} "
                            f"{h:02d}:{m:02d} 슬롯")
        return "예정 슬롯 창 밖"
    except Exception:
        return ""


def _extract_applicants_recruit(text):
    """상세 텍스트의 신청자수·모집인원 쌍(없으면 (None, None)).

    날짜(신청 12/25)와 섞이지 않게 신청/모집 라벨이 붙은 쌍만
    인정하고, 단독 라벨은 신청자수·모집인원 명시 표기만 인정한다.
    """
    t = text or ""
    pair_patterns = [
        (r"신청\s*([\d,]+)\s*명?\s*/\s*모집\s*([\d,]+)", False),
        (r"([\d,]+)\s*명\s*신청\s*/\s*([\d,]+)\s*명\s*모집", False),
        (r"신청자\s*([\d,]+)\s*명?\s*/\s*모집인원?\s*([\d,]+)", False),
        (r"신청\s*([\d,]+)\s*/\s*정원\s*([\d,]+)", False),
        (r"모집\s*([\d,]+)\s*명\s*신청\s*([\d,]+)\s*명", True),
        (r"신청\s*([\d,]+)\s*명\s*모집\s*([\d,]+)\s*명", False),
        (r"모집\s*([\d,]+)\s*명?\s*[/·,]\s*신청\s*([\d,]+)", True),
        (r"신청\s*([\d,]+)\s*/\s*([\d,]+)\s*명", False),
    ]
    for pattern, reversed_pair in pair_patterns:
        m = re.search(pattern, t)
        if not m:
            continue
        first = int(m.group(1).replace(",", ""))
        second = int(m.group(2).replace(",", ""))
        applicants, recruit = ((second, first) if reversed_pair
                               else (first, second))
        if 0 <= applicants <= 100000 and 1 <= recruit <= 10000:
            return applicants, recruit
    applicants = recruit = None
    m = re.search(r"(?:신청자수|신청인원)\s*[:：]?\s*([\d,]+)\s*명?", t)
    if m:
        applicants = int(m.group(1).replace(",", ""))
    m = re.search(r"모집인원\s*[:：]?\s*([\d,]+)\s*명?", t)
    if m:
        recruit = int(m.group(1).replace(",", ""))
    if applicants is not None and not 0 <= applicants <= 100000:
        applicants = None
    if recruit is not None and not 1 <= recruit <= 10000:
        recruit = None
    return applicants, recruit


def _refresh_pending_counts(item, applicants, recruit):
    """신청중 항목의 신청자수·경쟁률을 최신값으로 갱신한다.

    빈값(None)으로 기존 실제값을 덮지 않고, 선정 이후 항목은
    건드리지 않는다(신청자수는 선정 시점 값 유지). 경쟁률은
    신청/모집이 모두 있을 때만 다시 계산한다.
    """
    if str(item.get("status", "")) != "신청중":
        return False
    changed = False
    if applicants is not None:
        item["applicants"] = applicants
        changed = True
    if recruit:
        item["recruit"] = recruit
        changed = True
    if not changed:
        return False
    try:
        a = int(str(item.get("applicants")).replace(",", ""))
    except (TypeError, ValueError):
        a = None
    try:
        r = int(str(item.get("recruit")).replace(",", ""))
    except (TypeError, ValueError):
        r = None
    if a is not None and r:
        item["competitionRatio"] = round(a / r, 1)
    elif applicants is not None:
        # 모집인원을 모르면 옛 경쟁률을 최신값처럼 남기지 않는다
        # (웹훅은 빈값으로 기존 실제값을 덮지 않는다).
        item["competitionRatio"] = ""
    return True


def _refresh_pending_counts_from_text(item, text):
    applicants, recruit = _extract_applicants_recruit(text)
    return _refresh_pending_counts(item, applicants, recruit)


def _posting_guide_from_detail(text):
    """이미 연 상세에서 포스팅 가이드 구간만 뽑는다(체험 가이드와 분리)."""
    fn = globals().get("extract_posting_guide_detail")
    if fn is not None:
        return fn(text) or ""
    label_re = re.compile(
        r"포스팅\s*가이드|리뷰\s*작성\s*가이드|작성\s*가이드|"
        r"블로그\s*가이드|포스팅\s*안내|리뷰\s*미션|포스팅\s*미션|"
        r"리뷰\s*가이드")
    break_re = re.compile(
        r"체험\s*가이드|방문\s*가이드|키워드|리뷰\s*마감|신청\s*마감|"
        r"체험\s*시간|제공\s*내역|연락처|주소|위치|신청\s*기간|"
        r"리뷰\s*기간|체험\s*기간|예약\s*조건|가까운\s*역")
    lines = [l.strip() for l in (text or "").splitlines() if l.strip()]
    for i, line in enumerate(lines):
        if not label_re.search(line):
            continue
        parts = []
        rest = label_re.sub("", line, count=1).strip(" :：-·")
        if len(rest) >= 5:
            parts.append(rest)
        for nxt in lines[i + 1:i + 7]:
            # '키워드 3회 포함' 같은 가이드 본문 줄에서 끊지 않는다.
            if len(nxt) <= 30 and re.match(
                    r"^[\[\(【]?\s*(?:" + break_re.pattern + r")", nxt) \
                    and not re.match(r"키워드\s*\d", nxt):
                break
            parts.append(nxt)
            if sum(len(p) for p in parts) > 400:
                break
        val = " ".join(parts).strip()
        if len(val) >= 5:
            return val[:500]
    return ""



def _unknown_status_tokens(text, attr_tokens=None, limit=8):
    """확인불가 카드의 원본 상태 표식 후보(짧은 상태 관련 줄+속성 토큰).

    다음 파싱에서 매핑을 추가할 수 있게 진단으로 기록한다. 업체명·
    신청자수·날짜 줄은 빼고, 긴 숫자열은 가린다(비밀값 기록 금지).
    """
    out = []

    def add(tok):
        tok = re.sub(r"\d{4,}", "#",
                     re.sub(r"\s+", " ", str(tok or "")).strip(" []()·-|"))
        tok = tok.replace("·", "/")[:28]
        if len(tok) >= 2 and tok not in out and len(out) < limit:
            out.append(tok)

    for tok in attr_tokens or []:
        add(tok)
    kw = re.compile(r"신청|선정|대기|심사|검토|발표|진행|참여|체험|등록|"
                    r"완료|종료|취소|당첨|접수|결과|승인|반려|탈락|리뷰|"
                    r"상태|마감|선발|합격|불합격|처리|보류|확인중")
    for line in (text or "").splitlines():
        s = line.strip()
        if not s or len(s) > 28:
            continue
        if re.fullmatch(r"[\d,./:~\- ]+", s):
            continue
        if re.search(r"신청\s*[\d,]+\s*/|모집\s*[\d,]+", s):
            continue
        if _is_accessory_line(s):
            continue
        if kw.search(s) or (len(s) <= 12
                            and re.search(r"(중|완료|됨|대기)$", s)):
            add(s)
    return out or ["표식후보없음"]


def _unknown_token_summary(diags, max_chars=100):
    counts = {}
    for d in diags or []:
        for tok in d.get("tokens") or []:
            counts[tok] = counts.get(tok, 0) + 1
    parts = [f"{tok}×{n}" for tok, n in
             sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:5]]
    s = ",".join(parts)
    return s[:max_chars - 1] + "…" if len(s) > max_chars else s


def parse_status_payload(status=None, reason="", counts=None):
    # 캡차·타임아웃·인증 만료 중단은 not_found로 덮지 않는다.
    if STOP_KIND in ("restricted", "timeout", "auth_expired", "error") \
            and status in (None, "not_found"):
        status = STOP_KIND
        # 호출부가 남긴 진단(후보 스캔·탈락 사유 등)을 중단 사유로
        # 덮지 않고 함께 남긴다. 300자 절단에서도 진단이 먼저 보인다.
        if reason and STOP_REASON and STOP_REASON not in reason:
            reason = f"{reason}·중단:{STOP_REASON}"
        else:
            reason = reason or STOP_REASON
    if status is None:
        status = STOP_KIND or ("stopped" if STOP else "ok")
    _reason = reason or STOP_REASON
    if status in ("restricted", "timeout") and "다음" not in _reason:
        # 403·타임아웃은 재시도하지 않고 다음 정기 회차에 1회만
        # 확인한다(쿨다운). 조회 기록만 봐도 알 수 있게 사유에 남긴다.
        _reason = f"{_reason} (재시도 없음, 다음 정기 회차 1회 확인)"
    return {
        "platform": PLATFORM_NAME,
        "status": status,
        "reason": _reason[:300],
        "startedAt": PARSE_STARTED_AT,
        "slot": _scheduled_slot_label(PARSE_STARTED_AT or None),
        "finishedAt": kst_now().strftime("%Y-%m-%dT%H:%M:%S+09:00"),
        "forced": os.environ.get(FORCE_ENV_NAME, "").strip() == "1",
        "counts": counts or {},
    }



def _normalize_payload_link(link):
    """웹훅 parserNormalizeLink_와 같은 기준으로 링크 키를 만든다."""
    s = str(link or "").strip().lower().split("#")[0]
    s = re.sub(r"^http://", "https://", s)
    s = re.sub(r"^(https://)www\.", r"\1", s)
    if "?" in s:
        base, query = s.split("?", 1)
        kept = sorted(p for p in query.split("&") if p and not re.match(
            r"^(?:wtu_from|utm_.*|fbclid|gclid|igshid|_gl|spm|mc_cid|"
            r"mc_eid|yclid|msclkid|ref|referer|source)$",
            p.split("=")[0]))
        s = base.rstrip("/") + ("?" + "&".join(kept) if kept else "")
    else:
        s = s.rstrip("/")
    return s


def _dedupe_payload_items(items):
    """같은 캠페인 중복 행 방지(2026-12-22 248그릴 중복 사례).

    플랫폼+대상시트/채널 범위 안에서 캠페인ID와 정규화 링크를 모두
    키로 등록해, 한쪽만 ID가 있고 다른 쪽만 링크가 있는 중복도
    한 행으로 합친다(2026-12-24 공통 점검). ID·링크가 둘 다 없을
    때만 업체명+마감일 키를 쓴다. ID가 다른 같은 업체 캠페인은
    합치지 않고, 채널/대상시트가 다르면 합치지 않는다.
    상태 우선순위: 등록완료 > 선정 > 신청중.
    """
    out, by_key = [], {}

    def _rank(status):
        st = str(status or "")
        if "등록완료" in st:
            return 3
        if "선정" in st:
            return 2
        if st == "신청중":
            return 1
        return 0

    for it in items or []:
        if not isinstance(it, dict):
            out.append(it)
            continue
        scope = (str(it.get("platform") or ""),
                 str(it.get("targetSheet") or it.get("channel") or ""))
        cid = str(it.get("campaignId") or "").strip()
        link = _normalize_payload_link(it.get("link"))
        name = re.sub(r"\s+", "", str(it.get("storeName") or ""))
        keys = []
        if cid:
            keys.append(scope + ("id", cid))
        if link:
            keys.append(scope + ("link", link))
            m = re.search(r"[?&](?:cp_id|campaign_id|campaignId|number|"
                          r"idx|seq|no|id|c)=(\d{3,})", link)
            if not m:
                m = re.search(r"/(\d{3,})/?$", link.split("?")[0])
                if m and re.fullmatch(r"(19|20)\d{2}|(19|20)\d{6}",
                                      m.group(1)):
                    m = None
            if m:
                keys.append(scope + ("id", m.group(1)))
        if not keys and name:
            keys.append(scope + ("name", name,
                                 str(it.get("reviewEndAt") or ""),
                                 str(it.get("applyEndAt") or "")))
        if not keys:
            out.append(it)
            continue
        prev = None
        for k in keys:
            if k in by_key:
                prev = by_key[k]
                break
        if prev is None:
            for k in keys:
                by_key[k] = it
            out.append(it)
            continue
        for k in keys:
            by_key.setdefault(k, prev)
        for k, v in it.items():
            if v not in ("", None) and prev.get(k) in ("", None):
                prev[k] = v
        if _rank(it.get("status")) > _rank(prev.get("status")):
            prev["status"] = it["status"]
    return out

def send_webhook(session, applied_items, candidate_items, status=None,
                 reason="", counts=None, removed_applied_ids=None, applied_checked=False):
    applied_items = _dedupe_payload_items(applied_items)
    candidate_items = _dedupe_payload_items(candidate_items)
    merged = {"applied": len(applied_items),
              "candidates": len(candidate_items)}
    merged.update(counts or {})
    global _WEBHOOK_ATTEMPTED
    _saved_auth = {k: session.headers.pop(k)
                   for k in ("Cookie", "Authorization")
                   if k in session.headers}
    _WEBHOOK_ATTEMPTED = True
    if not WEBHOOK_URL.lower().startswith("https://"):
        session.headers.update(_saved_auth)
        raise ValueError("웹훅 URL이 https가 아니어서 전송 중단")
    hook = session.post(WEBHOOK_URL, json={
        "items": [],
        "appliedItems": applied_items,
        "candidateItems": candidate_items,
        "removedAppliedIds": (list(dict.fromkeys(str(x) for x in (removed_applied_ids or []) if str(x)))
                              if applied_checked else []),
        "parseStatus": parse_status_payload(status, reason, merged),
    }, timeout=60)
    session.headers.update(_saved_auth)
    hook.raise_for_status()
    print("시트 반영 결과:", hook.text[:500], flush=True)


def candidate_item(c, possible_time="", apply_end="", review_end="",
                   applied_checked=True, status="후보"):
    a, r = _to_int(c.get("applicants")), _to_int(c.get("recruit"))
    return {
        "platform": PLATFORM_NAME,
        "status": status,
        "region": _sanitize_name(c.get("region", "")),
        # 깨진 HTML 업체명은 payload에 실지 않는다. 정상 업체명이면
        # 같은 캠페인ID의 기존 깨진 행을 이 값으로 교체하라는 신호를
        # 함께 보낸다(storeNameVerified/replaceBrokenName).
        "storeName": _sanitize_name(c.get("name", "")),
        "storeNameVerified": bool(_sanitize_name(c.get("name", ""))),
        "replaceBrokenName": bool(_sanitize_name(c.get("name", ""))),
        "benefit": (globals()["clean_offer_value"](
                        _sanitize_name(c.get("offer", ""), limit=120))
                    if "clean_offer_value" in globals()
                    else _sanitize_name(c.get("offer", ""), limit=120)),
        "possibleDays": "",
        "possibleTime": possible_time,
        "impossibleDays": "",
        "applyEndAt": apply_end,
        "reviewEndAt": review_end,
        "benefitMissingReason": _missing_reason(
            c, _benefit_value(c), "_detail_offer_hint"),
        "applyEndMissingReason": _missing_reason(
            c, apply_end, "_detail_apply_hint"),
        "detailChecked": bool(c.get("_detail_checked")),
        "reviewEndMissingReason": _missing_reason(
            c, review_end, "_detail_review_hint"),
        "contact": c.get("contact", ""),
        "link": c.get("link", ""),
        "campaignId": str(c.get("campaignId", "")),
        "businessGuide": c.get("guide", ""),
        "postingGuide": c.get("postingGuide", ""),
        "keywords": c.get("keywords", ""),
        "applicants": a if a is not None else "",
        "recruit": r if r is not None else "",
        "competitionRatio": round(a / r, 1) if a is not None and r else "",
        "timeConfirmed": bool(possible_time),
        "appliedChecked": applied_checked,
        "source": "parser",
        "checkedAt": kst_now().strftime("%Y-%m-%dT%H:%M:%S+09:00"),
    }


def schedule_allowed(now):
    if os.environ.get(FORCE_ENV_NAME, "").strip() == "1":
        return True, f"KST {now:%Y-%m-%d %H:%M} 강제 실행(수동 검증)"
    weekend = now.weekday() >= 5
    times = SCHEDULE_WEEKEND_KST if weekend else SCHEDULE_WEEKDAY_KST
    label = "주말" if weekend else "평일"
    mins = now.hour * 60 + now.minute
    for h, m in times:
        if h * 60 + m <= mins < h * 60 + m + SCHEDULE_WINDOW_MINUTES or \
                h * 60 + m <= mins + 1440 < h * 60 + m + SCHEDULE_WINDOW_MINUTES:
            return True, f"KST {now:%Y-%m-%d %H:%M} 허용 ({label} {h:02d}:{m:02d} 실행)"
    allowed = ", ".join(f"{h:02d}:{m:02d}" for h, m in times)
    return False, f"KST {now:%H:%M} ({label} 허용: {allowed} 창)"


def clean(raw):
    # 주석·스크립트·스타일·noscript·svg·template·head 본문이
    # 업체명·상태·지역 추출에 섞이지 않게 먼저 제거하고,
    # &nbsp;·전각 공백·제로폭 문자를 일반 공백으로 맞춘다.
    txt = raw or ""
    if isinstance(txt, list):
        txt = "\n".join(str(x) for x in txt)
    elif not isinstance(txt, str):
        txt = str(txt)
    txt = re.sub(r"<!--.*?-->", " ", txt, flags=re.S)
    txt = re.sub(r"<(script|style|noscript|svg|template|head)\b[^>]*>.*?</\1>",
                   " ", txt, flags=re.I | re.S)
    txt = re.sub(r"<img[^>]*>", " ", txt, flags=re.I)
    txt = re.sub(r"<br\s*/?>", "\n", txt, flags=re.I)
    txt = re.sub(r"</p>|</div>|</li>|</tr>|</a>|</span>", "\n", txt, flags=re.I)
    txt = re.sub(r"<[^>]+>", " ", txt)
    txt = html.unescape(txt)
    # &lt;a class=...&gt;처럼 이스케이프된 태그는 unescape 뒤에야
    # 태그 모양이 되므로 한 번 더 제거한다. 이중 이스케이프
    # (&amp;lt;...&amp;gt;)도 엔티티가 남는 동안 반복해 걷어낸다.
    for _ in range(2):
        if not re.search(r"&(?:lt|gt|quot|amp|#\d+);", txt):
            break
        txt = re.sub(r"<[^>]+>", " ", html.unescape(txt))
    txt = re.sub(r"<[^>]+>", " ", txt)
    txt = txt.replace("\u00a0", " ").replace(
        "\u3000", " ").replace("\u200b", "").replace("\ufeff", "")
    lines = [re.sub(r"[ \t]+", " ", l).strip() for l in txt.splitlines()]
    return "\n".join(l for l in lines if l).strip()


def fetch(session, url, label, allow_404=False):
    """실패·인증 만료 시 STOP. 타임아웃 포함 재시도 없이 즉시 중단·기록."""
    global LAST_REQUEST_AT, LAST_FINAL_URL
    if STOP:
        print("이전 실패로 이번 회차 요청을 중단합니다.", flush=True)
        return ""
    if not _same_site_url(url):
        print(f"{label} 외부 주소라 접속하지 않습니다(인증 헤더 보호).", flush=True)
        return ""
    wait = min(REQUEST_DELAY,
               REQUEST_DELAY - (time.time() - LAST_REQUEST_AT))
    if LAST_REQUEST_AT and wait > 0:
        time.sleep(wait)
    res = None
    try:
        res = session.get(url, timeout=(15, 90), allow_redirects=False)
    except requests.Timeout as exc:
        mark_stop("timeout", f"{label} 타임아웃 재시도 없이 중단")
        print(f"{label} 타임아웃 재시도 없이 중단 -> 중단", flush=True)
        return ""
    except Exception as exc:
        mark_stop("error", f"{label} 요청 실패({type(exc).__name__})")
        print(f"{label} 요청 실패({type(exc).__name__}) -> 중단", flush=True)
        return ""
    LAST_REQUEST_AT = time.time()
    res = _follow_redirects(session, res, url, label)
    if res is None:
        return ""
    _fix_encoding(res)
    final = res.url or ""
    LAST_FINAL_URL = final
    if res.status_code in (404, 410) and allow_404:
        print(f"{label} 404 -> 다음 후보 시도", flush=True)
        return None
    if res.status_code != 200:
        mark_stop("restricted" if res.status_code in (403, 429) else "auth_expired" if res.status_code == 401 else "error",
                  f"{label} HTTP {res.status_code}")
        print(f"{label} HTTP {res.status_code} -> 중단, 재시도 없음", flush=True)
        return ""
    if "istemp=y" in final.lower() or "임시비밀번호로 접속" in res.text:
        mark_stop("auth_expired",
                  f"{label} 임시비밀번호 화면 -> 네이버 로그인 세션 만료 추정")
        print(f"{label} 임시비밀번호 화면 -> 인증 만료 추정, 중단. "
              f"네이버 로그인된 PC 크롬에서 {AUTH_ENV_NAME} 쿠키를 "
              "다시 복사해 주세요.", flush=True)
        return ""
    if _is_login_url(final):
        mark_stop("auth_expired", f"{label} 로그인 페이지로 이동 -> 인증 만료 추정 "
                  f"최종={final.split('?')[0][-80:]}")
        print(f"{label} 로그인 페이지로 이동 -> 인증 만료 추정, 중단. "
              f"{AUTH_ENV_NAME} 값을 갱신해 주세요.", flush=True)
        return ""
    if "captcha" in res.text.lower():
        if _captcha_is_challenge(res.text):
            mark_stop("restricted",
                      f"{label} 실제 캡차 챌린지 감지")
            print(f"{label} 실제 캡차 챌린지 감지 -> 중단, "
                  "재시도 없음", flush=True)
            return ""
        print(f"{label} 'captcha' 문구 단독 매칭 오탐 의심"
              "(중단 없이 계속)", flush=True)
    for phrase in RESTRICTION_PHRASES:
        if phrase == "captcha":
            continue
        if phrase.lower() in res.text.lower():
            _visible = re.sub(r"<(script|style)\\b[^>]*>.*?</\\1>", " ",
                              res.text, flags=re.I | re.S)
            _suspect = (" (스크립트 내 문구만 매칭, 오탐 의심)"
                        if phrase.lower() not in _visible.lower() else "")
            mark_stop("restricted",
                      f"{label} 제한/캡차 문구('{phrase}'){_suspect}")
            print(f"{label} 제한/캡차 문구('{phrase}') -> 중단, 재시도 없음",
                  flush=True)
            return ""
    _fix_encoding(res)
    return res.text



def parse_json_cards(page):
    """json=list 응답(리뷰어스 등)을 카드로 변환. 아니면 빈 목록.

    최상위가 리스트이거나 rows가 dict인 응답, 신청자수가
    '1,234'·'12명' 문자열인 응답에서도 크래시 없이 읽는다.
    """
    txt = (page or "").lstrip()
    if not txt.startswith(("{", "[")):
        return []
    try:
        import json as _json
        data = _json.loads(txt)
    except Exception:
        return []
    if isinstance(data, list):
        rows = data
    elif isinstance(data, dict):
        rows = (data.get("list") or data.get("data") or data.get("items")
                or data.get("campaigns") or [])
        if isinstance(rows, dict):
            rows = list(rows.values())
    else:
        return []
    cards = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        cid = str(row.get("cp_id") or row.get("campaignId")
                  or row.get("cpId") or row.get("id") or "")
        if not cid:
            continue
        if str(row.get("cp_type") or "") not in ("", "2"):
            continue
        title = clean(str(row.get("cp_subject") or row.get("title") or ""))
        desc = clean(str(row.get("cp_description")
                         or row.get("description") or ""))
        text = f"블로그 방문형\n{title}\n{desc}"
        card = card_dict(urljoin(BASE_URL, "/campaign.php?cp_id={cid}".format(cid=cid)),
                         cid, text)
        card["text"] = text
        card["applicants"] = _to_int(row.get("cp_order_cut")
                                     if row.get("cp_order_cut") is not None
                                     else row.get("applicants"))
        card["recruit"] = _to_int(row.get("cp_recruit_cut")
                                  if row.get("cp_recruit_cut") is not None
                                  else row.get("recruit"))
        cards.append(card)
    return cards

def _normalize_rsc(page):
    """RSC flight/JSON 이스케이프를 풀어 평문처럼 읽을 수 있게 한다."""
    norm = ((page or "").replace('\\"', '"').replace("\\/", "/")
            .replace("\\u002f", "/").replace("\\u002F", "/"))
    norm = re.sub(r"\\u([0-9a-fA-F]{4})",
                  lambda m: chr(int(m.group(1), 16)), norm)
    return html.unescape(norm)


def parse_cards(page, diag=None):
    """캠페인 상세 링크 주변 텍스트로 카드 구성.

    평문 <a href>가 없으면 RSC 정규화본의 "href":"..."를, 그래도
    없으면 맨 캠페인 경로를 찾는다(추가 접속 없음). diag를 주면
    출처별 링크 수·추출 카드 수를 채워 스캔 0건 진단에 쓴다.
    """
    page = page or ""
    matches = list(CARD_LINK_RE.finditer(page))
    source, src = "html", page
    if CARD_CLASS_MARKER and matches:
        marked = [m for m in matches
                  if CARD_CLASS_MARKER in page[max(0, m.start() - 80):m.start()]]
        if marked:
            matches = marked
    if not matches:
        norm = _normalize_rsc(page)
        matches = list(_RSC_CARD_LINK_RE.finditer(norm))
        source, src = "rsc", norm
        if not matches:
            matches = list(_BARE_CARD_LINK_RE.finditer(norm))
            source = "bare"
    by_id = {}
    for i, m in enumerate(matches):
        cid = m.group(2)
        end = matches[i + 1].start() if i + 1 < len(matches) else m.start() + 12000
        if source == "html":
            inner = src[m.start():min(end, m.start() + 12000)]
        else:
            # RSC 카드는 제목·신청수가 href 앞(JSON 필드)과 뒤
            # (children)에 나뉠 수 있어 앞 600자를 뒤에 붙인다.
            # 뒤쪽을 먼저 읽어 이웃 카드 제목이 이기지 않게 한다.
            inner = (src[m.start():min(end, m.start() + 12000)]
                     + "\n" + src[max(0, m.start() - 600):m.start()])
        card = card_dict(urljoin(BASE_URL, html.unescape(m.group(1))), cid, inner)
        # 같은 캠페인이 캐러셀·목록에 중복되면 병합한다(상태 배지 보존).
        by_id[cid] = _merge_cards(by_id[cid], card) if cid in by_id else card
    if diag is not None:
        diag.update({"source": source if matches else "none",
                     "linkMatches": len(matches),
                     "cards": len(by_id), "pageChars": len(page)})
    return list(by_id.values())


def card_dict(link, cid, inner):
    inner = re.sub(r"^href\s*=\s*['\"][^'\"]*['\"]>", "", inner)
    text = clean(inner)
    # RSC 보일러플레이트 조각은 업체명·제공·유형 판정에 섞지 않는다.
    text = "\n".join(l for l in text.splitlines()
                     if "__next_f" not in l)
    # title 속성(디너의여왕·링블 h3)이 있으면 제목으로 우선 쓴다.
    # 속성값에 이스케이프된 태그(&lt;span...&gt;)가 들어 있으면
    # raw unescape만으로는 태그가 업체명으로 새므로 clean을 거친다.
    attr = re.search(r"title\s*=\s*[\'\"]([^\'\"]{2,120})[\'\"]", inner)
    if attr:
        text = clean(attr.group(1)) + "\n" + text
    title_m = re.search(r"\[\s*([^\]]{1,30})\]\s*([^\n]{1,80})", text)
    region = title_m.group(1).strip() if title_m else ""
    if region in ("블로그", "방문형", "배송형", "기자단", "인스타",
                  "릴스", "클립", "유튜브", "맛집", "카페", "뷰티",
                  "생활", "제품", "서비스"):
        region = ""  # 유형/카테고리 bracket은 지역이 아니다
    raw_name = title_m.group(2).strip() if title_m else ""
    raw_name = re.sub(r"\s*신청하기\s*$", "", raw_name)
    raw_name = re.sub(r"^href\s*=\s*['\"][^'\"]*['\"]>\s*", "", raw_name).strip()
    raw_name = re.split(r"\s+D-?Day\b|\s+\d+명\s*신청|\s+신청\s*\d|\s+\[\d[\d,]*원|\s+(?:블로그|방문형|배송형|기자단|인스타|릴스|클립)\b", raw_name)[0].strip()
    # 깨진 HTML이 섞인 업체명은 정제해 복구하고, 복구 불가면
    # 빈 값으로 두어 아래 줄 탐색·후보 제외(fail-closed)로 넘긴다.
    name = _sanitize_name(raw_name)
    # 원문에 이스케이프된 태그 엔티티가 있었으면 깨진 업체명을
    # 복구한 카드로 표시한다(기존 깨진 행 교체 신호에 사용).
    name_recovered = bool(name and (
        _is_broken_name(raw_name)
        or re.search(r"&(?:amp;)?(?:lt|gt|quot);", inner)))
    region = _sanitize_name(region)
    if not name:
        # RSC/JSON 카드: title·children 등 문자열 필드에서 제목 복구
        for _key in ("title", "storeName", "campaignName", "name",
                     "subject", "children"):
            _jm = re.search(r'"' + _key + r'"\s*:\s*"([^"]{2,80})"',
                            inner)
            if not _jm:
                continue
            _val = clean(_jm.group(1))
            _tm = re.search(r"\[\s*([^\]]{1,30})\]\s*(.+)", _val)
            if _tm:
                region = region or _sanitize_name(_tm.group(1))
                _val = _tm.group(2)
            _val = re.split(r"\s+D-?Day\b|\s+\d+명\s*신청|\s+신청\s*\d",
                            _val)[0]
            name = _sanitize_name(_val)
            if name:
                name_recovered = name_recovered or _is_broken_name(
                    _jm.group(1))
                break
    if not region:
        _rm = re.search(r'"(?:region|area|location)"\s*:\s*"([^"]{2,30})"',
                        inner)
        if _rm:
            region = _sanitize_name(clean(_rm.group(1)))
    if not name:
        skip = ("블로그", "방문형", "배송형", "기자단", "인스타", "릴스",
                "클립", "유튜브", "NEW", "주말", "추첨", "채널", "신청",
                "모집", "마감", "남음", "Only", "프리미엄", "MD추천")
        for line in text.splitlines():
            if len(line) < 2 or re.fullmatch(r"[\d,./:~\- ]+", line):
                continue
            if re.fullmatch(r"D\s*-\s*\d+|D-?day|오늘마감", line, re.I):
                continue
            if line.startswith("<") or "class=" in line or "href=" in line:
                continue  # 태그 조각은 업체명이 아니다
            if re.match(r'^"?(?:className|href|id|type|props|children'
                        r'|title|name)"?\s*:', line):
                continue  # RSC/JSON 키 조각은 업체명이 아니다
            if any(line.startswith(s) or line == s for s in skip):
                continue
            if "·" in line and len(line) <= 20:
                region = region or _sanitize_name(line)
                continue
            _cand = re.sub(r"^\[[^\]]{1,30}\]\s*", "", line)
            _cand = re.split(
                r"\s+D-?Day\b|\s+\d+명\s*신청|\s+신청\s*\d"
                r"|\s+(?:블로그|방문형|배송형|기자단|인스타|릴스|클립)\b",
                _cand)[0]
            name = _sanitize_name(_cand[:80])
            if not name:
                continue  # 깨진 줄·지역/채널뿐인 줄은 업체명이 아니다
            name_recovered = name_recovered or _is_broken_name(line)
            break
    cnt = (re.search(r"신청\s*([\d,]+)\s*/\s*모집\s*([\d,]+)", text)
           or re.search(r"신청\s*([\d,]+)\s*/\s*정원\s*([\d,]+)", text)
           or re.search(r"([\d,]+)\s*명\s*신청\s*/\s*([\d,]+)\s*명\s*모집", text)
           or re.search(r"신청자\s*([\d,]+)\s*/\s*([\d,]+)", text)
           or re.search(r"신청\s*([\d,]+)\s*/\s*([\d,]+)\s*명", text)
           or re.search(r"신청\s*([\d,]+)\s*/\s*([\d,]+)(?!\d)", text)
           or re.search(r"([\d,]+)\s*/\s*([\d,]+)\s*명", text)
           or re.search(r"([\d,]+)\s*/\s*([\d,]+)\s*명\s*신청", text))
    applicants = int(cnt.group(1).replace(",", "")) if cnt else None
    recruit = int(cnt.group(2).replace(",", "")) if cnt else None
    # '신청 12/25 마감' 날짜를 신청자수/모집인원으로 오인하지 않는다.
    if cnt and applicants is not None and recruit is not None and \
            applicants <= 12 and recruit <= 31 and \
            "명" not in cnt.group(0) and re.match(
                r"\s*(?:마감|까지|\()", text[cnt.end():cnt.end() + 6] or ""):
        applicants = recruit = None
    if applicants is not None and not 0 <= applicants <= 100000:
        applicants = None
    if recruit is not None and not 1 <= recruit <= 10000:
        recruit = None
    if applicants is None:
        rev = (re.search(r"모집\s*([\d,]+)\s*명?\s*[/·,]\s*"
                         r"신청\s*([\d,]+)", text)
               or re.search(r"([\d,]+)\s*명\s*신청중\s*/\s*"
                            r"([\d,]+)\s*명\s*모집", text)
               or re.search(r"신청자\s*([\d,]+)\s*명[^\n]{0,20}?"
                            r"모집\s*([\d,]+)\s*명", text))
        if rev:
            if rev.re.pattern.startswith("모집"):
                recruit = int(rev.group(1).replace(",", ""))
                applicants = int(rev.group(2).replace(",", ""))
            else:
                applicants = int(rev.group(1).replace(",", ""))
                recruit = int(rev.group(2).replace(",", ""))
    if applicants is None or recruit is None:
        # RSC/JSON 카드: 신청/모집 수가 숫자 필드로만 있을 수 있다.
        if applicants is None:
            _am = re.search(
                r'"?(?:applicantCount|applyCount|appliedCount'
                r'|currentApplicants|applicants|신청자수|신청수)"?'
                r'\s*[:=]\s*"?([\d,]+)', inner)
            if _am:
                applicants = int(_am.group(1).replace(",", ""))
        if recruit is None:
            _rm2 = re.search(
                r'"?(?:recruitCount|recruitmentCount|maxApplicants'
                r'|recruit|모집인원|모집수|정원)"?\s*[:=]\s*"?([\d,]+)',
                inner)
            if _rm2:
                recruit = int(_rm2.group(1).replace(",", ""))
    # 제공 내역: 제목 다음 줄들 중 신청/마감 표기가 아닌 첫 줄
    offer = ""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if name and name[:20] in line:
            for nxt in lines[i + 1:i + 8]:
                if not re.search(r"신청|마감|남음|Only|블로그|방문형|"
                                 r"배송형|기자단|__next_f|href|children|"
                                 r"className", nxt) and len(nxt) >= 4 \
                        and nxt != region:
                    offer = _sanitize_name(nxt, limit=120)
                    if offer:
                        break
            break
    return {"campaignId": cid, "link": link, "region": region,
            "name": name, "offer": offer, "applicants": applicants,
            "recruit": recruit, "text": text,
            "nameRecovered": name_recovered,
            "nameBroken": bool(not name and (
                raw_name
                or re.search(r"&(?:amp;)?(?:lt|gt|quot);", inner)))}


CAPITAL_TOKENS = ["서울", "경기", "인천", "수원", "성남", "용인", "화성",
                  "안양", "안산", "평택", "의정부", "파주", "시흥", "광명",
                  "군포", "하남", "오산", "양주", "구리", "안성", "포천",
                  "의왕", "양평", "여주", "동두천", "과천", "가평", "연천",
                  "마포", "홍대", "관악", "송파", "강동", "노원", "도봉",
                  "강북", "중랑", "동대문", "성동", "구로", "양천", "금천",
                  "동작", "서대문", "중구", "시청", "신림", "건대", "잠실"]


def region_kind(text, exclude_text=None):
    """포함/추천/제외/지역밖. 제외 지역은 추천에도 넣지 않는다.

    제외 판정은 지역/제목 앞부분(exclude_text)만 본다. 설명 속
    다른 지점 언급(강남점에서도 사용 가능 등)으로 제외하지 않는다.
    """
    _ex = exclude_text if exclude_text is not None else text
    # 부산 강서구처럼 비수도권 동명 지역을 서울 강서로 오인하지 않는다.
    if re.search(r"부산|대구|광주|대전|울산|세종|제주|강원|충북|충남|"
                 r"전북|전남|경북|경남", _ex) and not re.search(
                     r"서울|인천|경기|부천|김포|고양", _ex):
        return "지역밖"
    if any(t in _ex for t in EXCLUDE_TOKENS):
        return "제외"
    if any(t in text for t in INCLUDE_TOKENS):
        return "포함"
    if any(t in text for t in CAPITAL_TOKENS):
        return "추천"
    return "지역밖"


def region_ok(text):
    return region_kind(text) == "포함"


def _fmt_deadline_date(y, m, d):
    """연도가 있으면 ISO로 보존하고, 없으면 M/D로 둔다(앱스크립트가 연도 보정).

    2월 30일 같은 존재하지 않는 날짜는 버린다.
    """
    m, d = int(m), int(d)
    if y:
        y = int(y)
        if y < 100:
            y += 2000
        try:
            datetime(y, m, d)
        except ValueError:
            return ""
        return f"{y:04d}-{m:02d}-{d:02d}"
    try:
        datetime(2028, m, d)  # 윤년 기준 2/29 허용, 2/30·4/31 차단
    except ValueError:
        return ""
    return f"{m}/{d}"


def extract_deadline(text, keywords):
    """키워드 뒤 구간에서 마감 날짜 추출.

    - 라벨과 날짜가 다른 줄로 갈린 표 구조도 본다(다음 줄).
    - 리뷰 마감 구간에 신청 마감 날짜가 섞이면 그 앞에서 끊는다
      (기존 코드는 리뷰 키워드일 때 끊지 않아 마지막 날짜를
      리뷰 마감으로 오인할 수 있었다).
    - 기간 표기(A ~ B)일 때만 마지막 날짜, 아니면 첫 날짜가 마감이다.
    """
    text = text or ""
    # 신청/모집/접수 마감 라벨 변형(신청 기간·모집기간·접수 마감 등)
    # 을 호출부 목록과 무관하게 함께 본다(2026-12-24).
    if any(("신청" in k or "모집" in k or "접수" in k)
           and "리뷰" not in k and "후기" not in k
           for k in keywords):
        keywords = list(dict.fromkeys(
            _APPLY_DEADLINE_KEYWORDS + list(keywords)))
    date_re = re.compile(
        r"(?<!\d)(?:(\d{2,4})[-./년]\s*)?(\d{1,2})[-./월]\s*(\d{1,2})일?(?!\d)")
    for kw in keywords:
        if "리뷰" in kw or "후기" in kw:
            cut_re = r"신청\s*(마감|기간)|모집\s*(마감|기간)|체험\s*(기간|가능)"
        elif "신청" in kw or "모집" in kw:
            cut_re = r"리뷰\s*(마감|등록|기간)|후기\s*마감|체험\s*(기간|가능)"
        elif "발표" in kw:
            # 발표일 뒤 체험기간(A~B)이 같은 줄에 붙으면 끝 날짜를
            # 발표일로 오인하므로 체험/신청/모집/리뷰 구간 앞에서 끊는다.
            cut_re = (r"체험\s*(기간|가능)|신청\s*(마감|기간)|"
                      r"모집\s*(마감|기간)|리뷰\s*(마감|등록|기간)|후기\s*마감")
        else:
            cut_re = r"리뷰\s*(마감|등록|기간)|후기\s*마감"
        for km in re.finditer(r"\s*".join(map(re.escape, kw.replace(" ", ""))), text):
            rest = re.split(cut_re, text[km.end():km.end() + 180])[0]
            lines = rest.split("\n")
            seg = lines[0]
            dates = [d for d in date_re.finditer(seg)
                     if _fmt_deadline_date(d.group(1), d.group(2), d.group(3))]
            if not dates and len(lines) > 1:
                nxt = lines[1]
                if not re.search(r"리뷰|신청|모집|체험|방문|키워드|가이드", nxt):
                    seg = nxt
                    dates = [d for d in date_re.finditer(seg)
                             if _fmt_deadline_date(d.group(1), d.group(2),
                                                   d.group(3))]
            if not dates or dates[0].start() > 30:
                continue
            pick = dates[0]
            if len(dates) >= 2 and re.search(
                    r"[~\-–—]|부터", seg[dates[0].end():dates[-1].start()]):
                pick = dates[-1]
            y = pick.group(1)
            if not y and len(dates) >= 2 and dates[0].group(1) \
                    and pick is dates[-1]:
                y = int(dates[0].group(1))
                if y < 100:
                    y += 2000
                if int(pick.group(2)) < int(dates[0].group(2)):
                    y += 1
            return _fmt_deadline_date(y, pick.group(2), pick.group(3))
    if any("신청" in k or "모집" in k or "접수" in k
           or k == "마감" for k in keywords):
        return _loose_apply_deadline(text)
    return ""

TIME_RANGE_RE = re.compile(
    r"(?:((?:[월화수목금토일]\s*[,·/]\s*)+[월화수목금토일]|"
    r"월|화|수|목|금|토|일|매일|평일|주말)(?:요일)?(?:만)?"
    r"(?:\s*[~\-]\s*(월|화|수|목|금|토|일)(?:요일)?)?\s*)?"
    r"(오전|오후)?\s*(\d{1,2})(?:[:시]\s*(\d{2})?\s*분?|시\s*(반)?)"
    r"\s*[~\-–—]\s*"
    r"(오전|오후)?\s*(\d{1,2})(?:[:시]\s*(\d{2})?\s*분?|시\s*(반)?)")


def extract_experience_time(text):
    """체험 가능 시간 추출.

    - 라벨 줄 다음 줄의 시간, 요일만 있는 줄의 시간도 본다.
    - '오후 5시~9시'의 끝 시간에 오후를 이어받아 17:00~21:00으로.
    - '월~금' 요일 범위를 버리지 않는다. 25시 같은 값은 버린다.
    """
    lines = (text or "").splitlines()
    triggers = ("체험", "방문", "운영", "예약", "이용",
                "영업시간", "가능 시간", "가능시간")
    for i, line in enumerate(lines):
        cands = []
        if any(t in line for t in triggers):
            cands.append(line)
            if i + 1 < len(lines) and not re.search(
                    r"리뷰|신청\s*마감|모집\s*마감|키워드", lines[i + 1]):
                cands.append(lines[i + 1])
        elif re.match(r"\s*(월|화|수|목|금|토|일|평일|주말|매일)", line) \
                and not re.search(r"마감|신청|리뷰|모집", line):
            cands.append(line)
        for cand in cands:
            # '월요일~금요일'·'저녁 6시'·'5시부터 9시까지'를 범위 표기로 맞춘다.
            cand = re.sub(r"([월화수목금토일])요일", r"\1", cand)
            cand = re.sub(r"(?:저녁|밤)\s*(?=\d)", "오후 ", cand)
            cand = re.sub(r"(?:아침|새벽)\s*(?=\d)", "오전 ", cand)
            cand = re.sub(
                r"(\d{1,2}(?::\d{2}|시(?:\s*\d{1,2}\s*분?|\s*반)?))"
                r"\s*부터\s*", r"\1~", cand)
            cand = re.sub(
                r"(\d{1,2}(?::\d{2}|시(?:\s*\d{1,2}\s*분?|\s*반)?))"
                r"\s*까지", r"\1", cand)
            m = TIME_RANGE_RE.search(cand)
            if not m:
                # '평일 18시 이후'처럼 시작만 있는 표기도 시간으로 남긴다.
                sm = re.search(
                    r"(평일|주말|매일|[월화수목금토일])?\s*(오전|오후)?\s*"
                    r"(\d{1,2})(?::(\d{2})|시\s*(\d{1,2})?\s*분?)\s*이후",
                    cand)
                if sm and int(sm.group(3)) <= 24:
                    _h = int(sm.group(3))
                    if sm.group(2) == "오후" and _h < 12:
                        _h += 12
                    _min = int(sm.group(4) or sm.group(5) or 0)
                    if _min < 60:
                        return (f"{sm.group(1) or ''} "
                                f"{_h:02d}:{_min:02d} 이후").strip()
                continue
            (day1, day2, ampm1, h1, min1, half1,
             ampm2, h2, min2, half2) = m.groups()
            h1, h2 = int(h1), int(h2)
            minute1 = 30 if half1 else int(min1 or 0)
            minute2 = 30 if half2 else int(min2 or 0)
            if h1 > 24 or h2 > 24 or minute1 >= 60 or minute2 >= 60:
                continue
            raw1, raw2 = h1, h2
            if ampm1 == "오후" and h1 < 12:
                h1 += 12
            if ampm1 == "오전" and h1 == 12:
                h1 = 0
            if ampm2 == "오후" and h2 < 12:
                h2 += 12
            elif ampm2 == "오전" and h2 == 12:
                h2 = 0
            elif not ampm2 and ampm1 and raw2 < 12:
                # 오후 5시~9시 -> 21시, 오전 11시~1시 -> 13시.
                # 오후 11시~1시(심야 영업)는 01시 그대로 둔다.
                if not (ampm1 == "오후" and raw1 >= 10 and raw2 <= 3):
                    if h1 >= 12 or raw2 <= raw1:
                        h2 += 12
            day = day1 or ""
            if day and day2:
                day = f"{day}~{day2}"
            rng = f"{h1:02d}:{minute1:02d}~{h2:02d}:{minute2:02d}"
            _blocked = re.search(
                r"(주말|평일|[월화수목금토일])\s*(?:불가|휴무|제외)", cand)
            _suffix = f" ({_blocked.group(1)} 불가)" if _blocked else ""
            return f"{day} {rng}{_suffix}".strip()
    return ""



def extract_offer(text, fallback=""):
    for label in ("제공내역", "제공 내역", "협찬 상품", "제공상품",
                  "제공 상품", "진행옵션"):
        for line in text.splitlines():
            if label in line:
                val = line.split(label, 1)[1].strip(" :/-")
                if len(val) >= 3:
                    return val[:200]
    return fallback


def extract_period_end(text, labels):
    """'라벨 기간 A ~ B'에서 B 날짜 추출 (연도 보존, 12월->1월이면 +1년).

    라벨 첫 등장 위치에 날짜가 없으면 다음 등장 위치와 다음 줄까지 본다.
    """
    text = text or ""
    date_re = re.compile(
        r"(?<!\d)(?:(\d{2,4})[-./년]\s*)?(\d{1,2})[-./월]\s*(\d{1,2})일?(?!\d)")
    if any("신청" in lb or "모집" in lb or "접수" in lb
           for lb in labels):
        labels = list(dict.fromkeys(
            _APPLY_DEADLINE_KEYWORDS + list(labels)))
    for label in labels:
        for km in re.finditer(r"\s*".join(map(re.escape, label.replace(" ", ""))), text):
            seg = text[km.start():km.start() + 200]
            lines = seg.split("\n")
            cand = lines[0]
            dates = [d for d in date_re.finditer(cand)
                     if _fmt_deadline_date(d.group(1), d.group(2), d.group(3))]
            if len(dates) < 2 and len(lines) > 1 and \
                    not re.search(r"리뷰|신청|모집|체험|키워드", lines[1]):
                cand = cand + " " + lines[1]
                dates = [d for d in date_re.finditer(cand)
                         if _fmt_deadline_date(d.group(1), d.group(2),
                                               d.group(3))]
            if len(dates) >= 2:
                first, last = dates[0], dates[-1]
                y = last.group(1) or first.group(1)
                if y:
                    y = int(y) + (2000 if int(y) < 100 else 0)
                    if not last.group(1) and \
                            int(last.group(2)) < int(first.group(2)):
                        y += 1
                return _fmt_deadline_date(y, last.group(2), last.group(3))
            if len(dates) == 1 and "마감" in label:
                d = dates[0]
                return _fmt_deadline_date(d.group(1), d.group(2), d.group(3))
    return ""

# --- 빈칸 보완 추출 (2026-12-20 개선3) ---
_OFFER_GARBAGE = ("확인하시어", "환불해야", "신청해주시기", "유의사항",
                  "키워드", "해시태그", "블로그 작성", "사진", "지도 삽입")
_OFFER_GOOD = re.compile(
    r"(?:₩|￦)\s*[\d,]+|\d[\d,]*\s*(?:만\s*\d\s*천|천|만)?\s*원"
    r"|\d+\s*만\s*(?:상당|원어치)|식사권|이용권|체험권|세트|인분|코스"
    r"|무료|제공|상품권|금액권|자유이용")


def clean_offer_value(v):
    """제공으로 보기 어려운 문장(안내문·키워드 나열)은 버린다."""
    v = re.sub(r"\s+", " ", str(v or "")).strip(" :-/")
    if len(v) < 3 or v.startswith("href="):
        return ""
    if len(v) > 200:
        v = v[:200].rstrip() if _OFFER_GOOD.search(v) else ""
        if not v:
            return ""
    if any(g in v for g in _OFFER_GARBAGE) and not _OFFER_GOOD.search(v):
        return ""
    if v.count(",") >= 3 and len(v) > 80 and \
            not _OFFER_GOOD.search(v):
        return ""
    if re.search(r"(입니다|합니다|바랍니다|주세요)\.?$", v) and \
            not _OFFER_GOOD.search(v):
        return ""
    return v


def extract_offer_v2(text, fallback=""):
    """상세 텍스트에서 제공 내역 추출.

    라벨 같은 줄/다음 줄(제공 내역·리뷰 정보·체험 내용·지원내역·
    단독 제공·혜택), 신청/마감 동행 줄의 제공 부분 분리,
    금액 표기(5천원·3만5천원·₩80,000·8만 상당)를 공통
    _offer_from_text로 본다(2026-12-24).
    """
    return _offer_from_text(text, fallback)


def extract_dday_deadline(text):
    """상대 마감 표기를 ISO 날짜로. 리뷰 마감 D-day는 신청 마감으로 안 본다."""
    text = text or ""
    today = kst_now().date()
    if re.search(r"오늘\s*마감|D\s*-\s*day\b", text, re.I):
        return today.isoformat()
    if re.search(r"내일\s*마감", text):
        return (today + timedelta(days=1)).isoformat()
    if re.search(r"모레\s*마감", text):
        return (today + timedelta(days=2)).isoformat()
    m = re.search(r"(\d{1,3})\s*일\s*후\s*마감", text)
    if m and not re.search(r"리뷰|후기", text[max(0, m.start() - 14):m.start()]):
        return (today + timedelta(days=int(m.group(1)))).isoformat()
    m = re.search(r"(?:신청\s*)?마감까지\s*(\d{1,3})\s*일", text)
    if m:
        return (today + timedelta(days=int(m.group(1)))).isoformat()
    for m in re.finditer(r"D\s*-\s*(\d{1,3})\b", text):
        before = text[max(0, m.start() - 14):m.start()]
        if re.search(r"리뷰|후기|체험\s*종료", before):
            continue
        return (today + timedelta(days=int(m.group(1)))).isoformat()
    for m in re.finditer(r"(\d{1,3})\s*일\s*(?:남음|남았)", text):
        before = text[max(0, m.start() - 14):m.start()]
        if re.search(r"리뷰|후기|체험", before):
            continue
        return (today + timedelta(days=int(m.group(1)))).isoformat()
    return ""


def extract_keywords_detail(text):
    lines = [l.strip() for l in (text or "").splitlines() if l.strip()]
    for i, line in enumerate(lines):
        if "키워드" in line and ("필수" in line or "포함" in line
                                 or line.rstrip().endswith(":")
                                 or len(line.strip()) <= 12):
            for cand in [line.split(":", 1)[-1]] + lines[i + 1:i + 3]:
                cand = cand.strip(" :-/")
                if (3 <= len(cand) <= 120 and "키워드" not in cand
                        and not re.search(r"제목|본문|해시태그|기재|언급", cand)):
                    return cand
    return ""


def extract_guide_detail(text):
    lines = [l.strip() for l in (text or "").splitlines() if l.strip()]
    for i, line in enumerate(lines):
        if re.search(r"필수\s*확인사항|체험\s*가이드|방문\s*가이드|"
                     r"이용\s*안내|주의사항", line):
            parts = []
            for nxt in lines[i + 1:i + 6]:
                if re.search(r"키워드|리뷰\s*마감|신청\s*마감|체험\s*시간|"
                             r"제공\s*내역|연락처|주소|위치|신청\s*기간|"
                             r"리뷰\s*기간|체험\s*기간", nxt):
                    break
                parts.append(nxt)
            val = " ".join(parts).strip()
            if len(val) >= 5:
                return val[:300]
    return ""


def extract_contact_detail(text):
    """예약/문의/연락처 라벨 근처 전화번호만 채택한다.

    0507 안심번호가 '07-...'로 잘려 나가는 문제, 대표번호
    (15xx/16xx/18xx), 점 구분, +82 표기, 라벨 다음 줄 번호를 처리한다.
    """
    phone_re = re.compile(
        r"(?<!\d)(?:\+82[- ]?)?"
        r"(050\d|0\d{1,2})[- .]?(\d{3,4})[- .]?(\d{4})(?!\d)"
        r"|(?<!\d)(1[5-8]\d{2})[- .]?(\d{4})(?!\d)")
    lines = (text or "").splitlines()
    for i, line in enumerate(lines):
        if re.search(r"예약|문의|연락처|전화", line):
            for cand in [line] + lines[i + 1:i + 2]:
                m = phone_re.search(cand)
                if m:
                    if m.group(4):
                        return f"{m.group(4)}-{m.group(5)}"
                    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    return ""


def _relative_review_deadline(text):
    """상대 표기 리뷰 마감 원문 추출(날짜로 바꾸지 않음).

    '선정 후 7일 이내'·'체험 후 7일 이내'·'상시등록'은 리뷰/후기/
    등록 라벨 근처(120자 안)에 있을 때만 인정한다(보고 규칙:
    상대 표기는 원문 그대로, 확인불가로 뭉개지 않음).
    """
    rel_re = re.compile(
        r"((?:선정|발표|체험|방문)(?:일)?\s*(?:종료\s*)?(?:후|로부터|이후)\s*"
        r"(?:\d{1,3}\s*일|일주일|\d{1,2}\s*주일?)\s*(?:이내|내)"
        r"|상시\s*등록|상시(?!\s*모집))")
    for km in re.finditer(r"리뷰|후기|콘텐츠\s*등록|포스팅|등록\s*(?:마감|기한)",
                          text or ""):
        m = rel_re.search((text or "")[km.start():km.start() + 120])
        if m:
            return re.sub(r"\s+", " ", m.group(1)).strip()
    return ""


def enrich_card_from_detail(c, text):
    """상세 텍스트로 카드 빈칸(제공·시간·마감·연락처·가이드·키워드) 채움."""
    if not _mark_detail_result(c, text):
        return c  # 상세 빈 응답: checked를 세우지 않고 사유만 남긴다
    c["offer"] = extract_offer_v2(text, c.get("offer", ""))
    if not c.get("experience_time"):
        c["experience_time"] = (extract_experience_time(text)
                                or extract_experience_time(c["text"]))
    if not c.get("apply_end"):
        c["apply_end"] = (extract_deadline(
            text, ["신청기간", "신청 마감", "모집 마감", "마감"])
            or extract_dday_deadline(text))
    if not c.get("review_end"):
        c["review_end"] = (extract_deadline(
            text, ["리뷰기간", "리뷰 등록기간", "리뷰 마감", "후기 마감",
                   "리뷰 등록"]) or _relative_review_deadline(text))
    if not c.get("announce_at"):
        # 이미 연 상세에서만 발표일 추출(추가 요청 없음, 상한 내).
        c["announce_at"] = extract_deadline(
            text, ["리뷰어 발표", "선정자 발표", "선정 발표",
                   "결과 발표", "발표일", "발표"])
    c["contact"] = c.get("contact") or extract_contact_detail(text)
    c["guide"] = c.get("guide") or extract_guide_detail(text)
    c["keywords"] = c.get("keywords") or extract_keywords_detail(text)
    _a, _r = _extract_applicants_recruit(text)
    if _a is not None:
        c["applicants"] = _a
    if _r:
        c["recruit"] = _r
    if not c.get("postingGuide"):
        c["postingGuide"] = _posting_guide_from_detail(text)
    return c


def enrich_applied_items(session, applied_items, detail_calls, fetch_fn,
                         clean_fn, max_calls):
    """남은 상세 슬롯으로 신청내역 빈칸을 채운다(상한 내, 추가 요청 없음).

    선정 건 우선, 나머지는 날짜 로테이션으로 돌려가며 열어
    매 회차 같은 건만 확인하는 일을 막는다.
    """
    import hashlib as _hl
    blanks = [it for it in applied_items if it.get("link") and
              it.get("status") not in ("종료",) and (
        not it.get("benefit") or not it.get("reviewEndAt")
        or not it.get("announceAt")
        or not it.get("businessGuide") or not it.get("keywords")
        or not it.get("contact") or not it.get("possibleTime")
        or ("선정" in str(it.get("status", "")) and not it.get("postingGuide")))]
    today = kst_now().strftime("%Y-%m-%d")
    blanks.sort(key=lambda it: (
        0 if (str(it.get("status", "")) == "신청중"
                  and not it.get("announceAt"))
        else 1 if "선정" in str(it.get("status", "")) else 2,
        -sum(1 for k in ("reviewEndAt", "benefit", "possibleTime", "announceAt")
             if not it.get(k)),
        _hl.md5(f"{it.get('campaignId')}|{today}".encode()).hexdigest()))
    for it in blanks:
        if detail_calls >= max_calls or STOP:
            break
        detail_calls += 1
        detail = fetch_fn(session, it["link"], "신청 상세", allow_404=True) or ""
        if STOP:
            break
        text = clean_fn(detail)
        _refresh_pending_counts_from_text(it, text)
        if ("선정" in str(it.get("status", ""))
                and not it.get("postingGuide")):
            it["postingGuide"] = _posting_guide_from_detail(text)
        card = {"offer": it.get("benefit", ""),
                "experience_time": it.get("possibleTime", ""),
                "apply_end": it.get("applyEndAt", ""),
                "review_end": it.get("reviewEndAt", ""),
                "announce_at": it.get("announceAt", ""),
                "contact": it.get("contact", ""),
                "guide": it.get("businessGuide", ""),
                "keywords": it.get("keywords", "")}
        enrich_card_from_detail(card, text)
        it["benefit"] = card["offer"] or it.get("benefit", "")
        it["possibleTime"] = card["experience_time"] or it.get("possibleTime", "")
        it["applyEndAt"] = card["apply_end"] or it.get("applyEndAt", "")
        it["reviewEndAt"] = card["review_end"] or it.get("reviewEndAt", "")
        it["announceAt"] = card.get("announce_at", "") or it.get("announceAt", "")
        it["contact"] = card["contact"] or it.get("contact", "")
        it["businessGuide"] = card["guide"] or it.get("businessGuide", "")
        it["keywords"] = card["keywords"] or it.get("keywords", "")
        print(f"신청 상세 보완 id={it.get('campaignId')} "
              f"{str(it.get('storeName',''))[:30]} "
              f"제공={'있음' if it['benefit'] else '빈칸'} "
              f"리뷰마감={it['reviewEndAt'] or '빈칸'}", flush=True)
    return detail_calls


def status_of(text, prefix=""):
    """명시 상태 배지를 우선하고, 없으면 앞부분에서만 추정한다.

    가이드 문장의 '선정 시 개별 연락', '취소 시 패널티'를
    선정/취소로 오판해 신청내역을 잘못 지우는 일을 막는다.
    """
    t = text or ""
    # '선정되지 않았습니다' 단독 줄은 미선정이다(선정으로 오판 금지).
    for _line in t.splitlines():
        _compact = re.sub(r"\s+", "", _line).strip("[]()·- ")
        if re.fullmatch(r"(?:선정|당첨)되지(?:않았습니다|않음|못했습니다|못함)",
                        _compact):
            return "미선정"
    label = _explicit_status(prefix) or _explicit_status(t)
    if not label:
        head = t[:300]
        # '선정 발표일'은 선정이 아니고, '선정대기'는 대기 표식으로
        # 남겨 신청중으로 흡수한다. 신청자수 표기('10명 신청중')와
        # 선정 후 단계('리뷰 심사중')도 상태로 보지 않는다.
        head = re.sub(r"선정\s*(예정|후보|발표|시|되면|후|자)", " ", head)
        head = re.sub(r"(리뷰|체험|방문)\s*(심사중|검토중|대기중)", " ", head)
        head = re.sub(r"[\d,]+\s*명\s*신청중|신청중\s*/", " ", head)
        head = re.sub(r"취소\s*(가능|시|하면|정책|수수료)", " ", head)
        head = re.sub(r"(등록완료|종료)\s*(후|시|하면|일|예정)", " ", head)
        # 카드 부속 문구는 앞부분 추정에서도 제외한다(표식 없으면 확인불가).
        head = re.sub(r"오늘\s*마감|내일\s*마감|마감\s*임박", " ", head)
        head = re.sub(r"(이미지|사진|썸네일)\s*등록\s*완료", " ", head)
        head = re.sub(r"(리뷰|후기)\s*(링크|URL|주소)?\s*등록하기",
                      " ", head, flags=re.I)
        head = re.sub(r"(신청|모집|접수)\s*(마감\s*완료|종료)", " ", head)
        head = re.sub(r"(체험|방문)\s*완료", " ", head)
        head = re.sub(r"캠페인\s*진행중", " ", head)
        # 모집/신청 진행중·당첨자 발표·취소 불가·예약 완료·체험 중지는
        # 내 신청 상태가 아니다(선정/취소/등록완료 오판 방지).
        head = re.sub(r"(모집|신청|접수)\s*진행중", " ", head)
        head = re.sub(r"당첨자\s*(발표|안내)", " ", head)
        head = re.sub(r"취소\s*(불가|불가능|안내|문의)", " ", head)
        head = re.sub(r"(예약|결제|작성|입력|확인)\s*완료", " ", head)
        head = re.sub(r"(체험|방문)\s*중지", " ", head)
        head = re.sub(r"신청중\s*[\d,]+\s*명", " ", head)
        head = re.sub(r"신청\s*[\d,]+\s*명?\s*/\s*(모집\s*)?[\d,]+\s*명?",
                      " ", head)
        compact = re.sub(r"\s+", "", head)
        for cand in _STATUS_LABELS:
            if cand in compact:
                label = cand
                break
    if label in _PENDING_STATUS_LABELS or label == "신청중":
        return "신청중"
    if label in ("선정", "선정완료", "당첨", "체험중", "참여중", "진행중"):
        return "선정(체험중)"
    if label == "미당첨":
        return "미선정"
    if label in ("신청취소", "취소완료"):
        return "취소"
    if label in ("리뷰등록완료", "완료"):
        return "등록완료"
    return label or "상태 확인불가"

# 신청 목록 대조 근거: 엉뚱한 200(메인/목록 리다이렉트)을 신청 0건
# 대조완료로 오기록하지 않는다. 강한 표식(신청한/내 캠페인·신청내역 등)
# 또는 카드에 신청 상태 문구가 있을 때만 대조완료다. 마이페이지·
# 로그아웃 같은 약한 표식은 내비게이션에도 있어 단독으로는 근거가
# 안 되고, 빈 목록 문구와 함께 있을 때만 인정한다.
APPLIED_STRONG_MARKERS = ("신청한 캠페인", "신청캠페인", "신청 캠페인",
                          "내 캠페인", "나의 캠페인", "신청내역", "신청 내역",
                          "신청 목록", "참여중 캠페인", "참여 중인 캠페인",
                          "선정된 캠페인", "진행중인 캠페인", "진행 중인 캠페인",
                          "마이 캠페인", "내 신청")
APPLIED_EMPTY_MARKERS = ("신청한 캠페인이 없", "신청 내역이 없",
                         "신청내역이 없", "캠페인이 없", "내역이 없",
                         "아직 신청", "신청한 내역이 없",
                         "지원한 캠페인이 없", "지원 내역이 없",
                         "지원내역이 없", "지원현황이 없")
APPLIED_CARD_STATUS_MARKERS = ("미선정", "선정", "체험중", "등록완료",
                               "신청완료", "참여중", "리뷰등록")

# 신청 상태 집계(2026-12-21): 상태 표식이 없는 카드를 신청중으로
# 단정해 가짜 신청 행을 만들지 않는다. 확인불가는 행을 만들지 않고
# 조회 기록 사유에 건수만 남기며, 종료·미선정·취소·등록완료는
# 신규 행 없이 만료 처리 대상으로 기록한다.
APPLIED_STATUS_UNKNOWN = "상태 확인불가"


def _new_applied_status_counts():
    return {"신청중": 0, "선정": 0, "종료": 0, "미선정": 0,
            "취소": 0, "등록완료": 0, "상태 확인불가": 0}


def _count_applied_status(counts, status):
    if status.startswith("선정"):
        counts["선정"] += 1
    elif status in counts:
        counts[status] += 1
    else:
        counts["상태 확인불가"] += 1


def _applied_status_count_fields(counts):
    return {"appliedPending": counts["신청중"],
            "appliedSelected": counts["선정"],
            "appliedClosed": counts["종료"],
            "appliedRejected": counts["미선정"],
            "appliedCanceled": counts["취소"],
            "appliedCompleted": counts["등록완료"],
            "appliedStatusUnknown": counts["상태 확인불가"]}


def _applied_status_reason(counts, applied_items,
                           unknown_diags=None):
    expire_targets = (counts["종료"] + counts["미선정"]
                      + counts["취소"] + counts["등록완료"])
    deadline_missing = sum(
        1 for it in applied_items
        if not it.get("applyEndAt") and not it.get("reviewEndAt"))
    reason = (f"신청 상태별 신청중 {counts['신청중']}건·선정 {counts['선정']}건·"
            f"종료 {counts['종료']}건·미선정 {counts['미선정']}건·"
            f"취소 {counts['취소']}건·등록완료 {counts['등록완료']}건·"
            f"상태 확인불가 {counts['상태 확인불가']}건(신청내역 행 미생성)·"
            f"만료 처리 대상 {expire_targets}건·"
            f"마감일 미확보 {deadline_missing}건·발표일 빈칸 "f"{sum(1 for it in applied_items if not it.get('announceAt'))}건")
    if unknown_diags:
        reason += (f"·확인불가토큰"
                   f"[{_unknown_token_summary(unknown_diags)}]")
    return reason

# 신청 목록에서 끝난 상태: appliedItems 대신 removedAppliedIds로 보내
# 후보 행을 '신청함'으로 표시한다(리뷰노트 EXCLUDED_APPLIED_STATUSES와 동일).
EXCLUDED_APPLIED_STATUSES = {"등록완료", "취소", "미선정", "종료"}


def applied_page_evidence(page, cards, requested_path="", link_label=""):
    """신청 목록 페이지라는 내용 근거가 있으면 True.

    내비게이션에 '지원현황'·'신청내역' 문구가 있다는 것만으로는
    인정하지 않는다(프로필 화면에도 같은 메뉴가 있어 가짜
    신청 0건 대조완료가 된다). 다음 중 하나가 있어야 한다.
    (1) 상태 표식(선정·미선정·신청완료 등)이 붙은 카드
    (2) 신청/지원 목록이 비었다는 명시 문구
    (3) 신청 목록 제목(h1~h4·title)과 건수 표기가 함께 있음
    메인으로 리다이렉트된 공개 카드 페이지는 항상 False다
    (디너의여왕 가짜 신청 사고 방지).
    """
    text = clean(page or "")
    from urllib.parse import urlsplit as _us
    final_path = _us(globals().get("LAST_FINAL_URL") or "").path.lower()
    if final_path in ("", "/", "/index.php", "/index.html",
                      "/main.php", "/main"):
        return False
    if cards and any(_explicit_status(c.get("text") or "")
                     or any(m in (c.get("text") or "") for m in
                            ("신청취소", "리뷰작성", "발표일", "선정발표"))
                     for c in cards):
        return True
    if any(m in text for m in APPLIED_EMPTY_MARKERS) or re.search(
            r"(지원한|신청한|참여한|선정된)?\s*(캠페인|내역|목록|지원|신청)"
            r"[^\n]{0,10}(없습니다|없어요|없음)", text):
        return True
    headings = " ".join(
        clean(h) for h in re.findall(
            r"<(?:h[1-4]|title)\b[^>]*>(.*?)</(?:h[1-4]|title)>",
            page or "", flags=re.I | re.S))
    heading_norm = re.sub(r"[^0-9A-Za-z가-힣]", "", headings)
    heading_hit = any(
        re.sub(r"[^0-9A-Za-z가-힣]", "", m) in heading_norm
        for m in APPLIED_STRONG_MARKERS + ("지원현황", "지원 현황",
                                           "신청현황", "참여내역"))
    if heading_hit and re.search(
            r"(지원|신청|선정|참여|총)[^\n]{0,12}\d+\s*(건|개)", text):
        return True
    # 고정 지원현황 경로에 그대로 도달했고 제목이 지원현황이면
    # 건수 표기가 없어도 신청 목록으로 인정한다(메인 리다이렉트와
    # 프로필 화면은 위에서 이미 걸러짐). 내비 문구만으로는 안 된다.
    if (requested_path == VERIFIED_APPLIED_PATH
            and final_path == VERIFIED_APPLIED_PATH and heading_hit):
        return True
    return False


def applied_has_blanks(items):
    return any(it.get("link") and (
        not it.get("benefit") or not it.get("reviewEndAt")
        or not it.get("businessGuide") or not it.get("keywords")
        or not it.get("contact") or not it.get("possibleTime"))
        for it in items)


DETAIL_API_PATH = "/api_p/campaignDetail/fetch_getCampaignData?contentIdx="


def detail_text_from_api(page):
    """상세 JSON을 기존 추출기가 읽는 '라벨: 값' 글로 바꾼다. 아니면 ''."""
    try:
        d = json.loads(page or "")["data"]["contentsData"]
    except (ValueError, KeyError, TypeError):
        return ""
    if not isinstance(d, dict) or not d.get("C_idx"):
        return ""

    def plain(v):
        v = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>", "\n", str(v or ""))
        v = html.unescape(re.sub(r"<[^>]+>", " ", v))
        return re.sub(r"[ \t\xa0]+", " ", v).strip()

    guide = plain(d.get("C_keyword"))
    tip = plain(d.get("C_visit_tip"))
    days = re.search(r"가능\s*일자?\s*[:：]\s*([^\n]+)", guide)
    hours = re.search(r"체험\s*(?:가능\s*)?시간\s*[:：]\s*([^\n]+)", guide)
    when = " ".join(m.group(1).strip() for m in (days, hours) if m) \
        or plain(d.get("C_visit_time"))
    price = _to_int(d.get("C_provision_price")) or 0
    offer = plain(d.get("C_provision"))
    if price >= 1000:
        offer = f"{offer} ({price:,}원)".strip()
    tags = str(d.get("C_keyword_tag") or "").replace("#", " ").split()

    def ymd(key):
        return str(d.get(key) or "").replace("-", ".")

    rows = [
        ("제공 내역", offer),
        ("체험 가능 시간", when),
        ("신청 기간", f"{ymd('C_regi_start_date')} ~ {ymd('C_regi_end_date')}"),
        ("선정 발표", ymd("C_choice_date")),
        ("리뷰 등록 기간", f"{ymd('C_start_date')} ~ {ymd('C_end_date')}"),
        ("키워드", ", ".join(tags)),
        ("주소", plain(d.get("C_address_full"))),
        ("연락처", d.get("C_visit_reservation_phone") or ""),
    ]
    text = "\n".join(f"{k}: {v}" for k, v in rows
                     if str(v or "").strip(" ~"))
    return "\n".join(x for x in (text, "체험 안내", tip, guide) if x)


def fetch_detail(session, link, label, allow_404=False):
    """상세 1건 = 요청 1회. 화면 주소 대신 같은 내용의 JSON을 읽는다."""
    m = re.search(r"/campaign/(\d+)", str(link or ""))
    if not m:
        return fetch(session, link, label, allow_404=allow_404)
    page = fetch(session, BASE_URL + DETAIL_API_PATH + m.group(1), label,
                 allow_404=allow_404) or ""
    return detail_text_from_api(page) or page


def parse_list_api(page):
    """목록 JSON(contentsData)을 카드로 바꾼다. 아니면 빈 목록."""
    try:
        rows = json.loads(page or "")["data"]["contentsData"]
    except (ValueError, KeyError, TypeError):
        return []
    cards = []
    for x in rows:
        cid = _s(x.get("C_idx"))
        title = clean(_s(x.get("C_title")))
        if not cid or not title or _s(x.get("C_state")) != "ONGOING":
            continue
        m = re.match(r"\[([^\]]{1,30})\]\s*(.+)", title)
        channel = _s(x.get("CS_type")).upper()
        if not channel.startswith("BLOG"):
            continue  # 블로그가 아닌 채널(클립·릴스·샤오홍슈 등)
        end = _s(x.get("C_regi_end_date"))[:10]
        offer = clean(_s(x.get("C_provision")))
        _price = _to_int(x.get("C_provision_price")) or 0
        if _price >= 1000:
            offer = f"{offer} ({_price:,}원)".strip()
        applicants = _to_int(x.get("C_volunteer_count"))
        recruit = _to_int(x.get("C_choice_count"))
        cards.append({
            "campaignId": cid,
            "link": f"{BASE_URL}/next/campaign/{cid}",
            "region": m.group(1).replace("/", " ") if m else "",
            "name": m.group(2).strip() if m else title,
            "offer": offer, "applicants": applicants, "recruit": recruit,
            "apply_end": end, "dday": "",
            "text": f"{title}\n{offer}\n블로그 방문형\n"
                    f"신청 {applicants} / 모집 {recruit}\n신청 마감 {end}",
            "nameRecovered": False, "nameBroken": False,
        })
    return cards


def candidate_evaluation(c, applied_ids, seen_ids):
    """(후보/추천 상태, 탈락 사유 키) 반환. 통과면 사유 키는 빈 문자열.

    포함 지역 경쟁률 5:1 이상 또는 신청 300명 이상 = 후보.
    지역 밖 서울·경기·인천 경쟁률 20:1 이상 = 추천(지역 밖 고경쟁률).
    판정 순서·기준은 기존 candidate_status와 동일하고, 탈락 사유만
    함께 돌려줘 후보 스캔 진단(parseStatus)에 남긴다.
    """
    if c["campaignId"] in applied_ids:
        return "", "applied"
    if c["campaignId"] in seen_ids:
        return "", "duplicate_candidate"
    c["name"] = _sanitize_name(c.get("name") or "")
    if not c["link"] or not c["name"]:
        return "", "missing_link_name"
    if is_non_food(c["name"], c.get("offer", "")):
        return "", "channel"
    head = c["text"][:600]
    if _type_excluded_text(head, EXCLUDE_TYPES):
        return "", "channel"
    if _is_closed_text(head):
        return "", "closed"
    if _candidate_deadline_passed(c):
        return "", "deadline_passed"
    a, r = c["applicants"], c["recruit"]
    kind = region_kind(f"{c['region']} {c['name']} {head[:200]}",
                       exclude_text=f"{c['region']} {head[:80]}")
    if kind == "포함" and r and is_easy_gem(
            f"{c['region']} {c['name']}", c.get("offer", ""), a, r):
        return "추천(당첨 쉬움·제공 좋음)", ""
    if not a:
        return "", "applicant_missing"
    if not r and a < 300:
        return "", "recruit_missing"
    if not r:
        if kind == "포함":
            return "후보", ""
        if kind == "추천" and a >= 400:
            return "추천(신청 400명 이상)", ""
        if kind == "제외":
            return "", "excluded_region"
        if kind == "지역밖":
            return "", "outside_region"
        return "", "capital_below_threshold"
    if kind == "포함" and (a / r >= 5 or a >= 300):
        return "후보", ""
    if kind == "포함" and a / r >= 3:
        return "추천(조건은 안 맞지만 추천)", ""
    if kind == "추천" and a >= 400:
        return "추천(신청 400명 이상)", ""
    if kind == "추천" and a / r >= 20:
        return "추천(지역 밖 고경쟁률)", ""
    if kind == "제외":
        return "", "excluded_region"
    if kind == "지역밖":
        return "", "outside_region"
    if kind == "포함":
        return "", "included_below_threshold"
    return "", "capital_below_threshold"


def candidate_status(c, applied_ids, seen_ids):
    """후보/추천 상태 반환, 탈락이면 빈 문자열(기존 호출 호환)."""
    return candidate_evaluation(c, applied_ids, seen_ids)[0]


# 후보 스캔 진단 키 -> parseStatus counts 키. 리뷰노트와 같은 이름을
# 써서 조회 기록에서 플랫폼끼리 같은 의미로 읽히게 한다.
_CANDIDATE_SCAN_COUNT_KEYS = {
    "applied": "candidateAppliedExcluded",
    "duplicate_candidate": "candidateDuplicateCandidate",
    "missing_link_name": "candidateMissingLinkName",
    "channel": "candidateChannelExcluded",
    "closed": "candidateClosedExcluded",
    "applicant_missing": "candidateApplicantMissing",
    "recruit_missing": "candidateRecruitMissing",
    "excluded_region": "candidateExcludedRegion",
    "outside_region": "candidateOutsideRegion",
    "included_below_threshold": "candidateIncludedBelowThreshold",
    "capital_below_threshold": "candidateCapitalBelowThreshold",
}

_REGION_SCAN_COUNT_KEYS = {
    "포함": "candidateIncludedRegionScanned",
    "추천": "candidateCapitalRegionScanned",
    "제외": "candidateExcludedRegionScanned",
    "지역밖": "candidateOutsideRegionScanned",
}


def _new_candidate_scan_stats():
    stats = {"candidateScanned": 0, "candidateUniqueScanned": 0,
             "candidateDuplicateScanned": 0, "candidatePassed": 0,
             "candidateFallback": 0, "candidateFinal": 0,
             # 스캔 0건 진단: 시도 여부·목록 응답 크기·카드 링크 수로
             # 실제 후보 없음과 추출 실패 의심을 구분한다.
             "candidateScanAttempted": 0,
             "candidateExtractionSuspected": 0,
             "candidatePageChars": 0, "candidateCardLinks": 0,
             "candidateCardsExtracted": 0}
    for key in _CANDIDATE_SCAN_COUNT_KEYS.values():
        stats[key] = 0
    for key in _REGION_SCAN_COUNT_KEYS.values():
        stats[key] = 0
    return stats


def _record_candidate_scan(stats, scanned_ids, c, status, reason_key):
    """스캔 카드 1건을 진단에 기록한다. 고유 카드면 True.

    같은 캠페인이 목록에 중복으로 떠도 탈락 사유는 고유 카드
    기준으로 한 번만 세고, 중복 스캔 건수는 따로 센다. 그래서
    고유 스캔 = 기준 통과 + 탈락 사유 합계가 항상 성립한다.
    """
    stats["candidateScanned"] += 1
    cid = str(c.get("campaignId") or "")
    if cid and cid in scanned_ids:
        stats["candidateDuplicateScanned"] += 1
        return False
    if cid:
        scanned_ids.add(cid)
    stats["candidateUniqueScanned"] += 1
    head = (c.get("text") or "")[:600]
    kind = region_kind(
        f"{c.get('region', '')} {c.get('name', '')} {head[:200]}",
        exclude_text=f"{c.get('region', '')} {head[:80]}")
    stats[_REGION_SCAN_COUNT_KEYS[kind]] += 1
    if status:
        stats["candidatePassed"] += 1
    elif reason_key in _CANDIDATE_SCAN_COUNT_KEYS:
        stats[_CANDIDATE_SCAN_COUNT_KEYS[reason_key]] += 1
    return True


def _candidate_scan_reason(stats):
    """parseStatus 사유에 넣을 후보 스캔·탈락 요약(짧게).

    스캔 0건이면 카드 추출 자체가 안 된 것으로 읽히게 명시하고,
    스캔이 있는데 후보 0건이면 탈락 사유 합계로 실제 없음임을
    확인할 수 있게 한다.
    """
    if not stats["candidateScanned"]:
        if not stats.get("candidateExtractionSuspected"):
            return "후보 스캔 0건(스캔 전 중단·추출 여부 미확인)"
        # 메인/목록 응답을 받았는데 카드가 0건이면 실제 후보 없음이
        # 아니라 추출 실패 의심으로 분명히 남긴다(ok로 기록하지 않음).
        return ("후보 스캔 0건·추출 실패 의심"
                f"(목록응답 {stats.get('candidatePageChars', 0)}자·"
                f"카드링크 {stats.get('candidateCardLinks', 0)}건·"
                "카드추출 0건·실제 후보 없음으로 기록하지 않음)")
    return (
        f"후보 스캔 {stats['candidateScanned']}건"
        f"(고유 {stats['candidateUniqueScanned']}·"
        f"중복 {stats['candidateDuplicateScanned']})·"
        f"기준통과 {stats['candidatePassed']}건·"
        f"최소1건추천 {stats['candidateFallback']}건·"
        f"탈락 채널 {stats['candidateChannelExcluded']}·"
        f"마감 {stats['candidateClosedExcluded']}·"
        f"신청자수미추출 {stats['candidateApplicantMissing']}·"
        f"경쟁률확인불가 {stats['candidateRecruitMissing']}·"
        f"지역제외 {stats['candidateExcludedRegion']}·"
        f"지역밖 {stats['candidateOutsideRegion']}·"
        f"경쟁률미달 포함 {stats['candidateIncludedBelowThreshold']}/"
        f"지역밖 {stats['candidateCapitalBelowThreshold']}·"
        f"신청중복 {stats['candidateAppliedExcluded']}·"
        f"링크업체명없음 {stats['candidateMissingLinkName']}")


def fallback_candidate(cards, applied_ids, seen_ids):
    """플랫폼별 최소 1건: 기준 통과가 없을 때 가장 괜찮은 1건 추천."""
    pool = []
    for c in cards:
        if c["campaignId"] in applied_ids or c["campaignId"] in seen_ids:
            continue
        c["name"] = _sanitize_name(c.get("name") or "")
        if not c["link"] or not c["name"]:
            continue
        head = c["text"][:600]
        if _type_excluded_text(head, EXCLUDE_TYPES):
            continue
        if _is_closed_text(head):
            continue
        if _candidate_deadline_passed(c):
            continue  # 최소 1건 추천도 마감 경과는 제외
        kind = region_kind(f"{c['region']} {c['name']} {head[:200]}",
                           exclude_text=f"{c['region']} {head[:80]}")
        if kind not in ("포함", "추천"):
            continue
        a, r = c["applicants"] or 0, c["recruit"] or 0
        ratio = a / r if a and r else 0
        pool.append((0 if kind == "포함" else 1, -ratio, -a, c))
    if not pool:
        return None
    pool.sort(key=lambda x: x[:3])
    return pool[0][3]


# 신청 목록으로 인정하는 링크 라벨(공백·기호 제거 후 비교).
# URL에 mypage 등이 들어 있다는 이유만으로는 후보로 삼지 않는다.
APPLIED_LINK_LABELS = ("지원현황", "신청내역", "신청현황", "지원내역",
                       "참여내역", "참여현황", "신청한캠페인",
                       "지원한캠페인", "내캠페인", "나의캠페인",
                       "선정현황", "선정내역", "체험내역", "신청목록",
                       "지원목록")


def _norm_label(label):
    return re.sub(r"[^0-9A-Za-z가-힣]", "", label or "")


def _extract_anchors(page):
    """(경로, 라벨) 목록. 같은 사이트 링크만, 액션·외부 링크 제외."""
    anchors = []
    for attrs, inner in re.findall(r"<a\b([^>]*)>(.*?)</a>",
                                   page or "", flags=re.I | re.S):
        m = re.search(r"href\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s>]+))",
                      attrs, flags=re.I)
        if not m:
            continue
        href = html.unescape(next(g for g in m.groups() if g is not None)).strip()
        low = href.lower()
        if (not href or href.startswith(("//", "#", "javascript:",
                                         "mailto:", "tel:"))
                or any(k in low for k in ("login", "logout", "sess_destroy",
                                          "partners", "partner",
                                          "advertiser", "business",
                                          "register"))):
            continue
        if href.startswith("http"):
            if not _same_site_url(href):
                continue
            from urllib.parse import urlsplit
            parts = urlsplit(href)
            href = parts.path + (("?" + parts.query) if parts.query else "")
        elif not href.startswith("/"):
            href = "/" + href
        href = href.split("#")[0]
        if not href or href == "/":
            continue
        label = clean(inner)
        if not label:
            am = re.search(r"(?:aria-label|title)\s*=\s*"
                           r"(?:\"([^\"]*)\"|'([^']*)')", attrs, flags=re.I)
            if am:
                label = html.unescape(am.group(1) or am.group(2) or "").strip()
        anchors.append((href, label))
    # RSC 페이로드에만 있는 링크(클라이언트 메뉴)도 같은 필터로 병합
    seen = {(h, _norm_label(l)) for h, l in anchors}
    for href, label in _extract_rsc_anchors(page):
        low = href.lower()
        if (not href or href.startswith(("//", "#", "javascript:"))
                or any(k in low for k in ("login", "logout", "partners",
                                          "advertiser", "register"))):
            continue
        if href.startswith("http"):
            if not _same_site_url(href):
                continue
            from urllib.parse import urlsplit
            parts = urlsplit(href)
            href = parts.path + (("?" + parts.query) if parts.query else "")
        elif not href.startswith("/"):
            href = "/" + href
        href = href.split("#")[0]
        if not href or href == "/" or (href, _norm_label(label)) in seen:
            continue
        seen.add((href, _norm_label(label)))
        anchors.append((href, label))
    return anchors


# 확인된 지원현황 경로(2026-12-21 확인). 신청 목록은 이 경로
# 1개로 고정하고 메인·마이페이지 라벨 탐색을 하지 않는다.
VERIFIED_APPLIED_PATH = "/next/mycampaign"


def _extract_rsc_anchors(page):
    """Next.js RSC flight/JSON 속 href-라벨 쌍 추출.

    클라이언트 렌더링 메뉴는 <a> 태그가 아니라
    self.__next_f 페이로드에 \\"href\\":\\"/next/...\\",
    \\"children\\":\\"지원현황\\" 형태로만 있을 수 있다.
    이스케이프를 풀고 href 주변 창에서 라벨을 찾는다.
    """
    if not page:
        return []
    norm = _normalize_rsc(page)
    known = APPLIED_LINK_LABELS + ("마이페이지",)
    out = []
    for m in re.finditer(r'"href"\s*:\s*"([^"]+)"', norm):
        href = m.group(1).strip()
        window = norm[max(0, m.start() - 200):m.end() + 400]
        label = ""
        cm = re.search(r'"children"\s*:\s*"([^"]{1,40})"', window)
        if cm:
            label = cm.group(1).strip()
        if not label:
            # children 라벨이 없을 때만 주변 창의 알려진 라벨로 보완
            # (이웃 메뉴 라벨을 엉뚱한 href에 붙이는 오인 방지)
            hit = [k for k in known if k in _norm_label(window)]
            if not hit:
                continue
            label = hit[0]
        out.append((href, label))
    return out


def discover_applied_links(page):
    """신청 목록 라벨이 붙은 실제 링크만 (경로, 라벨) 순으로 반환.

    '신청하기' 같은 액션 라벨과 URL 문자열만 그럴듯한 링크는
    제외한다. 정확히 일치하는 라벨을 먼저 둔다.
    """
    ranked = []
    for idx, (href, label) in enumerate(_extract_anchors(page)):
        norm = _norm_label(label)
        if not norm or "하기" in norm:
            continue
        rank = None
        for strong in APPLIED_LINK_LABELS:
            if norm == strong:
                rank = 0
                break
            if norm.startswith(strong):
                rank = 1
                break
            if strong in norm and len(norm) <= len(strong) + 4:
                rank = 2
                break
        if rank is not None:
            ranked.append((rank, idx, href, label))
    ranked.sort()
    out, seen = [], set()
    for _rank, _idx, href, label in ranked:
        if href not in seen:
            seen.add(href)
            out.append((href, label))
    return out


def discover_applied_path(session, page):
    """호환용: 신청 목록 라벨 링크의 경로만 반환(추측 경로 없음)."""
    return [href for href, _label in discover_applied_links(page)]


def discover_mypage_path(page):
    """'마이페이지' 라벨이 붙은 실제 링크 1개. 없으면 빈 문자열."""
    for href, label in _extract_anchors(page):
        if _norm_label(label) == "마이페이지":
            return href
    return ""


def _anchor_labels(page, limit=20):
    """진단용: 페이지에서 발견한 링크 라벨 목록(추가 접속 없음)."""
    labels = []
    for _href, label in _extract_anchors(page):
        if label and label not in labels:
            labels.append(label[:30])
        if len(labels) >= limit:
            break
    return labels


# 메인에서 카드가 0건일 때만 쓰는 목록 링크 폴백. 경로를 추측하지
# 않고 이미 받은 메인 응답의 실제 링크 중 라벨이 정확히 캠페인
# 목록을 가리키는 것만 1개 고른다(검색 상한 안에서 1회만 추가).
_LIST_LINK_LABELS = ("캠페인", "체험단", "전체캠페인", "캠페인목록",
                     "체험단목록", "방문형캠페인", "블로그캠페인",
                     "체험단신청", "캠페인신청", "방문형", "블로그")
_LIST_LINK_GENERIC_LABELS = ("전체보기", "더보기", "목록보기")


def _discover_campaign_list_path(page):
    for href, label in _extract_anchors(page):
        norm = _norm_label(label)
        low = href.lower()
        if (not href or href == "/" or "mycampaign" in low
                or re.search(r"/campaigns?/\d+", low)
                or any(k in low for k in ("login", "logout", "mypage",
                                          "apply", "notice", "event"))):
            continue
        if norm in _LIST_LINK_LABELS or (
                any(k in norm for k in ("캠페인", "체험단"))
                and not any(k in norm for k in ("마이", "신청현황",
                                                "신청내역", "선정"))):
            return href
        if norm in _LIST_LINK_GENERIC_LABELS and any(
                k in low for k in ("campaign", "list", "category",
                                   "experience")):
            return href
    return ""



def _main_detail_priority(c):
    """상세 슬롯 배분: 본 리스트 상위·리뷰마감/체험시간 빈칸부터 연다.

    총 상세 상한(8건, 리뷰노트·강남 5건)은 그대로 두고 신청내역
    빈칸 보완이 후보 슬롯을 먼저 가져가지 않게 한다(2026-12-22
    시간 확보율 53% 개선). 신청자수 미상(상세에서 확인) 후보는
    본 후보 가능성으로 보고 모집 인원이 적은 순으로 뒤에 둔다.
    2026-12-24 결산에서 활성 후보 116건 중 리뷰 마감 미충전
    57건(49.1%)·체험시간 미충전 41건(35.3%)으로 가장 높아,
    본 후보 안에서는 이 둘의 빈칸 수(0~2)를 빈칸 점수보다 앞선
    티어로 두고 가중치도 각 5로 올렸다(제공·신청마감 2, 신청자수
    1은 그대로). 마감 임박(dday<=2) 티어는 기존대로 그 앞에 둔다.
    상한·간격·실패 시 중단·슬롯 예약은 바꾸지 않는다.
    """
    a = c.get("applicants") or 0
    r = c.get("recruit") or 0
    ratio = a / r if a and r else 0
    main = c.get("cand_status") in (None, "", "후보") and (
        ratio >= 5 or a >= 300 or not a)
    text = c.get("text") or c.get("cardText") or ""

    def _missing(v):
        s = str(v or "").strip()
        return (not s or s in ("-", "#", "없음", "없음(미확인)")
                or s.startswith(("확인 불가", "확인불가", "미표시",
                                 "미확인", "확인 필요", "추출 실패")))

    t = c.get("experience_time") or c.get("possibleTime") or ""
    if _missing(t):
        try:
            t = extract_experience_time(text)
        except Exception:
            t = ""
    time_missing = _missing(t)
    review = c.get("review_end") or c.get("reviewEndAt") or ""
    if _missing(review):
        # 카드 텍스트에 이미 리뷰 마감이 있으면 상세 없이 카드
        # 폴백으로 채워지므로 빈칸으로 세지 않는다(추가 요청 없음).
        # 필드가 비어 있다는 이유만으로 슬롯을 쓰지 않게 한다.
        try:
            review = (extract_deadline(text, ["리뷰 마감", "후기 마감"])
                      or _relative_review_deadline(text))
        except Exception:
            review = ""
    review_missing = _missing(review)
    try:
        dday = _card_dday_days(str(c.get("dday", "")) + " " + str(text))
    except Exception:
        dday = 999
    core = int(time_missing) + int(review_missing)
    blank = ((5 if time_missing else 0)
             + (5 if review_missing else 0)
             + (2 if _missing(c.get("offer") or c.get("benefit")) else 0)
             + (2 if _missing(c.get("apply_end") or c.get("applyEndAt")) else 0)
             + (1 if not a or not r else 0))
    urgent = 0 if dday <= 2 else 1
    return (0 if main else 1, urgent, -core, -blank, -ratio, -a,
            r or 9999, dday)


def main():
    global PARSE_STARTED_AT, STOP, STOP_KIND, STOP_REASON
    now = kst_now()
    PARSE_STARTED_AT = now.strftime("%Y-%m-%dT%H:%M:%S+09:00")
    allowed, reason = schedule_allowed(now)
    if not allowed:
        print(f"스케줄 실행 건너뜀 ({reason})", flush=True)
        if os.environ.get("GITHUB_EVENT_NAME") == "schedule" and WEBHOOK_URL:
            try:
                send_webhook(requests.Session(), [], [],
                             status="skipped_window",
                             reason=f"예약 실행이 허용 창을 벗어나 스킵: {reason}")
            except Exception as exc:
                print(f"스킵 기록 전송 실패: {type(exc).__name__}", flush=True)
        return
    if not WEBHOOK_URL:
        print("APPS_SCRIPT_WEBHOOK_URL이 설정되지 않아 건너뜁니다.", flush=True)
        return
    if not AUTH_RAW:
        print(f"{AUTH_ENV_NAME}가 설정되지 않아 건너뜁니다.", flush=True)
        send_webhook(requests.Session(), [], [], status="config_missing",
                     reason=f"{AUTH_ENV_NAME} 미설정/빈값")
        return
    cookie = _clean_cookie_header(AUTH_RAW)
    names = [p.split("=", 1)[0].strip() for p in cookie.split(";") if "=" in p]
    print(f"{AUTH_ENV_NAME} 쿠키 이름 {len(names)}개: {', '.join(names)}",
          flush=True)
    session = requests.Session()
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                      "AppleWebKit/537.36 (KHTML, like Gecko) "
                      "Chrome/159.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml",
        "Referer": BASE_URL + "/",
        "Cookie": cookie,
    })

    # 1단계: 내 신청 목록. 확인된 지원현황 경로 1개로 고정한다.
    # 메인·마이페이지 라벨 탐색·경로 추측·후보 순회는 하지 않는다.
    applied_cards = []
    applied_checked = False
    diag_labels = []
    page = fetch(session, urljoin(BASE_URL, VERIFIED_APPLIED_PATH),
                 f"신청 목록({VERIFIED_APPLIED_PATH})", allow_404=True)
    if not STOP and page:
        cards = parse_json_cards(page) or parse_cards(page)
        if applied_page_evidence(page, cards, VERIFIED_APPLIED_PATH,
                                 "지원현황"):
            print(f"신청 목록 근거 확인: {VERIFIED_APPLIED_PATH} "
                  f"(카드 {len(cards)}건)", flush=True)
            applied_cards = cards
            applied_checked = True
        else:
            diag_labels = _anchor_labels(page)
            print(f"신청 목록 {VERIFIED_APPLIED_PATH}: 신청 목록 내용 "
                  f"근거 없음(카드 {len(cards)}건) -> 다른 경로를 "
                  "추측해 순회하지 않고 확인불가로 분리", flush=True)
    if STOP and STOP_KIND == "auth_expired":
        # 목록 JSON은 로그인 없이도 열린다(2026-12-28 확인). 로그인이 풀린
        # 회차도 쿠키를 빼고 후보 수집은 계속한다. 신청 대조만 확인불가.
        print("로그인 만료 추정 -> 쿠키 없이 후보 목록만 수집합니다.", flush=True)
        STOP, STOP_KIND, STOP_REASON = False, "", ""
        session.headers.pop("Cookie", None)
        diag_labels = ["로그인 만료 추정(공개 목록만 수집)"]
    # 후보 수집용 메인은 신청 목록 확인 뒤 1회만 연다.
    home = ""
    if not STOP:
        home = fetch(session, BASE_URL + "/", "메인", allow_404=True) or ""
    if STOP:
        print(f"{PLATFORM_NAME} 인증/접속 실패로 중단합니다. 재시도하지 않습니다.",
              flush=True)
        # 후보 스캔 전에 중단된 회차는 스캔 0건으로 남겨, 스캔했는데
        # 후보가 없는 회차와 구분한다(사유는 중단 사유가 우선).
        send_webhook(session, [], [],
                     counts={"detailCalls": 0, "candidateScanned": 0,
                             "candidateUniqueScanned": 0,
                             "candidateScanAttempted": 0,
                             "candidateExtractionSuspected": 0})
        return
    if not applied_checked:
        print("신청 목록 근거를 확인하지 못해 신청목록 확인불가로 "
              "후보 수집만 계속합니다(신청 0건으로 기록하지 않음).",
              flush=True)
        applied_cards = []
    applied_ids = {c["campaignId"] for c in applied_cards if c["campaignId"]}
    print(f"신청 목록 카드 {len(applied_cards)}건 추출 "
          f"(대조 {'완료' if applied_checked else '불가'})", flush=True)

    applied_items = []
    removed_applied_ids = []
    status_counts = _new_applied_status_counts()
    unknown_diags = []
    for c in applied_cards:
        _st = status_of(c["text"])
        _count_applied_status(status_counts, _st)
        if _st in EXCLUDED_APPLIED_STATUSES:
            if c["campaignId"]:
                removed_applied_ids.append(str(c["campaignId"]))
            continue
        if _st == APPLIED_STATUS_UNKNOWN:
            # 행은 만들지 않고 본 표식 후보만 진단으로 남긴다.
            unknown_diags.append({"tokens":
                _unknown_status_tokens(
                    (c.get("statusPrefixText") or "")
                    + "\n" + (c.get("text") or ""),
                    c.get("statusAttrTokens"))})
            continue  # 상태 미검증: 신청내역 행을 만들지 않는다
        c["name"] = _sanitize_name(c.get("name") or "")
        if not c["name"]:
            c["name"] = "(업체명 확인불가)"  # 신청 대조 기록은 보존
        a, r = c["applicants"], c["recruit"]
        applied_items.append({
            "platform": PLATFORM_NAME,
            "status": _st,
            "region": c["region"],
            "storeName": c["name"],
            "benefit": clean_offer_value(c["offer"]),
            "possibleDays": "",
            "possibleTime": extract_experience_time(c["text"]),
            "impossibleDays": "",
            "applyEndAt": (extract_deadline(
                c["text"], ["신청 마감", "모집 마감", "마감"])
                or extract_dday_deadline(c["text"])),
            "reviewEndAt": extract_deadline(
                c["text"], ["리뷰 마감", "후기 마감"]),
            "announceAt": c.get("announce_at") or extract_deadline(c["text"], ["선정 발표", "발표일", "발표"]),
            "contact": extract_contact_detail(c["text"]),
            "link": c["link"],
            "campaignId": c["campaignId"],
            "businessGuide": extract_guide_detail(c["text"]),
            "postingGuide": _posting_guide_from_detail(c.get("text") or ""),
            "keywords": extract_keywords_detail(c["text"]),
            "applicants": a,
            "recruit": r,
            "competitionRatio": round(a / r, 1) if a is not None and r else "",
        })

    # 2단계: 후보 수집 (검색 최대 4회)
    candidates = {}
    all_cards = []
    search_calls = 0
    scan_stats = _new_candidate_scan_stats()
    scanned_ids = set()

    def collect(label, page):
        diag = {}
        cards = parse_list_api(page) or parse_json_cards(page)
        if cards:
            diag = {"source": "json", "linkMatches": len(cards),
                    "cards": len(cards), "pageChars": len(page or "")}
        else:
            cards = parse_cards(page, diag)
        scan_stats["candidateScanAttempted"] = 1
        scan_stats["candidatePageChars"] += diag.get("pageChars", 0)
        scan_stats["candidateCardLinks"] += diag.get("linkMatches", 0)
        scan_stats["candidateCardsExtracted"] += len(cards)
        all_cards.extend(cards)
        kept = 0
        for c in cards:
            st, reject_key = candidate_evaluation(
                c, applied_ids, candidates)
            _record_candidate_scan(scan_stats, scanned_ids, c, st,
                                   reject_key)
            if st:
                c["cand_status"] = st
                candidates[c["campaignId"]] = c
                kept += 1
        print(f"지역 검색 {label}: 카드 {len(cards)}건"
              f"(출처 {diag.get('source', '?')}·링크 "
              f"{diag.get('linkMatches', 0)}건), "
              f"기준 통과 신규 {kept}건", flush=True)
        return cards

    searched_paths = []
    for label, path in SEARCH_URLS:
        if STOP or search_calls >= MAX_SEARCH_CALLS:
            break
        search_calls += 1
        searched_paths.append(path)
        if path == "/" and home:
            page = home  # 메인 재요청 없이 재사용(접속 횟수 절감)
            print("지역 검색(메인): 첫 메인 응답 재사용", flush=True)
        else:
            page = fetch(session, urljoin(BASE_URL, path),
                         f"지역 검색({label})", allow_404=True)
        if STOP:
            break
        if not page:
            print(f"지역 검색 {label}: 응답 없음/404", flush=True)
            scan_stats["candidateScanAttempted"] = 1
            continue
        collect(label, page)
    # 메인에서 카드가 전혀 안 나오면 경로를 추측하지 않고, 메인
    # 응답에 실제로 있는 캠페인 목록 링크 1개만 검색 상한 안에서
    # 추가로 연다. 그래도 0건이면 추출 실패 의심으로 기록한다.
    if not all_cards and not STOP and search_calls < MAX_SEARCH_CALLS:
        list_path = _discover_campaign_list_path(home)
        if list_path and list_path not in searched_paths:
            search_calls += 1
            print(f"메인 카드 0건 -> 목록 링크 폴백 1회: {list_path}",
                  flush=True)
            page = fetch(session, urljoin(BASE_URL, list_path),
                         "지역 검색(목록 링크)", allow_404=True)
            if not STOP and page:
                collect("목록 링크", page)
    if not scan_stats["candidateScanned"] and not STOP:
        scan_stats["candidateExtractionSuspected"] = 1

    # 3단계: 신규 후보 상세 최대 8건 (체험 시간·마감 확인)
    if not candidates and not STOP:
        fb = fallback_candidate(all_cards, applied_ids, candidates)
        if fb:
            fb["cand_status"] = "추천(플랫폼별 최소 1건)"
            candidates[fb["campaignId"]] = fb
            scan_stats["candidateFallback"] = 1
            print(f"기준 통과 후보 없음 -> 최소 1건 추천: {fb['name'][:40]}",
                  flush=True)
    ordered = gem_first(cap_candidates(
        sorted(candidates.values(), key=_main_detail_priority)))
    detail_calls = 0
    candidate_detail_cap = MAX_DETAIL_CALLS  # 본 후보 우선, 신청내역 보완은 남은 슬롯만
    for c in ordered:
        if detail_calls >= candidate_detail_cap or STOP:
            break
        detail_calls += 1
        detail = fetch_detail(session, c["link"], "상세",
                              allow_404=True) or ""
        if STOP:
            break
        text = clean(detail)
        _mark_detail_result(c, text)
        c["offer"] = extract_offer_v2(text, c.get("offer", ""))
        c["experience_time"] = (extract_experience_time(text)
                                or extract_experience_time(c["text"]))
        c["apply_end"] = (
            extract_period_end(text, ["신청기간", "모집 및 선정 기간",
                                      "모집기간", "신청 기간",
                                      "리뷰어 신청기간", "캠페인 신청기간"])
            or extract_deadline(text, ["신청 마감", "모집 마감", "마감"])
            or extract_dday_deadline(text)
            or extract_deadline(c.get("text", ""),
                                ["신청 마감", "모집 마감", "마감"])
            or extract_dday_deadline(c.get("text", "")))
        c["review_end"] = (
            extract_period_end(text, ["리뷰 등록기간", "리뷰등록 기간",
                                      "콘텐츠 등록기간", "리뷰 기간",
                                      "리뷰 등록", "리뷰 마감"])
            or extract_deadline(text, ["리뷰 마감", "후기 마감"])
            or _relative_review_deadline(text))
        _a, _r = c["applicants"] or 0, c["recruit"] or 0
        print(f"상세 확인 id={c['campaignId']} {c['name'][:30]} "
              f"신청 {_a}명·모집 {_r}명 "
              f"{(_a / _r if _a and _r else 0):.1f}대1 "
              f"체험시간={c['experience_time'] or '미확인'}", flush=True)

    print(f"{PLATFORM_NAME} 후보 {len(ordered)}건 (검색 {search_calls}회, "
          f"상세조회 {detail_calls}회), 신청내역 반영 {len(applied_items)}건",
          flush=True)
    # 남은 상세 슬롯(상한 내)으로 신청내역 빈칸 보완: 선정 우선·날짜 로테이션.
    if not STOP:
        detail_calls = enrich_applied_items(
            session, applied_items, detail_calls, fetch_detail, clean,
            MAX_DETAIL_CALLS)
    # 상세 상한으로 못 연 후보도 카드 텍스트에서 마감·시간 보완
    # (추가 요청 없음, 2026-12-23: 신청마감 빈칸 54/149·리뷰마감 83/149)
    for c in ordered:
        _card_text = c.get("text", "")
        if not c.get("apply_end"):
            c["apply_end"] = (extract_deadline(_card_text, ["신청 마감", "모집 마감", "마감"])
                or extract_dday_deadline(_card_text))
        if not c.get("review_end"):
            c["review_end"] = (extract_deadline(_card_text, ["리뷰 마감", "후기 마감"])
                or _relative_review_deadline(_card_text))
        if not c.get("experience_time"):
            c["experience_time"] = extract_experience_time(_card_text)
    # 상세 enrich 뒤 신청 마감 경과 재검사(날짜/D+ 기준, 미확인 포함)
    _passed = [c for c in ordered if _candidate_deadline_passed(c)]
    if _passed:
        print(f"신청 마감 경과 후보 {len(_passed)}건 제외(상세·카드 날짜 기준)", flush=True)
    ordered = [c for c in ordered if c not in _passed]

    candidate_items = [
        candidate_item(c, possible_time=c.get("experience_time", ""),
                       apply_end=c.get("apply_end", ""),
                       review_end=c.get("review_end", ""),
                       applied_checked=applied_checked,
                       status=c.get("cand_status", "후보"))
        for c in ordered]
    scan_stats["candidateFinal"] = len(candidate_items)
    scan_reason = _candidate_scan_reason(scan_stats)
    print(f"{PLATFORM_NAME} {scan_reason}", flush=True)
    # 스캔 진단을 사유 맨 앞에 둔다. 신청 상태 요약·발견 라벨이
    # 길어도 300자 절단에서 스캔 건수·탈락 사유가 먼저 남는다.
    if applied_checked:
        final_reason = (scan_reason + "·"
                        + _applied_status_reason(status_counts, applied_items,
                                                 unknown_diags))
    else:
        final_reason = (scan_reason
                        + "·신청 목록 내용 근거 확인 불가(고정 경로 "
                        "/next/mycampaign, 발견 라벨: "
                        + ",".join(diag_labels[:12]) + ")")
    # 스캔 0건(추출 실패 의심)이면 신청 대조가 됐어도 ok로 남기지
    # 않고 not_found로 기록한다. 신청 대조 여부는 appliedChecked
    # counts와 후보 항목 필드에 따로 남는다.
    _status = (None if applied_checked
               and not scan_stats["candidateExtractionSuspected"]
               else "not_found")
    send_webhook(session, applied_items, candidate_items,
                 removed_applied_ids=removed_applied_ids,
                 applied_checked=applied_checked,
                 status=_status,
                 reason=final_reason,
                 counts={"detailCalls": detail_calls,
                         "appliedChecked": 1 if applied_checked else 0,
                         "removed": len(removed_applied_ids),
                         **_applied_status_count_fields(status_counts),
                         **scan_stats,
                         "searchCalls": search_calls,
                         "searchCards": len(all_cards)})


if __name__ == "__main__":
    try:
        main()
    except Exception as _exc:
        # 예상 못 한 크래시도 조회 기록에 남긴다(비밀값·예외문구 제외).
        _exc_line = _exc.__traceback__.tb_lineno if _exc.__traceback__ else 0
        print(f"예상 못 한 오류({type(_exc).__name__} line={_exc_line} key={_exc.args[0] if isinstance(_exc, KeyError) and _exc.args else ''}) -> "
              "parseStatus error 전송 시도", flush=True)
        if WEBHOOK_URL and not _WEBHOOK_ATTEMPTED:
            try:
                if not PARSE_STARTED_AT:
                    PARSE_STARTED_AT = (
                        globals().get("kst_now") or
                        globals().get("get_kst_now"))().strftime(
                        "%Y-%m-%dT%H:%M:%S+09:00")
                send_webhook(requests.Session(), [], [],
                             status="error",
                             reason=f"예상 못 한 오류 "
                                    f"({type(_exc).__name__})")
            except Exception:
                pass
        raise
