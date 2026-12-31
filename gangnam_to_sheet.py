"""강남맛집 캠페인 목록 파싱 -> 체험단 시트 웹훅 전송.

신청 목록 대조:
- 저장소 비밀값 GANGNAM_AUTH(사용자가 복사한 로그인 Cookie 값)가 있으면
  고정 토큰/장기 쿠키 우선으로 사용한다. 값은 코드·로그에 남기지 않는다.
  쿠키가 옛 주소(xn--939au0g4vj8sq.net) 발급이라 새 주소
  (gangnam-review.net)에서 세션이 인정되는지는 실행 로그로만 확인한다.
- 신청 목록(나의 캠페인) 경로는 목록 페이지 HTML의 메뉴 링크
  ('나의 캠페인'·'신청한 캠페인'·'마이페이지'·'내 정보')에서 먼저 찾고,
  없으면 후보 경로(APPLIED_CANDIDATE_PATHS)를 최대 3개까지만 시도한다.
  환경변수 GANGNAM_APPLIED_URL로 경로를 직접 지정할 수도 있다.
- 인증 실패(로그인 페이지·옛 주소로 이동, 로그인 폼 표시)면 따라가지 않고
  기존 목록 파싱은 유지하되 후보에 status="신청목록 확인불가"를 붙이고
  로그에 남긴다. 인증이 통하면 신청 목록을 웹훅 payload appliedItems로
  신청내역에 반영하고, 이미 신청한 캠페인은 후보에서 제외한다.
- GANGNAM_AUTH가 없으면 기존처럼 목록만 파싱하고 신청목록 확인불가로 표시한다.
- 신청 목록 대조와 후보 수집은 분리한다(2026-12-22 사용자 지시):
  신청 목록만의 실패(인증 실패·경로/구조 문제로 표식 없음·404·401)는
  후보 상세 수집을 막지 않고, 후보 수집이 정상으로 끝났으면 실행 상태는
  ok로 기록하며 신청 목록 대조만 확인불가(appliedChecked=0, 사유에 진단
  서명)로 남긴다. 단 403·429·503·캡차·제한 문구·반복 타임아웃 같은
  플랫폼 제한/이상 신호는 신청 목록에서 나와도 그 회차 요청을 전부
  멈추고 제한 상태로 기록한다(후보 수집 정상으로 덮지 않는다).

접속 제한 예방(리뷰노트 방식):
- 하루 2번, 평일 06:15/15:15·주말 06:15/15:15 KST 실행만 허용(10분 창).
  수동 검증은 GANGNAM_FORCE_RUN=1. 후보는 candidateItems, 실행 상태는
  parseStatus로 웹훅에 실어 보낸다(중단 회차 포함). 신청 목록은
  신청중 탭만이 아니라 선정/체험중 탭 링크까지 같은 요청 상한 안에서
  대조한다.
- 목록 페이지 최대 4회, 신청 목록 최대 6회(404 후보 탐색 포함),
  상세 조회 최대 5회, 간격 10초.
- 목록은 지역 검색 4회다(2026-12-28 변경). 검색어 하나당 최신 28건만
  나와 '인천' 검색은 제외 지역으로 차고 강서·영등포·고양은 아예
  빠졌다. 아침은 부평·서울 강서·영등포·부천, 오후는 계양·서해·
  고양·김포로 나눠 8개 지역을 하루 한 번씩 본다.
- 카드 제목의 [시도 구] 표기로 지역을 먼저 판정한다. 비수도권·제외
  지역·음식점이 아닌 곳은 상세를 열지 않고 버린다. 부천(원미 제외)과
  인천 중구(영종 제외)는 상세 주소로 확인된 것만 보낸다.
- 경쟁률 3대1 이상, 신청 300명 이상, 제공 5만원 이상 중 하나면
  후보로 보낸다. 상세 5회는 알짜 조건·마감 임박·제공 금액 순으로
  쓰고, 상세를 못 연 후보도 카드 값으로 보낸다(detailChecked=False).
- 체험시간은 가이드라인과 '방문 및 예약' 안에서만 읽는다. 페이지
  하단 고객센터 운영시간(am 9:00~)을 매장 시간으로 읽던 문제를
  고쳤다. 상세에 시간이 없으면 '체험시간 미표시(상세에 없음)'이다.
- 상세에서는 업체명(p.tit)·제공(p.sub_tit)·체험 가능 요일/시간
  (가이드라인)·신청 마감(캠페인 신청기간 끝)·리뷰 마감(리뷰 등록기간
  끝)·연락처(가이드라인·방문 및 예약 안 전화번호만)·키워드를 추출한다.
  목록 카드 제목·제공도 확보해 상세 추출 실패 시 폴백으로 쓴다.
  페이지에 없는 값은 비워 둔다(2026-12-20, 후보 행이 전부 비어 있던 문제).
- 타임아웃·429·403·제한 문구면 그 회차 요청을 전부 멈추고 재시도하지 않는다.
자격증명은 코드에 넣지 않는다. 웹훅 URL·인증값은 환경변수로만 받는다.
"""

import html
import os
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urljoin, urlsplit

import requests

from candidate_filter_common import is_non_food, known_details

BASE_URL = "https://gangnam-review.net"
WEBHOOK_URL = os.environ.get("APPS_SCRIPT_WEBHOOK_URL", "").strip()
AUTH_RAW = os.environ.get("GANGNAM_AUTH", "").strip()
# 신청 목록 경로를 환경변수로 직접 지정할 수 있다(전체 URL 또는 경로).
APPLIED_URL_OVERRIDE = os.environ.get("GANGNAM_APPLIED_URL", "").strip()
# 목록 HTML 메뉴 링크에서 못 찾을 때만 시도하는 후보 경로.
# 확인된 실주소만 둔다. 추측 경로(/bbs/mypage.php·/cp/mypage.php·
# /cp/my.php·/mypage/campaigns·/mypage/)는 2026-12-22~23 매 회차
# 경로문제추정으로 반복 확인돼 2026-12-24 제거했다(회차당 신청
# 목록 요청 5회->실주소+ajax 힌트 최대 2회). 메뉴 링크·환경변수
# 지정·스크립트 ajax 힌트 경로는 그대로 쓴다.
APPLIED_CANDIDATE_PATHS = [
    "/mypage/index.php",  # 2026-12-20 인증 통과·신청 목록 대조 확인된 실주소
]
MAX_APPLIED_CALLS = 6
OLD_DOMAIN_MARK = "xn--939au0g4vj8sq"

# 목록 URL은 환경변수로 교체 가능(쉼표 구분, 최대 4개만 사용)
MAX_LIST_CALLS = 4
# 회차별 검색 지역. '강서'만 넣으면 부산 강서가 섞여 '서울 강서'로 찾는다.
SEARCH_REGIONS_MORNING = ["부평", "서울 강서", "영등포", "부천"]
SEARCH_REGIONS_EVENING = ["계양", "서해", "고양", "김포"]


def default_search_regions(hour=None):
    """KST 12시 전이면 아침 지역, 아니면 오후 지역(강제 실행도 시각 기준)."""
    if hour is None:
        hour = datetime.now(timezone(timedelta(hours=9))).hour
    return list(SEARCH_REGIONS_MORNING if hour < 12
                else SEARCH_REGIONS_EVENING)


DEFAULT_SEARCH_REGIONS = default_search_regions()
DEFAULT_LIST_URLS = [BASE_URL + "/cp/?stx=" + quote(r)
                     for r in DEFAULT_SEARCH_REGIONS]
_env_urls = [u.strip() for u in os.environ.get("GANGNAM_LIST_URLS", "").split(",") if u.strip()]
LIST_URLS = (_env_urls or DEFAULT_LIST_URLS)[:MAX_LIST_CALLS]
SEARCH_REGIONS = ([""] * len(LIST_URLS) if _env_urls
                  else DEFAULT_SEARCH_REGIONS[:len(LIST_URLS)])

# 실행 창(2026-12-20 재설계): 평일 06:15, 15:15 / 주말 06:15, 15:15 KST부터 45분
SCHEDULE_WEEKDAY_KST = ((6, 15), (15, 15))
SCHEDULE_WEEKEND_KST = ((6, 15), (15, 15))
SCHEDULE_WINDOW_MINUTES = 45
try:
    MAX_DETAIL_CALLS = min(max(int(os.environ.get(
        "GANGNAM_DETAIL_LIMIT", "5").strip() or "5"), 0), 5)
except ValueError:
    MAX_DETAIL_CALLS = 5
DETAIL_REQUEST_DELAY = 10.0
LIST_PAGE_DELAY = 10.0

STOP_REQUESTS = False

PLATFORM_NAME = "강남맛집"
PARSE_STARTED_AT = ""
STOP_KIND = ""
STOP_REASON = ""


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
                from urllib.parse import urlsplit as _usp
                mark_stop("auth_expired",
                          f"{label} 외부 로그인으로 이동 -> 인증 만료 추정 "
                          f"(최종경로={_usp(target).path or '/'} "
                          "로그인문구=미확인 카드=0건 판정=쿠키만료추정)")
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
        or not it.get("announceAt")
        or not it.get("businessGuide") or not it.get("keywords")
        or not it.get("contact") or not it.get("possibleTime")
        or not it.get("address")))


def _merge_cards(old, new):
    """중복 카드 병합: 신청자수·명시 상태·긴 업체명/제공을 우선한다."""
    def score(c):
        return (1 if _explicit_status(c.get("text") or "") else 0,
                1 if c.get("applicants") is not None else 0,
                len(c.get("name") or ""), len(c.get("offer") or ""))
    keep, other = (new, old) if score(new) > score(old) else (old, new)
    for k, v in other.items():
        if not keep.get(k) and v:
            keep[k] = v
    if other.get("text") and other["text"] not in (keep.get("text") or ""):
        # 상태 배지/신청자수가 한쪽에만 있을 수 있어 텍스트를 합친다.
        keep["text"] = ((keep.get("text") or "") + "\n"
                        + other["text"])[:6000]
    return keep



def mark_stop(kind, reason):
    """첫 중단 사유만 parseStatus용으로 남긴다(비밀값 금지)."""
    global STOP_REQUESTS, STOP_KIND, STOP_REASON
    STOP_REQUESTS = True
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
    # 캡차·타임아웃·인증 만료 중단은 not_found/ok로 덮지 않는다.
    # (신청 목록만의 실패는 STOP을 세우지 않으므로 ok 기록이 가능하다.)
    if STOP_KIND in ("restricted", "timeout", "auth_expired", "error") \
            and status in (None, "not_found", "ok"):
        status = STOP_KIND
        reason = STOP_REASON or reason
    if status is None:
        status = STOP_KIND or ("stopped" if STOP_REQUESTS else "ok")
    _reason = reason or STOP_REASON
    if status in ("restricted", "timeout") and "다음" not in _reason:
        # 403·타임아웃은 재시도하지 않고 다음 정기 회차에 1회만
        # 확인한다(쿨다운). 조회 기록만 봐도 알 수 있게 사유에 남긴다.
        _reason = f"{_reason} (재시도 없음, 다음 정기 회차 1회 확인)"
    return {
        "platform": PLATFORM_NAME,
        "status": status,
        "reason": _reason[:600],
        "startedAt": PARSE_STARTED_AT,
        "slot": _scheduled_slot_label(PARSE_STARTED_AT or None),
        "finishedAt": get_kst_now().strftime("%Y-%m-%dT%H:%M:%S+09:00"),
        "forced": os.environ.get("GANGNAM_FORCE_RUN", "").strip() == "1",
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
                 reason="", counts=None, items=None, removed_applied_ids=None,
                 applied_checked=False):
    applied_items = _dedupe_payload_items(applied_items)
    candidate_items = _dedupe_payload_items(candidate_items)
    """후보(candidateItems)·실행상태(parseStatus)까지 실어 웹훅 전송.

    중단(인증 만료·타임아웃·제한) 회차도 이 함수로 보내 조회 기록에
    남긴다. 인증 헤더는 웹훅으로 보내지 않는다.
    """
    merged_counts = {"applied": len(applied_items),
                      "candidates": len(candidate_items)}
    merged_counts.update(counts or {})
    global _WEBHOOK_ATTEMPTED
    _saved_auth = {k: session.headers.pop(k)
                   for k in ("Cookie", "Authorization")
                   if k in session.headers}
    _WEBHOOK_ATTEMPTED = True
    if not WEBHOOK_URL.lower().startswith("https://"):
        session.headers.update(_saved_auth)
        raise ValueError("웹훅 URL이 https가 아니어서 전송 중단")
    hook = session.post(WEBHOOK_URL, json={
        "items": items or [],
        "appliedItems": applied_items,
        "candidateItems": candidate_items,
        "removedAppliedIds": (list(dict.fromkeys(str(x) for x in (removed_applied_ids or []) if str(x)))
                              if applied_checked else []),
        "parseStatus": parse_status_payload(status, reason, merged_counts),
    }, timeout=60)
    session.headers.update(_saved_auth)
    hook.raise_for_status()
    print("시트 반영 결과:", hook.text[:500], flush=True)



# --- 블로그 체험단 N~U열용 상세 추출 (2026-12-22) ---
# 이미 연 상세 텍스트/JSON에서만 뽑는다(추가 요청 없음). 값이 없으면
# 빈 문자열로 두고 지어내지 않는다. 포스팅 가이드는 체험 가이드와
# 라벨을 분리해 섞지 않는다.
_ADDR_LABEL_RE = re.compile(
    r"^(?:전체\s*)?(?:주소|위치|찾아오시는\s*길|오시는\s*길|매장\s*주소)"
    r"\s*[:：]?\s*")
_ADDR_ROAD_RE = re.compile(r"[가-힣0-9]+(?:대로|로|길)\s*\d+(?:-\d+)?")
_ADDR_DONG_RE = re.compile(r"[가-힣]+(?:동|읍|면|리)\s*\d+(?:-\d+)?(?:번지)?")
_ADDR_REGION_RE = re.compile(
    r"서울|인천|경기|부산|대구|광주|대전|울산|세종|강원|충북|충남|"
    r"전북|전남|경북|경남|제주|[가-힣]+(?:시|군|구)\s")
_POSTING_LABEL_RE = re.compile(
    r"포스팅\s*가이드|리뷰\s*작성\s*가이드|작성\s*가이드|블로그\s*가이드|"
    r"포스팅\s*안내|리뷰\s*미션|포스팅\s*미션|리뷰\s*가이드")
_SECTION_BREAK_RE = re.compile(
    r"체험\s*가이드|방문\s*가이드|키워드|리뷰\s*마감|신청\s*마감|"
    r"체험\s*시간|제공\s*내역|연락처|주소|위치|신청\s*기간|리뷰\s*기간|"
    r"체험\s*기간|예약\s*조건|가까운\s*역")
_RESERVATION_RE = re.compile(
    r"예약\s*(?:필수|가능|불가|후\s*방문|전|문의|전화|안내|조건)|"
    r"당일\s*예약|네이버\s*예약|전화\s*예약|방문\s*전\s*예약|"
    r"\d+\s*일\s*전\s*(?:까지\s*)?예약|하루\s*전\s*예약|예약\s*없이")
_STATION_RE = re.compile(r"([가-힣A-Za-z0-9]+역)([^\n]{0,30})")


def _detail_lines(text):
    return [l.strip() for l in (text or "").splitlines() if l.strip()]


def extract_address_detail(text):
    """라벨 줄·도로명/지번 패턴 줄에서 전체 주소만 채택한다."""
    lines = _detail_lines(text)
    cands = []
    for i, line in enumerate(lines):
        if _ADDR_LABEL_RE.match(line):
            rest = _ADDR_LABEL_RE.sub("", line).strip()
            cands.append(rest)
            cands.extend(lines[i + 1:i + 3])
        elif _ADDR_ROAD_RE.search(line) or _ADDR_DONG_RE.search(line):
            cands.append(line)
    for cand in cands:
        cand = _ADDR_LABEL_RE.sub("", cand or "").strip(" :-·")
        cand = re.sub(r"\s*(?:지도\s*보기|길찾기|네이버\s*지도|카카오\s*지도).*$",
                      "", cand).strip()
        if not (8 <= len(cand) <= 120):
            continue
        if re.search(r"신청|마감|리뷰|체험\s*시간|제공|키워드|가이드", cand):
            continue
        if (_ADDR_ROAD_RE.search(cand) or _ADDR_DONG_RE.search(cand)) \
                and _ADDR_REGION_RE.search(cand):
            return cand
    return ""


def extract_posting_guide_detail(text):
    """포스팅/리뷰 작성 가이드 라벨 구간만 뽑는다(체험 가이드와 분리)."""
    lines = _detail_lines(text)
    for i, line in enumerate(lines):
        if not _POSTING_LABEL_RE.search(line):
            continue
        parts = []
        rest = _POSTING_LABEL_RE.sub("", line, count=1).strip(" :：-·")
        if len(rest) >= 5:
            parts.append(rest)
        for nxt in lines[i + 1:i + 7]:
            # 구간 라벨로 시작하는 짧은 줄에서만 끊는다. 가이드 본문에
            # '키워드' 같은 단어가 들어간 내용 줄에서 끊지 않는다.
            if len(nxt) <= 30 and re.match(
                    r"^[\[\(【]?\s*(?:" + _SECTION_BREAK_RE.pattern + r")",
                    nxt) and not re.match(r"키워드\s*\d", nxt):
                break
            parts.append(nxt)
            if sum(len(p) for p in parts) > 400:
                break
        val = " ".join(parts).strip()
        if len(val) >= 5:
            return val[:500]
    return ""


def extract_reservation_condition_detail(text):
    """예약 필수/당일예약/네이버 예약 등 예약 조건 문장만 모은다."""
    found = []
    for line in _detail_lines(text):
        for sent in re.split(r"(?<=[.!])\s+", line):
            s = sent.strip(" :-·")
            if not (5 <= len(s) <= 120) or not _RESERVATION_RE.search(s):
                continue
            if re.search(r"예약\s*조건\s*$", s):
                continue
            if s not in found:
                found.append(s)
            if len(found) >= 2:
                return " / ".join(found)[:200]
    return " / ".join(found)[:200]


def extract_nearest_station_detail(text):
    """본문에 명시된 가까운 역(출구·도보 표기 포함)만 채택한다."""
    for line in _detail_lines(text):
        if not re.search(r"가까운\s*역|지하철|오시는\s*길|역에서|역\s*도보|"
                         r"\d+\s*번\s*출구", line):
            continue
        m = _STATION_RE.search(line)
        if not m:
            continue
        tail = m.group(2).strip(" :-·,")
        tail = re.split(r"[.!]|\s{2,}", tail)[0].strip()
        if tail and not re.search(r"출구|도보|분|미터|m\b", tail):
            tail = ""
        return (m.group(1) + (" " + tail if tail else ""))[:60]
    return ""


def extract_tmap_url_detail(text, store_name=""):
    """본문의 티맵 링크, 또는 명시 좌표(위도/경도)로만 만든다.

    주소만 넣은 링크는 도착지가 빈칸으로 뜨므로 만들지 않는다.
    """
    t = text or ""
    m = re.search(r"tmap://[^\s\"'<>]+|https://tmap\.life/[^\s\"'<>]+", t)
    if m:
        return m.group(0).rstrip(").,")
    lat = re.search(r"(?:위도|latitude|lat|goaly)\D{0,4}(3[3-9]\.\d+)", t, re.I)
    lng = re.search(r"(?:경도|longitude|lng|lon|goalx)\D{0,4}(12[4-9]\.\d+|13[0-2]\.\d+)",
                    t, re.I)
    if lat and lng:
        from urllib.parse import quote as _q
        return ("tmap://route?referrer=com.skt.Tmap"
                f"&goalx={lng.group(1)}&goaly={lat.group(1)}"
                f"&goalname={_q(str(store_name or ''))}")
    return ""


def sheet_fill_fields(text, store_name=""):
    return {
        "address": extract_address_detail(text),
        "postingGuide": extract_posting_guide_detail(text),
        "reservationCondition": extract_reservation_condition_detail(text),
        "nearestStation": extract_nearest_station_detail(text),
        "tmapUrl": extract_tmap_url_detail(text, store_name),
    }


def _walk_str_values(obj, key_hint=""):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from _walk_str_values(v, str(k))
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk_str_values(v, key_hint)
    elif isinstance(obj, (str, int, float)):
        yield key_hint, str(obj)


def sheet_fill_fields_from_obj(obj, store_name=""):
    """상세 JSON 키 힌트 + 전체 문자열 텍스트에서 N~U 필드를 뽑는다."""
    pairs = list(_walk_str_values(obj)) if obj else []
    by_key = {}
    for key, val in pairs:
        lk = re.sub(r"[^a-z]", "", key.lower())
        if val.strip() and lk not in by_key:
            by_key[lk] = val.strip()
    joined = "\n".join(v for _, v in pairs if v.strip())

    def pick(*keys):
        for k in keys:
            if by_key.get(k):
                return by_key[k]
        return ""

    address = pick("address", "storeaddress", "roadaddress", "fulladdress",
                   "locationaddress", "addr")
    if address and not (_ADDR_ROAD_RE.search(address)
                        or _ADDR_DONG_RE.search(address)):
        address = ""
    posting = pick("postingguide", "reviewguide", "blogguide", "postguide",
                   "postingmission", "reviewmission", "writingguide")
    station = pick("neareststation", "station", "subway", "subwaystation")
    if station and "역" not in station:
        station = ""
    lat = pick("latitude", "lat", "goaly", "y")
    lng = pick("longitude", "lng", "lon", "goalx", "x")
    coord_text = f"위도 {lat} 경도 {lng}" if lat and lng else ""
    fields = sheet_fill_fields(joined, store_name)
    return {
        "address": (address or fields["address"])[:120],
        "postingGuide": (posting or fields["postingGuide"])[:500],
        "reservationCondition": (
            extract_reservation_condition_detail(
                pick("reservationcondition", "reservationguide",
                     "reservationinfo", "reservation"))
            or fields["reservationCondition"]),
        "nearestStation": (station or fields["nearestStation"])[:60],
        "tmapUrl": fields["tmapUrl"] or extract_tmap_url_detail(
            coord_text, store_name),
    }


def candidate_item(c, status="후보", possible_time="", apply_end="",
                   review_end="", impossible_days="", applied_checked=True):
    a, r = _to_int(c.get("applicants")), _to_int(c.get("recruit"))
    return {
        "platform": PLATFORM_NAME,
        "status": status,
        "region": c.get("region", ""),
        "storeName": c.get("name") or c.get("storeName", ""),
        "benefit": (globals()["clean_offer_value"](c.get("offer") or c.get("benefit", ""))
                    if "clean_offer_value" in globals()
                    else (c.get("offer") or c.get("benefit", ""))),
        "possibleDays": c.get("possibleDays", ""),
        "possibleTime": possible_time,
        "impossibleDays": impossible_days,
        "applyEndAt": apply_end,
        "reviewEndAt": review_end,
        "benefitMissingReason": _missing_reason(
            c, _benefit_value(c), "_detail_offer_hint"),
        "applyEndMissingReason": _missing_reason(
            c, apply_end, "_detail_apply_hint"),
        "detailChecked": bool(c.get("_detail_checked")),
        "reviewEndMissingReason": _missing_reason(
            c, review_end, "_detail_review_hint"),
        "announceAt": c.get("announce_at") or c.get("announceAt", ""),
        "contact": c.get("contact", ""),
        "link": c.get("link", ""),
        "campaignId": str(c.get("campaignId", "")),
        "businessGuide": c.get("businessGuide", ""),
        "keywords": c.get("keywords", ""),
        "address": c.get("address", ""),
        "postingGuide": c.get("postingGuide", ""),
        "reservationCondition": c.get("reservationCondition", ""),
        "nearestStation": c.get("nearestStation", ""),
        "tmapUrl": c.get("tmapUrl", ""),
        "applicants": a if a is not None else "",
        "recruit": r if r is not None else "",
        "competitionRatio": round(a / r, 1) if a is not None and r else "",
        "timeConfirmed": bool(possible_time) and possible_time != TIME_NOT_SHOWN,
        "appliedChecked": applied_checked,
        "source": "parser",
        "checkedAt": get_kst_now().strftime("%Y-%m-%dT%H:%M:%S+09:00"),
    }


INCLUDE_REGIONS = ["부천", "인천", "강서", "영등포", "김포", "고양"]
EXCLUDE_REGIONS = [
    "종로", "용산", "천호", "광진", "성북", "동작", "서초", "강남구",
    "은평", "연수", "송도", "강화", "미추홀", "남동", "영종",
    "검단", "원미",
]
# 블로그 방문형만 대상. 카드에 이 표시가 있으면 제외한다.
EXCLUDE_TYPES = ["배송형", "재택", "기자단"]
INCLUDE_REGIONS += ["부평", "계양", "청라", "등촌", "가양", "신길",
                    "당산", "송내", "소사", "역곡", "구래", "풍무",
                    "화정", "행신", "삼송", "검암", "석남"]
EXCLUDE_REGIONS += ["주안", "용현", "학익", "구월", "간석", "만수",
                    "동춘", "옥련", "운서", "당하", "논현", "상동",
                    "중동", "춘의", "심곡", "도당", "약대", "강남"]
EXCLUDE_TYPES += ["릴스", "클립", "인스타", "유튜브", "숏폼", "틱톡",
                  "쇼츠", "스레드", "페이스북", "구매평", "페이백"]


def get_kst_now():
    return datetime.now(timezone(timedelta(hours=9)))


def is_schedule_allowed(kst_now):
    if os.environ.get("GANGNAM_FORCE_RUN", "").strip() == "1":
        return True, f"KST {kst_now.strftime('%Y-%m-%d %H:%M')} 사용자 강제 실행"
    weekend = kst_now.weekday() >= 5
    times = SCHEDULE_WEEKEND_KST if weekend else SCHEDULE_WEEKDAY_KST
    label = "주말" if weekend else "평일"
    for hour, minute in times:
        start = hour * 60 + minute
        now_minutes = kst_now.hour * 60 + kst_now.minute
        if start <= now_minutes < start + SCHEDULE_WINDOW_MINUTES:
            return True, (f"KST {kst_now.strftime('%Y-%m-%d %H:%M')} 허용 "
                          f"({label} {hour:02d}:{minute:02d} 실행)")
    allowed = ", ".join(f"{h:02d}:{m:02d}" for h, m in times)
    return False, f"KST {kst_now.strftime('%H:%M')} ({label} 허용: {allowed} 창)"


def clean_text(raw):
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
    txt = re.sub(r"</p>|</div>|</li>|</tr>|</dt>|</dd>|</span>|</a>", "\n", txt, flags=re.I)
    txt = re.sub(r"<[^>]+>", " ", txt)
    txt = html.unescape(txt).replace("\u00a0", " ").replace(
        "\u3000", " ").replace("\u200b", "").replace("\ufeff", "")
    lines = [re.sub(r"[ \t]+", " ", l).strip() for l in txt.splitlines()]
    return "\n".join(l for l in lines if l).strip()


def fetch_html(session, url, label):
    """실패하면 STOP_REQUESTS를 세우고 빈 문자열 반환. 재시도 없음."""
    global STOP_REQUESTS
    if STOP_REQUESTS:
        print("이전 요청 실패로 이번 회차 강남맛집 요청을 중단합니다.", flush=True)
        return ""
    if not _same_site_url(url):
        print(f"{label} 외부 주소라 접속하지 않습니다(인증 헤더 보호).",
              flush=True)
        return ""
    res = None
    try:
        res = session.get(url, timeout=(15, 90),
                          allow_redirects=False)
    except requests.Timeout as exc:
        mark_stop("timeout", f"{label} 요청 타임아웃 재시도 없이 중단")
        print(f"{label} 요청 타임아웃 재시도 없이 중단 -> 이번 회차 중단", flush=True)
        return ""
    except Exception as exc:
        mark_stop("error", f"{label} 요청 실패({type(exc).__name__})")
        print(f"{label} 요청 실패({type(exc).__name__}) -> 이번 회차 추가 요청 중단", flush=True)
        return ""
    res = _follow_redirects(session, res, url, label)
    if res is None:
        return ""
    _fix_encoding(res)
    if res.status_code != 200:
        mark_stop("restricted" if res.status_code in (403, 429) else "auth_expired" if res.status_code == 401 else "error",
                  f"{label} HTTP {res.status_code} "
                  + (_record_auth_diag if res.status_code == 401
                     else _auth_diag)(res.url or url, res.text, 0,
                                      res.status_code))
        print(f"{label} HTTP {res.status_code} -> 이번 회차 추가 요청 중단", flush=True)
        return ""
    if "captcha" in res.text.lower() and _captcha_is_challenge(res.text):
        mark_stop("restricted", f"{label} 실제 캡차 챌린지 감지")
        print(f"{label} 실제 캡차 챌린지 감지 -> 중단, 재시도 없음", flush=True)
        return ""
    if any(p in res.text for p in ("비정상적인 접근", "자동입력 방지",
                                   "보안문자", "Too Many Requests")):
        mark_stop("restricted", f"{label} 제한 문구 감지")
        print(f"{label} 제한 문구 감지 -> 이번 회차 추가 요청 중단", flush=True)
        return ""
    _fix_encoding(res)
    return res.text


def cookie_header_value(raw):
    """비밀값에서 'Cookie:' 접두사·감싼 따옴표만 벗긴다. 값은 로그에 남기지 않는다."""
    value = (raw or "").strip()
    for prefix in ("cookie:", "Cookie:"):
        if value.startswith(prefix):
            value = value[len(prefix):].strip()
            break
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        value = value[1:-1].strip()
    return value


# --- 고정 인증(리뷰노트 방식) ---
# 비밀값이 Bearer 토큰이면 Authorization으로 쓰고, Cookie 전체를 복사한
# 경우에도 자동로그인/refresh 같은 장기 쿠키가 있으면 만료·교체되는
# 세션 쿠키(PHPSESSID 등)를 빼고 장기 쿠키만으로 새 세션을 발급받는다.
# 정적 Cookie 헤더 대신 쿠키 jar에 심어 응답 Set-Cookie 갱신도 따른다.
# 값은 로그에 남기지 않고 쿠키 이름·인증 방식만 남긴다.
_PERSISTENT_COOKIE_NAMES = {
    "ck_mb_id", "ck_auto", "ck_auto_login",
}
_PERSISTENT_COOKIE_MARKERS = (
    "refresh", "remember", "persistent", "auto_login", "autologin",
    "keep_login", "long_lived", "longlived",
)
_SESSION_COOKIE_NAMES = {
    "phpsessid", "jsessionid", "session", "sessionid", "session_id",
    "connect.sid", "laravel_session", "ci_session", "access_token",
    "accesstoken", "access-token",
}
_NOISE_COOKIE_PREFIXES = (
    "_ga", "_gid", "_gat", "_fbp", "_fbc", "_gcl_", "__utm", "__secure-3p",
    "amp_", "ph_", "_clck", "_clsk", "ttcsid", "_ttp",
)


def _is_persistent_cookie(name):
    low = name.lower()
    return low in _PERSISTENT_COOKIE_NAMES or any(
        marker in low for marker in _PERSISTENT_COOKIE_MARKERS)


def _is_session_cookie(name):
    low = name.lower()
    return low in _SESSION_COOKIE_NAMES or low.endswith("sessid")


def _is_noise_cookie(name):
    return name.lower().startswith(_NOISE_COOKIE_PREFIXES)


def seed_fixed_auth(session, raw, base_url, env_name):
    """비밀값을 고정 토큰/장기 쿠키 우선으로 세션에 심는다.

    반환: (인증 방식, 전체 쿠키 이름, 실제 사용 쿠키 이름).
    장기 쿠키가 없으면 세션 쿠키를 그대로 쓰되 jar에 심어
    회차 안에서 서버가 Set-Cookie로 교체하면 그 값을 따른다.
    """
    value = (raw or "").strip()
    for prefix in ("cookie:", "authorization:"):
        if value.lower().startswith(prefix):
            value = value[len(prefix):].strip()
            break
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        value = value[1:-1].strip()
    if not value:
        return "", [], []
    if value.lower().startswith("bearer "):
        session.headers["Authorization"] = value
        return "bearer", [], []
    pairs = []
    for part in value.split(";"):
        part = part.strip()
        if "=" in part:
            name, val = part.split("=", 1)
            name = name.strip()
            if name:
                pairs.append((name, val.strip()))
    if not pairs:
        # 리뷰노트처럼 '=' 없는 고정 토큰만 넣은 경우
        session.headers["Authorization"] = "Bearer " + value
        return "bearer", [], []
    names = [name for name, _ in pairs]
    persistent = [name for name in names if _is_persistent_cookie(name)]
    if persistent:
        selected = [(n, v) for n, v in pairs
                    if not _is_session_cookie(n) and not _is_noise_cookie(n)]
        mode = "persistent-cookie"
    else:
        selected = [(n, v) for n, v in pairs if not _is_noise_cookie(n)]
        mode = "session-cookie"
    if not selected:
        selected = pairs
        mode = "session-cookie"
    host = urlsplit(base_url).hostname or ""
    for name, val in selected:
        session.cookies.set(name, val, domain=host, path="/")
    used = [name for name, _ in selected]
    dropped = [name for name in names if name not in used]
    print(f"{env_name} 고정 인증 방식={mode}, 쿠키 이름 {len(names)}개: "
          f"{', '.join(names)} / 사용: {', '.join(used)}"
          + (f" / 제외: {', '.join(dropped)}" if dropped else "")
          + (" (장기 쿠키 없음: 세션 만료 시 재복사 필요)"
             if mode == "session-cookie" else ""),
          flush=True)
    return mode, names, used


def is_login_target(url):
    """로그인 페이지나 옛 주소로 이동하는지 판정한다(따라가지 않기 위함).

    'login' 부분 문자열이 든 캠페인 주소(?next=/login 등)를
    로그인으로 오인하지 않게 경로 구간으로 판정한다.
    """
    target = (url or "").lower()
    return OLD_DOMAIN_MARK in target or _is_login_url(url)


def is_login_page(page_html):
    """로그인 폼이 표시되고 나의 캠페인 표시가 없으면 인증 실패로 본다."""
    text = page_html or ""
    has_password = bool(re.search(r'type=["\']password["\']', text, re.I))
    has_applied_mark = any(
        mark in text for mark in ("나의 캠페인", "신청한 캠페인", "선정된 캠페인",
                                  "마이페이지", "로그아웃", "신청내역")
    )
    return has_password and "로그인" in text and not has_applied_mark


# --- 인증 실패 진단 서명 (2026-12-22) ---
# 쿠키 만료(로그인 이동/폼)와 경로·구조 문제(200이나 신청 표식 없음,
# 404)를 parseStatus 사유만으로 구분할 수 있게 최종경로(쿼리 제외)·
# 로그인문구(화이트리스트만, 원문/비밀값 금지)·카드수를 남긴다.
LAST_AUTH_DIAG = ""
AUTH_DIAG_PREFIX = ""  # 인증 방식·사용 쿠키 이름(값 금지)
_LOGIN_DIAG_PHRASES = ("로그인이 필요", "로그인이 필요한", "로그인 후 이용",
                       "로그인 후 확인", "로그인해주세요", "로그인 해주세요",
                       "아이디와 비밀번호", "세션이 만료", "인증이 만료",
                       "다시 로그인")


def _auth_diag(final_url="", page_html="", card_count=0, http_status=None):
    """인증 실패 서명 한 줄. page_html=None이면 본문 미확인(요청 실패)."""
    try:
        path = (urlsplit(final_url or "").path or "/")[:80]
    except Exception:
        path = "미확인"
    old_domain = OLD_DOMAIN_MARK in (final_url or "").lower()
    if page_html is None:
        phrases, judgement = ["미확인"], "판정불가(요청실패)"
    else:
        text = clean_text(page_html or "")
        phrases = [p for p in _LOGIN_DIAG_PHRASES if p in text]
        has_password = bool(re.search(
            r'type=["\']password["\']', page_html or "", re.I))
        if has_password:
            phrases.append("비밀번호입력")
        logged_in_mark = any(m in text for m in
                             ("로그아웃", "마이페이지", "나의 캠페인"))
        # 숨은 로그인 모달(비밀번호칸)만으로 쿠키 만료로 단정하지 않는다.
        login_form = has_password and "로그인" in text and not logged_in_mark
        if _is_login_url(final_url) or old_domain or login_form \
                or any(p != "비밀번호입력" for p in phrases):
            judgement = "쿠키만료추정"
        elif http_status in (404, 410):
            judgement = "경로문제추정"
        elif card_count:
            judgement = "구조문제추정(카드있으나신청표식없음)"
        elif logged_in_mark:
            judgement = "구조문제추정(로그인표식있으나카드없음)"
        else:
            # 로그인 표식도 카드도 없으면 구조 문제로 단정할 근거가
            # 없다. 인증 미인식(비로그인 200)과 구분 불가로 남긴다.
            judgement = "인증·구조구분불가(표식·카드없음)"
    if page_html is None:
        return (f"최종경로={path}{' (옛주소)' if old_domain else ''} "
                f"로그인문구={','.join(phrases) if phrases else '없음'} "
                f"카드={card_count}건 판정={judgement}")
    _text = clean_text(page_html or "")
    _login_link = bool(re.search(
        r'href\s*=\s*[\'"][^\'"]*login', page_html or "", re.I)) or \
        "로그인" in _text.replace("로그아웃", "")
    _ajax_hint = bool(re.search(r"_ajax\.mylist|mylist|my_list",
                                page_html or ""))
    return (f"최종경로={path}{' (옛주소)' if old_domain else ''} "
            f"로그인문구={','.join(phrases) if phrases else '없음'} "
            f"로그아웃={'있음' if '로그아웃' in _text else '없음'} "
            f"마이페이지문구={'있음' if '마이페이지' in _text else '없음'} "
            f"로그인링크={'있음' if _login_link else '없음'} "
            f"ajax힌트={'있음' if _ajax_hint else '없음'} "
            f"html={len(page_html or '')}자 "
            f"카드={card_count}건 판정={judgement}")


def _record_auth_diag(final_url="", page_html="", card_count=0,
                      http_status=None):
    global LAST_AUTH_DIAG
    _new = _auth_diag(final_url, page_html, card_count, http_status)
    # index와 ajax 시도 진단을 모두 남겨 어느 단계에서 막혔는지
    # 조회 기록만으로 구분한다(비밀값 없음).
    if LAST_AUTH_DIAG and _new not in LAST_AUTH_DIAG:
        LAST_AUTH_DIAG = f"{LAST_AUTH_DIAG} | {_new}"[:560]
    else:
        LAST_AUTH_DIAG = _new
    return LAST_AUTH_DIAG


def has_applied_mark(page_html):
    # 신청 목록 근거: 강한 표식만 인정한다. 마이페이지·로그아웃은
    # 내비게이션에도 있어 단독으로는 엉뚱한 200을 대조완료로 오기록할
    # 수 있으므로, 빈 목록 문구와 함께 있을 때만 인정한다.
    page = clean_text(page_html or "")
    if any(mark in page for mark in (
            "나의 캠페인", "신청한 캠페인", "신청캠페인", "선정된 캠페인",
            "진행중인 캠페인", "진행 중인 캠페인", "참여중 캠페인",
            "내 캠페인")):
        return True
    if any(m in page for m in ("신청내역", "신청 내역", "내 신청")) and \
            any(m in page for m in ("마이페이지", "로그아웃", "내 정보")):
        return True
    return (any(m in page for m in ("신청한 캠페인이 없", "신청 내역이 없",
                                    "캠페인이 없", "내역이 없", "아직 신청"))
            and any(m in page for m in ("마이페이지", "로그아웃")))


EXCLUDED_APPLIED_STATUSES = {"미선정", "종료", "리뷰등록완료", "취소", "등록완료"}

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




def applied_has_blanks(items):
    return any(it.get("link") and (
        not it.get("benefit") or not it.get("reviewEndAt")
        or not it.get("announceAt")
        or not it.get("businessGuide") or not it.get("keywords")
        or not it.get("contact") or not it.get("possibleTime")
        or not it.get("address"))
        for it in items)


def enrich_applied_items(session, applied_items, detail_calls, max_calls):
    """상세 상한(5) 안에서 신청내역 빈칸 보완. 선정 우선·날짜 로테이션,
    후보 상세와 같은 간격(DETAIL_REQUEST_DELAY)을 지킨다."""
    import hashlib as _hl
    blanks = [it for it in applied_items if it.get("link") and
              it.get("status") not in ("종료",) and (
        not it.get("benefit") or not it.get("reviewEndAt")
        or not it.get("announceAt")
        or not it.get("businessGuide") or not it.get("keywords")
        or not it.get("contact") or not it.get("possibleTime")
        or not it.get("address")
        or ("선정" in str(it.get("status", "")) and not it.get("postingGuide")))]
    today = get_kst_now().strftime("%Y-%m-%d")
    blanks.sort(key=lambda it: (
        0 if (str(it.get("status", "")) == "신청중"
                  and not it.get("announceAt"))
        else 1 if "선정" in str(it.get("status", "")) else 2,
        -sum(1 for k in ("reviewEndAt", "benefit", "possibleTime", "announceAt")
             if not it.get(k)),
        _hl.md5(f"{it.get('campaignId')}|{today}".encode()).hexdigest()))
    for it in blanks:
        if detail_calls >= max_calls or STOP_REQUESTS:
            break
        detail_calls += 1
        time.sleep(DETAIL_REQUEST_DELAY)
        detail_html = fetch_html(session, it["link"], "신청 상세")
        if STOP_REQUESTS:
            break
        fields = extract_detail_fields(detail_html, {
            "cardTitle": it.get("storeName", ""),
            "cardBenefit": it.get("benefit", "")})
        for key in ("benefit", "possibleDays", "possibleTime",
                    "impossibleDays", "applyEndAt", "reviewEndAt",
                    "announceAt",
                    "contact", "businessGuide", "keywords",
                    "address", "postingGuide",
                    "reservationCondition", "nearestStation",
                    "tmapUrl"):
            if not it.get(key) and fields.get(key):
                it[key] = fields[key]
        _refresh_pending_counts_from_text(
            it, clean_text(detail_html))
        if ("선정" in str(it.get("status", ""))
                and not it.get("postingGuide")):
            it["postingGuide"] = _posting_guide_from_detail(
                clean_text(detail_html))
        print(f"신청 상세 보완 id={it.get('campaignId')} "
              f"{str(it.get('storeName',''))[:30]} "
              f"제공={'있음' if it['benefit'] else '빈칸'} "
              f"리뷰마감={it['reviewEndAt'] or '빈칸'} "
              f"발표={it.get('announceAt') or '빈칸'}", flush=True)
    return detail_calls


def applied_url_from_nav(page_html, page_url):
    """목록 HTML 메뉴 링크에서 신청 목록(나의 캠페인) 경로를 찾는다.

    주소 추측이 아니라 실제 메뉴 href만 쓴다. 로그인·로그아웃 링크는 제외한다.
    """
    anchors = re.findall(
        r'<a\b[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>',
        page_html or "",
        re.I | re.S,
    )
    for href, inner in anchors:
        low = href.lower()
        if any(p in low for p in ("mypage", "my_campaign", "applied",
                                  "campaign_list")) and "login" not in low \
                and "logout" not in low:
            target = urljoin(page_url, html.unescape(href))
            if _same_site_url(target) and not is_login_target(target) \
                    and target.rstrip("/") != BASE_URL:
                return target
    for keyword in ("나의 캠페인", "신청한 캠페인", "신청내역", "신청 내역",
                    "마이페이지", "내 정보", "MY"):
        for href, inner in anchors:
            if keyword not in clean_text(inner):
                continue
            target = urljoin(page_url, html.unescape(href))
            if not _same_site_url(target) or is_login_target(target) \
                    or "logout" in target.lower():
                continue
            if target.rstrip("/") == BASE_URL:
                continue
            return target
    return ""


_DETAIL_LINK_RE = re.compile(
    r'href=["\']([^"\']*?/cp/\?[^"\']*?id=(\d+)[^"\']*)["\']', re.I
)



def _class_texts(page_html, class_name):
    """class가 일치하는 모든 요소의 텍스트 목록.

    중첩 태그(<p class="tit"><span>[부천]</span> 업체명</p>)에서
    첫 닫는 태그에 잘리지 않게 같은 태그 닫힘까지 캡처한다.
    """
    cleaned = re.sub(r"<!--.*?-->", " ", page_html or "", flags=re.S)
    out = []
    for m in re.finditer(
            r"<(\w+)\b[^>]*class=[\"'][^\"']*\b" + re.escape(class_name) +
            r"\b[^\"']*[\"'][^>]*>(.*?)</\1>", cleaned, re.I | re.S):
        txt = clean_text(m.group(2))
        if txt:
            out.append(txt)
    return out


def _class_text(page_html, class_name):
    """class가 일치하는 첫 요소의 텍스트(목록·상세 공통 tit/sub_tit)."""
    texts = _class_texts(page_html, class_name)
    return texts[0] if texts else ""

def store_name_of(title):
    """'[경기 김포] 여울지숲속캠핑장' -> '여울지숲속캠핑장'."""
    name = re.sub(r"^\[[^\]]{1,30}\]\s*", "", (title or "").strip())
    return name.strip()[:80]


def parse_campaign_links(page_html, page_url):
    """상세 링크(/cp/?id=숫자) 기준으로 캠페인 후보 추출.

    우선 li.list_item 블록 단위로 잘라 이웃 카드 텍스트가 섞이지 않게 하고,
    블록 파싱으로 아무것도 못 얻으면 링크 주변 텍스트 방식으로 폴백한다.
    """
    found = {}
    blocks = re.findall(
        r'<li\b[^>]*class=["\'][^"\']*\blist_item\b[^"\']*["\'][^>]*>(.*?)</li>',
        page_html,
        re.I | re.S,
    )
    for block in blocks:
        m = _DETAIL_LINK_RE.search(block)
        if not m:
            continue
        href, cid = m.group(1), m.group(2)
        if cid in found:
            prev = found[cid]
            if not store_name_of(prev.get("cardTitle", "")):
                prev["cardTitle"] = _class_text(block, "tit")
            if not prev.get("cardBenefit"):
                prev["cardBenefit"] = _class_text(block, "sub_tit")
            if len(clean_text(block)) > len(prev.get("cardText", "")):
                prev["cardText"] = clean_text(block)
            continue
        found[cid] = {
            "campaignId": cid,
            "link": urljoin(page_url, html.unescape(href)),
            "cardText": clean_text(block),
            # 목록 카드 제목(dt.tit "[지역] 업체명")·제공(dd.sub_tit)을
            # 카드 단계에서 확보한다. 상세 추출 실패 시에도 업체명·제공이
            # 비지 않게 하는 1차 출처다(2026-12-20).
            "cardTitle": _class_text(block, "tit"),
            "cardBenefit": _class_text(block, "sub_tit"),
        }
    if found:
        return list(found.values())

    for m in _DETAIL_LINK_RE.finditer(page_html):
        href, cid = m.group(1), m.group(2)
        if cid in found:
            continue
        # 링크 주변 텍스트를 카드 내용으로 사용(폴백)
        start = max(0, m.start() - 300)
        end = min(len(page_html), m.end() + 800)
        found[cid] = {
            "campaignId": cid,
            "link": urljoin(page_url, html.unescape(href)),
            "cardText": clean_text(page_html[start:end]),
        }
    return list(found.values())


def extract_counts(text):
    applicants = recruit = None
    text = text or ""
    m = (re.search(r"신청\s*[:：]?\s*([\d,]+)\s*명?\s*[/·]\s*모집\s*[:：]?\s*([\d,]+)", text)
         or re.search(r"([\d,]+)\s*명\s*신청중\s*/\s*([\d,]+)\s*명\s*모집", text)
         or re.search(r"신청자\s*([\d,]+)\s*명[^\n]{0,20}?모집\s*([\d,]+)\s*명", text)
         or re.search(r"([\d,]+)\s*/\s*([\d,]+)\s*명", text))
    if m:
        applicants = int(m.group(1).replace(",", ""))
        recruit = int(m.group(2).replace(",", ""))
        return applicants, recruit
    rev = re.search(r"모집\s*([\d,]+)\s*명?\s*[/·,]\s*신청\s*([\d,]+)", text)
    if rev:
        return (int(rev.group(2).replace(",", "")),
                int(rev.group(1).replace(",", "")))
    return applicants, recruit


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



# 카드 폴백 확장(2026-12-24): D-day 신청마감·상대표기 리뷰마감을
# 카드/상세 텍스트에서 보완한다(추가 요청 없음, 상한 불변).
def extract_dday_deadline(text):
    """상대 마감 표기를 ISO 날짜로. 리뷰 마감 D-day는 신청 마감으로 안 본다."""
    text = text or ""
    today = get_kst_now().date()
    if re.search(r"오늘\s*마감|D\s*-\s*day\b", text, re.I):
        return today.isoformat()
    # 강남맛집 카드 표기 "마감임박(하루전)"은 내일 마감이다.
    if re.search(r"내일\s*마감|마감\s*임박\s*\(?\s*하루\s*전", text):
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
            # 발표일은 단일 날짜다. 뒤 체험/리뷰 기간의 마지막 날짜를
            # 발표일로 오인하지 않게 그 구간 앞에서 끊는다
            # (예: '발표 12.23 체험 12.24~01.05' -> 12/23).
            cut_re = (r"체험\s*(기간|가능)|방문\s*(기간|가능)|"
                      r"리뷰\s*(마감|등록|기간)|후기\s*마감|"
                      r"신청\s*(마감|기간)|모집\s*(마감|기간)")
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
            if "발표" not in kw and len(dates) >= 2 and re.search(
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

def region_of(text):
    for region in INCLUDE_REGIONS:
        if region in text:
            return region
    return ""


def is_excluded(text):
    return any(region in text for region in EXCLUDE_REGIONS)


def is_excluded_type(card_text):
    head = (card_text or "")[:600]
    return _type_excluded_text(head, EXCLUDE_TYPES) or _is_closed_text(head)


def address_region_detail(detail_text):
    """(지역, 사유) 반환. 사유: 확인/제외지역/주소줄없음/지역토큰없음."""
    lines = (detail_text or "").splitlines()
    address_lines = []
    for i, line in enumerate(lines):
        if "주소" in line:
            address_lines.append(line)
            # '주소' 라벨과 값이 다른 줄로 갈린 표 구조 대응: 다음 2줄 포함
            address_lines.extend(lines[i + 1:i + 3])
        elif re.search(r"(서울|경기|인천|부천|김포|고양).{0,20}(시|구|동|읍|면|로|길)", line) \
                or re.search(r"\S+(시|구)\s+\S+(동|읍|면|로|길)", line) \
                or re.search(r"\S+(로|길)\s*\d+(-\d+)?(\s|$)", line):
            address_lines.append(line)
    if not address_lines:
        return "", "주소줄없음"
    joined = "\n".join(address_lines)
    if is_excluded(joined):
        return "", "제외지역"
    region = region_of(joined)
    if region:
        return region, "확인"
    return "", "지역토큰없음:" + " / ".join(
        l.strip()[:40] for l in address_lines[:2])


def address_region(detail_text):
    """상세 텍스트의 주소로 보이는 줄에서만 지역을 판정한다.

    상세 페이지 전체(관련 캠페인·약관 등)에 지역명이 섞여 있을 수 있어,
    '주소'가 있거나 시/구/동/로 단서가 있는 줄만 본다.
    제외 지역이 주소 줄에 있으면 포함 지역이 함께 있어도 제외한다
    (예: 인천 연수구, 부천 원미구). 확인이 안 되면 빈 문자열.
    """
    address_lines = []
    for line in (detail_text or "").splitlines():
        if "주소" in line or re.search(
            r"(서울|경기|인천|부천|김포).{0,20}(시|구|동|읍|면|로|길)", line
        ) or re.search(r"\S+(시|구)\s+\S+(동|읍|면|로|길)", line):
            address_lines.append(line)
    if not address_lines:
        return ""
    joined = "\n".join(address_lines)
    if is_excluded(joined):
        return ""
    return region_of(joined)


def title_of(card_text):
    lines = [line.strip() for line in (card_text or "").splitlines()
             if len(line.strip()) >= 2]
    # 카드 제목은 보통 "[지역] 업체명" 한 줄이다. 라벨 줄(Blog·방문형·
    # 마감임박 등)이 먼저 와도 제목 줄을 우선한다.
    for line in lines:
        if re.match(r"^\[[^\]]{1,30}\]\s*\S", line):
            name = store_name_of(line)
            if name:
                return name
    for line in lines:
        if line in ("방문형", "배송형", "Blog", "blog") or \
                re.fullmatch(r"D[-+]\d+", line) or \
                re.fullmatch(r"\d+일 남음|오늘마감|마감임박.*", line):
            continue
        if "신청" in line and "모집" in line:
            continue
        name = store_name_of(line)
        if name:
            return name
    return ""


def status_of_applied(card_text):
    """명시 상태 표식만 인정한다. 없으면 신청중으로 단정하지 않는다."""
    text = card_text or ""
    if "미선정" in text or "미당첨" in text or \
            re.search(r"(?:선정|당첨)되지\s*(?:않|못)", text):
        return "미선정"
    if "신청취소" in text or "취소완료" in text:
        return "취소"
    # 이미지/사진 등록완료는 리뷰 등록완료가 아니다(2026-12-24 공통 점검).
    done_text = re.sub(r"(이미지|사진|썸네일)\s*등록\s*완료", " ", text)
    if "등록완료" in done_text or "리뷰등록완료" in done_text \
            or "등록 완료" in done_text:
        return "등록완료"
    # 선정 발표/대기/예정은 선정이 아니고, 선정대기는 신청중이다.
    sel_text = re.sub(r"선정\s*(발표|대기|예정|후보|시|후|자)", " ", text)
    if "선정완료" in text or re.search(r"체험중(?!지)", text) or \
            "선정" in sel_text:
        return "선정(체험중)"
    # 신청자수 표기('30명 신청중')는 내 상태가 아니다(2026-12-24 공통 점검).
    pending_text = re.sub(r"[\d,]+\s*명\s*신청중|신청중\s*[\d,]+\s*명",
                          " ", text)
    if "신청완료" in text or "신청중" in pending_text \
            or "선정대기" in text or "선정 대기" in text \
            or "발표대기" in text or "접수완료" in text:
        return "신청중"
    if "종료" in text:
        return "종료"
    return "상태 확인불가"


def parse_applied_items(page_html, page_url):
    """신청 목록 페이지에서 캠페인 카드들을 신청내역 항목으로 바꾼다."""
    items = []
    for card in parse_campaign_links(page_html, page_url):
        text = card["cardText"]
        applicants, recruit = extract_counts(text)
        region = "" if is_excluded(text) else region_of(text)
        _status = status_of_applied(text)
        items.append({
            "platform": "강남맛집",
            "status": _status,
            **({"_unknownTokens":
                _unknown_status_tokens(text)}
               if _status == APPLIED_STATUS_UNKNOWN
               else {}),
            "region": region,
            "storeName": store_name_of(card.get("cardTitle", "")) or title_of(text),
            "benefit": card.get("cardBenefit", ""),
            "possibleDays": "",
            "possibleTime": "",
            "impossibleDays": "",
            "applyEndAt": extract_deadline(text, ["신청 마감", "모집 마감", "마감"]),
            "reviewEndAt": extract_deadline(text, ["리뷰 마감", "후기 마감"]),
            "announceAt": extract_deadline(
                text, ["리뷰어 발표", "선정자 발표", "선정 발표", "결과 발표", "발표일", "발표"]),
            "contact": "",
            "link": card["link"],
            "campaignId": card["campaignId"],
            "businessGuide": "",
            "keywords": "",
            "address": sheet_fill_fields(text, title_of(text))["address"],
            "postingGuide": sheet_fill_fields(text, title_of(text))["postingGuide"],
            "reservationCondition": sheet_fill_fields(text, title_of(text))["reservationCondition"],
            "nearestStation": sheet_fill_fields(text, title_of(text))["nearestStation"],
            "tmapUrl": sheet_fill_fields(text, title_of(text))["tmapUrl"],
            "applicants": applicants,
            "recruit": recruit,
            "competitionRatio": (
                round(applicants / recruit, 1) if applicants is not None and recruit else ""
            ),
        })
    return items


def _section_text(detail_html, label):
    """상세 <dt>라벨</dt><dd>값</dd> 구조에서 라벨의 dd 텍스트를 가져온다.

    확인된 라벨(2026-12-20 상세 3건): 키워드, 가이드라인, 방문 및 예약,
    캠페인 신청기간, 리뷰어 발표, 리뷰 등록기간, 캠페인 결과발표.
    제공내역 dt/dd는 HTML 주석 안에 있어 clean_text로는 사라지므로
    원본 HTML에서 그대로 찾는다(주석 제거를 하지 않는다).
    """
    m = re.search(
        r"<dt[^>]*>\s*" + re.escape(label) + r"\s*</dt>\s*<dd[^>]*>(.*?)</dd>",
        detail_html or "", re.I | re.S)
    return clean_text(m.group(1)) if m else ""


def _period_end(period_text):
    """기간 표기의 끝 날짜. 연도가 있으면 ISO로 보존하고,
    끝 날짜에만 연도가 없으면 시작 연도(12월->1월이면 +1년)를 쓴다."""
    dates = [(y, int(m), int(d)) for y, m, d in re.findall(
        r"(?:(\d{2,4})[-./년]\s*)?(\d{1,2})[-./월]\s*(\d{1,2})일?",
        period_text or "")
        if 1 <= int(m) <= 12 and 1 <= int(d) <= 31]
    if not dates:
        return ""
    y2, m2, d2 = dates[-1]
    y = y2 or (dates[0][0] if len(dates) >= 2 else "")
    if y:
        y = int(y) + (2000 if int(y) < 100 else 0)
        if not y2 and len(dates) >= 2 and m2 < dates[0][1]:
            y += 1
    return _fmt_deadline_date(y, m2, d2)

TIME_NOT_SHOWN = "체험시간 미표시(상세에 없음)"
# 플랫폼 고객센터 안내 줄. 매장 시간으로 읽지 않는다.
_PLATFORM_TIME_RE = re.compile(
    r"고객\s*센터|점심\s*시간|1\s*:\s*1\s*문의|\b[ap]m\s*\d", re.I)
_LINE_BULLET_RE = re.compile(
    r"^(?:\d{1,2}\s*[.)]\s+|[★☆※*•·▶■\-]+\s*)+")
_DETAIL_FOOTER_RE = re.compile(
    r"^\s*(?:NOTICE|연관\s*리뷰|리뷰\s*시\s*주의\s*사항)\b", re.M)


def detail_main_text(detail_text):
    """상세 본문만 남긴다(연관 리뷰·NOTICE·고객센터 안내 앞까지)."""
    text = detail_text or ""
    m = _DETAIL_FOOTER_RE.search(text)
    return text[:m.start()] if m else text


def extract_possible_time(detail_text):
    """가이드라인·방문 및 예약 텍스트에서 체험 가능 요일/시간을 뽑는다.

    호출부는 이 두 섹션만 넘긴다(2026-12-28: 페이지 전체를 넘겨
    고객센터 운영시간을 매장 시간으로 적던 문제). 브레이크타임·
    라스트오더 줄과 '최대 2시간' 같은 이용 길이는 시간으로 보지 않는다.
    """
    _clock = (r"(?:오전|오후|낮|저녁|밤)?\s*\d{1,2}"
              r"(?::\d{2}|시(?!간)(?:\s*\d{1,2}분|\s*반)?)")
    _range = _clock + r"\s*(?:[~\-–—]|부터)\s*" + _clock
    found = []
    for raw_line in (detail_text or "").splitlines():
        line = _LINE_BULLET_RE.sub("", raw_line.strip()).strip()
        if not line or _PLATFORM_TIME_RE.search(line):
            continue
        if re.search(r"브레이크|라스트\s*오더", line) \
                and not re.search(r"체험|방문|예약|영업|운영", line):
            continue
        # 휴무만 적힌 줄, '주말예약은 어려울 수 있음', '운영시간이 변동될
        # 수 있음'은 가능 시간이 아니다.
        if re.search(r"휴무|어려|변동", line) and not re.search(_range, line):
            continue
        labeled = re.search(
            r"(?:체험|방문|예약|이용)\s*(?:은|는|이)?\s*(?:가능|불가)"
            r"|(?:체험|방문|이용|예약|영업|운영)\s*시간", line)
        when = re.search(_clock + r"|평일|주말|매일|점심|런치|저녁|디너", line)
        after = re.search(
            _clock + r"\s*(?:이후|이전|부터|까지)", line) and re.search(
            r"체험|방문|예약|가능|불가", line)
        if (labeled and when) or after or re.search(
                r"(?:월|화|수|목|금|토|일|매일|평일|주말)[^\n]{0,30}?" + _range,
                line) or re.search(
                _range + r"[^\n]{0,20}?(?:체험|방문|이용|예약)", line):
            if line[:80] not in found:
                found.append(line[:80])
        if len(found) >= 2:
            break
    return ", ".join(found)


# 가이드라인에서 체험 가능 요일만 적힌 경우(예: "★ 월 - 목 체험 가능합니다",
# "평일 체험가능하신분들만")를 요일 정보로 뽑는다. 시계 시간이 없어도
# 사용자가 판단할 수 있게 possibleTime에 그대로 실어 보낸다.
_DAY_RANGE_RE = re.compile(
    r"([월화수목금토일])\s*[-~]\s*([월화수목금토일])\s*(?:요일)?\s*"
    r"(?:체험|방문|이용)")
_DAY_LIST_RE = re.compile(
    r"((?:[월화수목금토일](?:요일)?[·,/ ]*){2,7}?)\s*(?:체험|방문|이용)\s*가능")
_PHONE_RE = re.compile(r"\b(0\d{1,2})[- ](\d{3,4})[- ](\d{4})\b")


def extract_detail_fields(detail_html, card=None):
    """상세 페이지에서 업체명·제공·체험 요일/시간·마감·연락처 등 추출.

    구조(2026-12-20 상세 id 2389207·2390281·2388944 확인):
    p.tit "[지역] 업체명", p.sub_tit 제공 내역, dt/dd 섹션
    (키워드·가이드라인·방문 및 예약·캠페인 신청기간·리뷰 등록기간).
    목록 카드 제목·제공(cardTitle/cardBenefit)이 있으면 폴백으로 쓴다.
    연락처는 가이드라인·방문 및 예약 섹션 안의 전화번호만 인정한다
    (페이지 하단 플랫폼 대표번호를 업체 연락처로 오인하지 않기 위해).
    값이 페이지에 없으면 빈 문자열로 두고 지어내지 않는다.
    """
    card = card or {}
    detail_text = detail_main_text(clean_text(detail_html))
    title = ""
    for cand in (_class_texts(detail_html, "tit")
                 + [card.get("cardTitle", "")]):
        if store_name_of(cand):
            title = cand
            break
    if not title:
        og = re.search(r'property=["\']og:title["\'][^>]*content=["\']([^"\']+)',
                       detail_html or "", re.I)
        title = html.unescape(og.group(1)) if og else ""
    benefit = _class_text(detail_html, "sub_tit") or card.get("cardBenefit", "")
    if not benefit:
        benefit = _offer_from_text(detail_text)
    if not benefit:
        benefit = _section_text(detail_html, "제공내역").splitlines()[0] \
            if _section_text(detail_html, "제공내역") else ""
    guide = _section_text(detail_html, "가이드라인")
    visit = _section_text(detail_html, "방문 및 예약")
    keywords = _section_text(detail_html, "키워드").splitlines()
    keywords = keywords[0] if keywords else ""

    # 페이지 전체에서는 찾지 않는다(하단 고객센터 운영시간 오인 방지).
    possible_time = (extract_possible_time(visit)
                     or extract_possible_time(guide))
    possible_days = ""
    impossible_days = ""
    m = _DAY_RANGE_RE.search(guide)
    if m:
        possible_days = f"{m.group(1)}~{m.group(2)}"
    else:
        m = _DAY_LIST_RE.search(guide)
        if m:
            possible_days = re.sub(r"\s+", "", m.group(1)).strip("·,/")
    if not possible_days and re.search(r"평일\s*(?:만\s*)?(?:체험|방문)", guide):
        possible_days = "평일"
    if not possible_days and re.search(r"주말\s*(?:만\s*)?(?:체험|방문)", guide):
        possible_days = "주말"
    m = re.search(r"(?<![당평휴매])([월화수목금토일](?:요일)?(?:[·,/ ]*[월화수목금토일](?:요일)?)*)"
                  r"\s*(?:은|는)?\s*(?:체험|방문)?\s*불가", guide)
    if m:
        impossible_days = re.sub(r"\s+", "", m.group(1)).strip("·,/")
    if not possible_time and possible_days:
        possible_time = f"{possible_days} 체험 가능"
    if not possible_time and (guide or visit):
        possible_time = TIME_NOT_SHOWN

    contact = ""
    m = _PHONE_RE.search(guide + "\n" + visit)
    if m:
        contact = "-".join(m.groups())

    return {
        "storeName": store_name_of(title) or title_of(card.get("cardText", "")),
        "benefit": benefit.strip()[:200],
        "possibleDays": possible_days,
        "possibleTime": possible_time,
        "impossibleDays": impossible_days,
        "applyEndAt": _period_end(_section_text(detail_html, "캠페인 신청기간")),
        "reviewEndAt": _period_end(_section_text(detail_html, "리뷰 등록기간")),
        "announceAt": (_period_end(_section_text(detail_html, "리뷰어 발표"))
                       or _period_end(_section_text(
                           detail_html, "캠페인 결과발표"))
                       or extract_deadline(detail_text, ["리뷰어 발표", "선정자 발표", "선정 발표", "결과 발표", "발표일", "발표"])),
        "contact": contact,
        "keywords": keywords[:200],
        "businessGuide": guide[:1000],
        "visitInfo": visit[:300],
        "address": extract_address_detail(detail_text),
        "postingGuide": (
            _section_text(detail_html, "포스팅 가이드")
            or _section_text(detail_html, "리뷰 가이드")
            or _section_text(detail_html, "작성 가이드")
            or extract_posting_guide_detail(detail_text))[:500],
        "reservationCondition": (
            extract_reservation_condition_detail(visit)
            or extract_reservation_condition_detail(guide)
            or extract_reservation_condition_detail(detail_text)),
        "nearestStation": extract_nearest_station_detail(detail_text),
        "tmapUrl": extract_tmap_url_detail(
            detail_html, store_name_of(title)),
    }


_OTHER_AREA_RE = re.compile(
    r"부산|대구|광주광역|대전|울산|세종|제주|강원|충북|충남|충청|전북|전남|"
    r"전라|경북|경남|경상")
MIN_RATIO = 3.0
MIN_APPLICANTS = 300
MIN_VALUE = 50000
MAX_CANDIDATES = 30


def offer_amount(text):
    """제공 문구의 가장 큰 금액(원). 없으면 0.

    '7만6천원', '16만 8천원', '5만 원', '18.5만 원', '4만 5000원',
    '35,000원'을 읽는다.
    """
    text = text or ""
    amounts = [0]
    for m in re.finditer(
            r"(\d+(?:\.\d+)?)\s*만(?:\s*(\d)\s*천|\s*(\d,?\d{3})(?=\s*원))?",
            text):
        amounts.append(int(round(float(m.group(1)) * 10000))
                       + int(m.group(2) or 0) * 1000
                       + int((m.group(3) or "0").replace(",", "")))
    for m in re.finditer(r"(?<![\d,.])(\d{1,3}(?:,\d{3})+|\d{4,7})\s*원", text):
        amounts.append(int(m.group(1).replace(",", "")))
    return max(amounts)


def card_region(item):
    """카드 제목 [시도 구]로 (지역, 상태)를 정한다.

    상태: ok / verify(상세 주소로 확인돼야 전송) / skip(대상 아님).
    """
    title = item.get("cardTitle") or item.get("cardText") or ""
    m = re.search(r"\[([^\]]{1,30})\]", title)
    if not m:
        return "", "verify"
    region = re.sub(r"\s+", " ", m.group(1)).strip()
    if _OTHER_AREA_RE.search(region) or is_excluded(region) \
            or not region_of(region):
        return region, "skip"
    # 구 표기가 넓을 때 업체명 지점으로 제외 지역을 거른다.
    if "인천" in region and re.search(r"검단|영종|송도", title):
        return region, "skip"
    if "부천" in region or re.search(r"인천\s*중구", region) \
            or region == "인천":
        return region, "verify"
    return region, "ok"


def _gem_need(region):
    """지역별 알짜 최소 제공 금액(원)."""
    if re.search(r"고양|김포|일산", region):
        return 70000
    if re.search(r"부평|청라|서해|서구|계양|부천|강서", region):
        return 40000
    return 50000


def _rotate_daily(entries):
    """상세 상한보다 많으면 날짜로 시작 위치를 돌려 매일 다른 곳을 연다."""
    size = max(MAX_DETAIL_CALLS, 1)
    if len(entries) <= size:
        return entries
    pages = -(-len(entries) // size)
    start = (get_kst_now().date().toordinal() % pages) * size
    return entries[start:] + entries[:start]


def build_shortlist(candidates, applied_ids):
    """3대1 이상·신청 300명 이상·제공 5만원 이상 중 하나면 후보로 둔다.

    제외 지역·비수도권·음식점이 아닌 곳·배송형·재택·기자단·이미 신청한
    캠페인은 상세를 열기 전에 뺀다. (shortlist, 신청해서 제외한 건수) 반환.
    shortlist는 상세를 열 순서로 정렬돼 있다.
    """
    shortlist = []
    excluded_applied = 0
    skipped = {"지역": 0, "비음식": 0, "유형": 0, "마감": 0, "기준미달": 0}
    for item in candidates.values():
        if item["campaignId"] in applied_ids:
            excluded_applied += 1
            continue
        text = item["cardText"]
        if is_excluded_type(text):
            skipped["유형"] += 1
            continue
        if _candidate_deadline_passed(item):
            skipped["마감"] += 1
            continue  # 신청 마감 경과(날짜/D+ 기준)
        region, state = card_region(item)
        if state == "skip":
            skipped["지역"] += 1
            continue
        offer = item.get("cardBenefit") or ""
        if is_non_food(item.get("cardTitle") or "", offer) \
                or re.search(r"배송|포장\s*(?:만|전용)", offer):
            skipped["비음식"] += 1
            continue
        applicants, recruit = extract_counts(text)
        if applicants is None or not recruit:
            skipped["기준미달"] += 1
            continue
        value = offer_amount(offer)
        if applicants / recruit < MIN_RATIO and applicants < MIN_APPLICANTS \
                and value < min(MIN_VALUE, _gem_need(region)):
            skipped["기준미달"] += 1
            continue
        item["_region"], item["_regionState"] = region, state
        item["_value"] = value
        item["_gem"] = (value >= _gem_need(region)
                        and applicants / recruit <= 20)
        shortlist.append((round(applicants / recruit, 1), applicants,
                          recruit, item))
    print("상세 전 제외: " + ", ".join(
        f"{k} {v}건" for k, v in skipped.items()), flush=True)

    def _order(entry):
        item = entry[3]
        m = re.search(r"(\d{1,3})\s*일\s*남", item.get("cardText") or "")
        days = int(m.group(1)) if m else 0
        return (days > 1, item["_regionState"] != "verify",
                -item["_value"], -entry[0])

    gems = sorted((e for e in shortlist if e[3]["_gem"]), key=_order)
    rest = sorted((e for e in shortlist if not e[3]["_gem"]), key=_order)
    return _rotate_daily(gems) + _rotate_daily(rest), excluded_applied


# 신청 목록 탭: 기본 탭(신청중)만 보면 선정 건(예: 바다애참치)이 빠진다.
# 페이지 안 실제 탭 링크(선정/체험중/진행중 우선)만 같은 요청 상한
# (MAX_APPLIED_CALLS) 안에서 추가로 확인한다. 주소 추측은 하지 않는다.
APPLIED_TAB_KEYWORDS = [
    ("선정된", "선정(체험중)"),
    ("선정", "선정(체험중)"),
    ("체험중", "선정(체험중)"),
    ("체험 중", "선정(체험중)"),
    ("진행중", "선정(체험중)"),
    ("진행 중", "선정(체험중)"),
    ("리뷰등록", "선정(체험중)"),
    ("리뷰 등록", "선정(체험중)"),
    ("신청중", "신청중"),
    ("신청 중", "신청중"),
    ("신청한 캠페인", "신청중"),
    ("신청내역", "신청중"),
    ("나의 캠페인", ""),
]


def applied_tab_links(page_html, page_url, seen_urls):
    """신청 목록 페이지의 탭 링크를 (우선순위, 상태라벨, URL)로 반환."""
    anchors = re.findall(
        r'<a\b[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>',
        page_html or "", re.I | re.S)
    # href가 javascript:이고 onclick에 주소가 있는 탭도 잡는다.
    for onclick, inner in re.findall(
            r'<a\b[^>]*onclick=["\'][^"\']*?'
            r'(?:location\.href|location)\s*=\s*["\']([^"\']+)["\']'
            r'[^"\']*["\'][^>]*>(.*?)</a>',
            page_html or "", re.I | re.S):
        anchors.append((onclick, inner))
    found = []
    for href, inner in anchors:
        label = clean_text(inner)
        if not label or len(label) > 30:
            continue
        for prio, (keyword, status) in enumerate(APPLIED_TAB_KEYWORDS):
            if keyword not in label:
                continue
            target = urljoin(page_url, html.unescape(href))
            if is_login_target(target) or "logout" in target.lower():
                break
            if not target.startswith(BASE_URL):
                break
            if target.rstrip("/") == page_url.rstrip("/"):
                break
            if target in seen_urls:
                break
            found.append((prio, status, target, label))
            break
    found.sort(key=lambda x: x[0])
    out, used = [], set()
    for prio, status, target, label in found:
        if target in used:
            continue
        used.add(target)
        out.append((status, target, label))
    return out


def fetch_applied(session, urls):
    """신청 목록 페이지를 최대 MAX_APPLIED_CALLS회까지 시도한다.

    반환: (상태, 항목 목록). 상태는 "ok"(인증 통과) / "auth_failed" /
    "not_found"(경로 후보 전부 404·홈 이동·표식 없는 200) / "error"
    (신청 목록만의 HTTP 오류) / "stopped"(제한 징조로 중단).
    로그인·옛 주소 이동은 따라가지 않는다. 404만 다음 후보로 넘어간다.
    신청 목록만의 실패(auth_failed·not_found·error·401)는 STOP_REQUESTS를
    세우지 않아 후보 수집이 계속되고, 타임아웃·429·403·503·캡차·제한
    문구 같은 플랫폼 제한 신호만 STOP_REQUESTS를 세워 그 회차를 멈춘다.
    인증이 통한 페이지에서는 선정/체험중 탭 링크를 같은 상한 안에서
    추가로 확인해 신청중 탭에 없는 선정 건까지 합친다.
    """
    calls = 0
    queue = [(url, "") for url in urls]  # (URL, 탭 상태 라벨)
    seen_urls = set()
    collected = {}
    auth_ok = False
    while queue and calls < MAX_APPLIED_CALLS:
        url, tab_status = queue.pop(0)
        if not _same_site_url(url):
            print(f"신청 목록 외부 주소라 접속하지 않습니다: {url[:80]}",
                  flush=True)
            continue
        if url in seen_urls:
            continue
        seen_urls.add(url)
        if calls:
            time.sleep(LIST_PAGE_DELAY)
        calls += 1
        res = None
        try:
            res = session.get(url, timeout=(15, 90), allow_redirects=False)
        except requests.Timeout as exc:
            mark_stop("timeout", "신청 목록 요청 타임아웃 재시도 없이 중단 "
                      + _record_auth_diag(url, None, 0))
            print("신청 목록 요청 타임아웃 재시도 없이 중단 -> 이번 회차 중단",
                  flush=True)
            return ("stopped", list(collected.values()))
        except Exception as exc:
            mark_stop("error", f"신청 목록 요청 실패({type(exc).__name__}) "
                      + _record_auth_diag(url, None, 0))
            print(f"신청 목록 요청 실패({type(exc).__name__}) -> 이번 회차 중단",
                  flush=True)
            return ("stopped", list(collected.values()))
        location = res.headers.get("Location", "")
        if res.status_code in (301, 302, 303, 307, 308):
            target = urljoin(url, location) if location else ""
            print(f"신청 목록 시도 {calls}: {url} -> HTTP {res.status_code} "
                  f"이동 대상 경로={target.split('?')[0] or '(없음)'}", flush=True)
            if is_login_target(target):
                diag = _record_auth_diag(target, res.text or "", 0,
                                         res.status_code)
                print("신청 목록이 로그인/옛 주소로 이동 -> 인증 실패로 보고 "
                      f"따라가지 않습니다. {diag} "
                      "GANGNAM_AUTH 갱신이 필요할 수 있습니다.",
                      flush=True)
                return ("auth_failed", list(collected.values())) if not auth_ok \
                    else ("ok", list(collected.values()))
            if target and target != url:
                queue.insert(0, (target, tab_status))
                continue
            if auth_ok:
                continue
            _record_auth_diag(target or url, res.text or "", 0,
                              res.status_code)
            return "not_found", []
        if res.status_code == 404:
            diag = _record_auth_diag(url, res.text or "", 0, 404)
            print(f"신청 목록 시도 {calls}: {url} -> HTTP 404, 다음 후보 확인 "
                  f"({diag})", flush=True)
            continue
        if res.status_code != 200:
            diag = _record_auth_diag(url, res.text or "", 0,
                                     res.status_code)
            if res.status_code in (403, 429, 503):
                # 플랫폼 제한 신호: 후보 수집까지 포함해 그 회차를 멈춘다.
                mark_stop("restricted",
                          f"신청 목록 HTTP {res.status_code} " + diag)
                print(f"신청 목록 시도 {calls}: {url} -> HTTP "
                      f"{res.status_code} 제한 신호 -> 이번 회차 중단, "
                      "재시도 없음", flush=True)
                return "stopped", list(collected.values())
            if res.status_code == 401:
                # 인증만의 실패: 후보 수집은 계속하고 대조만 확인불가.
                print(f"신청 목록 시도 {calls}: {url} -> HTTP 401 인증 실패, "
                      f"후보 수집은 계속 ({diag})", flush=True)
                return ("auth_failed", list(collected.values())) \
                    if not auth_ok else ("ok", list(collected.values()))
            # 그 밖의 HTTP 오류는 신청 목록만의 실패로 분리한다.
            print(f"신청 목록 시도 {calls}: {url} -> HTTP "
                  f"{res.status_code}, 후보 수집은 계속 ({diag})",
                  flush=True)
            return ("error", list(collected.values())) \
                if not auth_ok else ("ok", list(collected.values()))
        _fix_encoding(res)
        page = res.text
        if any(p in page for p in ("비정상적인 접근", "자동입력 방지",
                                   "보안문자", "Too Many Requests")) \
                or ("captcha" in page.lower()
                    and _captcha_is_challenge(page)):
            mark_stop("restricted", "신청 목록 제한 문구/캡차 감지 "
                      + _record_auth_diag(url, page, 0, 200))
            print("신청 목록 제한 문구/캡차 감지 -> 이번 회차 중단, 재시도 없음",
                  flush=True)
            return "stopped", list(collected.values())
        if is_login_page(page):
            diag = _record_auth_diag(
                url, page, len(parse_campaign_links(page, url)), 200)
            print(f"신청 목록 시도 {calls}: {url} -> 로그인 폼 표시, 인증 실패. "
                  f"{diag} GANGNAM_AUTH 갱신이 필요할 수 있습니다.",
                  flush=True)
            return ("auth_failed", list(collected.values())) if not auth_ok \
                else ("ok", list(collected.values()))
        items = parse_applied_items(page, url)
        if items or has_applied_mark(page) or auth_ok:
            auth_ok = True
            for item in items:
                # 선정/체험중 탭에서 온 건은 카드 표기가 약해도 선정으로 본다.
                if tab_status and item["status"] in ("신청중", "진행중"):
                    item["status"] = tab_status
                prev = collected.get(item["campaignId"])
                if prev is None or item["status"] == "선정(체험중)":
                    collected[item["campaignId"]] = item
            print(f"신청 목록 시도 {calls}: {url} -> 인증 통과, "
                  f"이 페이지 캠페인 {len(items)}건, 누적 {len(collected)}건"
                  f"{' (탭: ' + tab_status + ')' if tab_status else ''}",
                  flush=True)
            if not items:
                # 신청 0건인데 선정 건이 있을 수 있어, 탭 구조 진단을 남긴다.
                diag = []
                for href, inner in re.findall(
                        r'<a\b[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>',
                        page, re.I | re.S):
                    label = clean_text(inner)
                    if label and len(label) <= 30 and any(
                            k in label or k in href.lower() for k in
                            ("선정", "신청", "체험", "마이", "진행", "리뷰",
                             "mypage", "my_")):
                        diag.append(f"'{label}'->{href[:80]}")
                print("신청 목록 페이지 탭 후보 링크 진단: "
                      + ("; ".join(diag[:20]) or "없음"), flush=True)
            # 선정/체험중 탭 링크를 상한 안에서 추가로 확인한다.
            for status, target, label in applied_tab_links(page, url, seen_urls):
                if target not in [u for u, _ in queue]:
                    queue.append((target, status))
                    print(f"신청 목록 탭 링크 발견: '{label}' -> {target} "
                          "(상한 안에서 확인)", flush=True)
            continue
        diag = _record_auth_diag(url, page, len(items), 200)
        if urlsplit(url).path == "/mypage/index.php":
            # 마이페이지는 목록을 ajax로 불러오는 구조라 index 본문에
            # 카드가 없을 수 있다. 페이지 스크립트에 실제로 있는
            # mylist/ajax 경로를 상한 안에서 1회만 따라간다.
            _ajax = re.search(
                r"['\"]([^'\"]*(?:_ajax\.mylist|mylist|my_list)"
                r"[^'\"]*)['\"]", page or "")
            # 스크립트에 실제 ajax 경로가 있을 때만 따라간다.
            # 힌트 없이 /mypage/_ajax.mylist.php를 추측해 찌르던
            # 폴백은 매 회차 카드0으로 반복돼 제거했다.
            _target = (urljoin(url, html.unescape(_ajax.group(1)))
                       if _ajax else "")
            if _target and _target not in seen_urls and calls < MAX_APPLIED_CALLS:
                print(f"신청 목록 ajax 경로 발견/폴백: {_target} "
                      "(상한 안에서 1회 확인)", flush=True)
                queue.insert(0, (_target, tab_status))
                continue
            # 전날까지 인증·대조가 확인된 실주소가 표식 없는 200을 주면
            # 세션/구조 문제이지 경로 문제가 아니다. 추측 경로를 더
            # 찌르지 않고 신청 목록 대조만 확인불가로 분리해 후보
            # 수집을 계속한다(2026-12-22 02:01 구조문제추정 사례).
            print(f"신청 목록 시도 {calls}: {url} -> HTTP 200이나 나의 캠페인 "
                  f"표시·캠페인 카드 없음, 알려진 실주소라 추측 경로 탐색을 "
                  f"멈추고 후보 수집은 계속 ({diag})", flush=True)
            break
        print(f"신청 목록 시도 {calls}: {url} -> HTTP 200이나 나의 캠페인 표시·"
              f"캠페인 카드 없음, 다음 후보 확인 ({diag})", flush=True)
    if auth_ok:
        return "ok", list(collected.values())
    return "not_found", list(collected.values())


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


def card_only_item(item, region, applicants, recruit, ratio, status):
    """상세를 못 연 후보. 카드에 있는 값만 싣고 나머지는 비워 둔다."""
    text = item.get("cardText") or ""
    return {
        "_detail_checked": False,
        "_detail_empty": item.get("_detail_empty"),
        "platform": PLATFORM_NAME,
        "status": status,
        "region": region,
        "storeName": (store_name_of(item.get("cardTitle", ""))
                      or title_of(text)),
        "benefit": (item.get("cardBenefit") or "").strip()[:200],
        "possibleDays": "", "possibleTime": "", "impossibleDays": "",
        "applyEndAt": extract_dday_deadline(text),
        "reviewEndAt": "", "announceAt": "", "contact": "",
        "link": item["link"], "campaignId": item["campaignId"],
        "businessGuide": "", "keywords": "",
        "applicants": applicants, "recruit": recruit,
        "competitionRatio": ratio,
    }


def main():
    global PARSE_STARTED_AT
    kst_now = get_kst_now()
    PARSE_STARTED_AT = kst_now.strftime("%Y-%m-%dT%H:%M:%S+09:00")
    allowed, reason = is_schedule_allowed(kst_now)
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

    session = requests.Session()
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Accept": "text/html,application/xhtml+xml",
        "Referer": BASE_URL + "/cp/",
    })
    cookie = cookie_header_value(AUTH_RAW)
    if cookie:
        _auth_mode, _auth_names, _auth_used = seed_fixed_auth(
            session, cookie, BASE_URL, "GANGNAM_AUTH")
        globals()["AUTH_DIAG_PREFIX"] = (
            f"인증방식={_auth_mode or '없음'} "
            f"사용쿠키={','.join(_auth_used[:6]) or '없음'} / ")
    else:
        print("GANGNAM_AUTH가 없어 신청목록 확인불가로 목록만 파싱합니다.",
              flush=True)

    candidates = {}
    first_list_html = ""
    first_list_url = LIST_URLS[0] if LIST_URLS else BASE_URL + "/cp/"
    for idx, url in enumerate(LIST_URLS):
        if idx:
            time.sleep(LIST_PAGE_DELAY)
        print(f"목록 조회 {idx + 1}/{len(LIST_URLS)}: {url}", flush=True)
        page = fetch_html(session, url, "목록")
        if STOP_REQUESTS:
            break
        if not first_list_html:
            first_list_html, first_list_url = page, url
        search_region = SEARCH_REGIONS[idx] if idx < len(SEARCH_REGIONS) else ""
        for item in parse_campaign_links(page, url):
            item["searchRegion"] = search_region
            prev = candidates.get(item["campaignId"])
            if prev is None:
                candidates[item["campaignId"]] = item
            elif search_region and not prev.get("searchRegion"):
                prev["searchRegion"] = search_region

    print(f"목록에서 캠페인 링크 {len(candidates)}건 추출", flush=True)

    # 신청 목록 대조: 메뉴 링크(실제 href) 우선, 없으면 후보 경로 최대 3회.
    # 인증 실패해도 목록 파싱은 유지하고 후보에 신청목록 확인불가를 붙인다.
    auth_state = "no_auth"
    applied_items = []
    if cookie and not STOP_REQUESTS:
        time.sleep(LIST_PAGE_DELAY)
        if APPLIED_URL_OVERRIDE:
            applied_urls = [urljoin(BASE_URL + "/", APPLIED_URL_OVERRIDE)]
            print("신청 목록 경로: GANGNAM_APPLIED_URL 지정값 사용", flush=True)
        else:
            nav_url = applied_url_from_nav(first_list_html, first_list_url)
            if nav_url:
                applied_urls = [nav_url]
                print(f"신청 목록 경로: 목록 메뉴 링크에서 확인 {nav_url}",
                      flush=True)
            else:
                applied_urls = [BASE_URL + path for path in APPLIED_CANDIDATE_PATHS]
                print("신청 목록 경로: 메뉴 링크에서 못 찾아 후보 경로 "
                      f"{len(applied_urls)}개를 순서대로 시도", flush=True)
        auth_state, applied_items = fetch_applied(session, applied_urls)
        if auth_state == "ok":
            print(f"신청 목록 대조 완료: 신청 {len(applied_items)}건, "
                  "이미 신청한 캠페인은 후보에서 제외합니다.", flush=True)
        elif auth_state == "auth_failed":
            print("인증 실패: 후보 수집은 계속하고 후보를 신청목록 확인불가로 "
                  "표시합니다.", flush=True)
        elif auth_state == "stopped":
            print("신청 목록 확인 중 제한/이상 신호: 그 회차 추가 요청을 "
                  "멈추고 후보를 신청목록 확인불가로 표시합니다.", flush=True)
        elif auth_state == "not_found":
            print("신청 목록 대조 불가(경로/구조): 후보 수집은 계속하고 "
                  "후보를 신청목록 확인불가로 표시합니다.", flush=True)
        elif auth_state == "error":
            print("신청 목록 HTTP 오류: 후보 수집은 계속하고 후보를 "
                  "신청목록 확인불가로 표시합니다.", flush=True)
    # 끝난 신청(미선정·종료·리뷰등록완료)은 removed로 분리한다.
    # 대조 성공(auth ok)일 때만 보내고, 아니면 send_webhook 게이트가 막는다.
    removed_applied_ids = []
    status_counts = _new_applied_status_counts()
    unknown_diags = []
    if auth_state == "ok":
        kept_applied = []
        for item in applied_items:
            _count_applied_status(status_counts, item.get("status") or "")
            if item.get("status") in EXCLUDED_APPLIED_STATUSES:
                if item.get("campaignId"):
                    removed_applied_ids.append(str(item["campaignId"]))
            elif item.get("status") == APPLIED_STATUS_UNKNOWN:
                unknown_diags.append(
                    {"tokens": item.get("_unknownTokens")
                     or ["표식후보없음"]})
                continue  # 상태 미검증: 신청내역 행을 만들지 않는다
            else:
                kept_applied.append(item)
        applied_items = kept_applied
    elif auth_state != "stopped":
        # 대조가 안 된 회차의 미검증 신청 항목은 신청내역에 반영하지
        # 않는다(후보 제외에도 쓰지 않고 신청목록 확인불가로만 표시).
        # stopped는 인증 통과한 페이지에서 모은 부분 항목이라 유지한다.
        applied_items = []
    applied_ids = {item["campaignId"] for item in applied_items} | set(
        removed_applied_ids)
    candidate_status = (
        "미신청(신청목록 대조 완료)" if auth_state == "ok" else "신청목록 확인불가"
    )

    # 1단계: 카드의 [시도 구]·제공·신청 인원으로 후보를 추린다.
    shortlist, excluded_applied = build_shortlist(candidates, applied_ids)
    print(
        f"후보 기준 통과 {len(shortlist)}건 "
        f"(이미 신청해 제외 {excluded_applied}건, "
        f"상세 확인은 최대 {MAX_DETAIL_CALLS}건)",
        flush=True,
    )

    # 2단계: 앞에서부터 상세 최대 5건을 열어 시간·주소를 확인하고,
    # 나머지는 카드 값만으로 전송한다.
    # 시트에 상세가 이미 채워진 곳은 카드 값만 보내고 다시 열지 않는다.
    _known = known_details(WEBHOOK_URL, PLATFORM_NAME)
    known_ids = _known["cand"] if _known else set()
    items = []
    detail_calls = 0
    candidate_detail_cap = MAX_DETAIL_CALLS  # 본 후보 우선, 신청내역 보완은 남은 슬롯만
    for ratio, applicants, recruit, item in shortlist:
        if len(items) >= MAX_CANDIDATES:
            break
        text = item["cardText"]
        detail_html = ""
        is_known = str(item["campaignId"]) in known_ids
        if not is_known and detail_calls < candidate_detail_cap \
                and not STOP_REQUESTS:
            detail_calls += 1
            time.sleep(DETAIL_REQUEST_DELAY)
            detail_html = fetch_html(session, item["link"], "상세")
        region = item["_region"]
        if not detail_html:
            # 이미 확보한 곳은 전에 주소까지 확인돼 시트에 있는 곳이다.
            if item["_regionState"] == "ok" or is_known:
                items.append(card_only_item(
                    item, region, applicants, recruit, ratio,
                    candidate_status))
            continue
        detail_text = detail_main_text(clean_text(detail_html))
        _mark_detail_result(item, detail_text)
        addr_region, region_reason = address_region_detail(
            _section_text(detail_html, "방문 및 예약"))
        if region_reason == "주소줄없음":
            addr_region, region_reason = address_region_detail(detail_text)
        if region_reason == "제외지역":
            region = ""
        elif item["_regionState"] == "verify":
            # 부천·인천 중구는 주소가 확인된 것만 보낸다.
            region = (region or addr_region) if addr_region else ""
        elif not addr_region:
            region_reason = "카드지역표기"
        print(
            f"상세 확인 id={item['campaignId']} 신청 {applicants}명·모집 {recruit}명 "
            f"{ratio}대1 지역={('확인:' + region) if region else '미확인'} "
            f"사유={region_reason}",
            flush=True,
        )
        if not region:
            continue
        full_text = text + "\n" + detail_text
        fields = extract_detail_fields(detail_html, item)
        print(
            f"  업체명={fields['storeName'] or '확인불가'} "
            f"제공={fields['benefit'] or '확인불가'} "
            f"체험={fields['possibleTime'] or '확인불가'} "
            f"신청마감={fields['applyEndAt'] or '확인불가'} "
            f"리뷰마감={fields['reviewEndAt'] or '확인불가'} "
            f"연락처={fields['contact'] or '확인불가'}",
            flush=True,
        )

        items.append({
            "_detail_checked": item.get("_detail_checked"),
            "_detail_empty": item.get("_detail_empty"),
            "_detail_offer_hint": item.get("_detail_offer_hint"),
            "_detail_apply_hint": item.get("_detail_apply_hint"),
            "_detail_review_hint": item.get("_detail_review_hint"),
            "platform": "강남맛집",
            "status": candidate_status,
            "region": region,
            "storeName": fields["storeName"],
            "benefit": fields["benefit"],
            "possibleDays": fields["possibleDays"],
            "possibleTime": fields["possibleTime"],
            "impossibleDays": fields["impossibleDays"],
            "applyEndAt": (fields["applyEndAt"] or extract_deadline(
                full_text, ["신청 마감", "모집 마감", "마감"])
                or extract_dday_deadline(full_text)),
            "reviewEndAt": (fields["reviewEndAt"] or extract_deadline(
                full_text, ["리뷰 마감", "후기 마감"])
                or _relative_review_deadline(full_text)),
            "announceAt": fields.get("announceAt", ""),
            "contact": fields["contact"],
            "link": item["link"],
            "campaignId": item["campaignId"],
            "businessGuide": fields["businessGuide"],
            "keywords": fields["keywords"],
            "address": fields.get("address", ""),
            "postingGuide": fields.get("postingGuide", ""),
            "reservationCondition": fields.get("reservationCondition", ""),
            "nearestStation": fields.get("nearestStation", ""),
            "tmapUrl": fields.get("tmapUrl", ""),
            "applicants": applicants,
            "recruit": recruit,
            "competitionRatio": ratio,
        })

    if not STOP_REQUESTS:
        detail_calls = enrich_applied_items(
            session, applied_items, detail_calls, MAX_DETAIL_CALLS)
    # 후보는 appliedItems(신청내역)에 섞지 않고 candidateItems로 분리한다.
    # 상세 enrich 뒤 신청 마감 경과 재검사(날짜/D+ 기준, 미확인 포함)
    _passed = [c for c in items if _candidate_deadline_passed(c)]
    if _passed:
        print(f"신청 마감 경과 후보 {len(_passed)}건 제외(상세·카드 날짜 기준)", flush=True)
    items = [c for c in items if c not in _passed]

    candidate_items = [
        candidate_item(
            {"campaignId": it["campaignId"], "link": it["link"],
             "region": it["region"], "name": it["storeName"],
             "offer": it["benefit"], "applicants": it["applicants"],
             "_detail_checked": it.get("_detail_checked"),
             "_detail_empty": it.get("_detail_empty"),
             "_detail_offer_hint": it.get("_detail_offer_hint"),
             "_detail_apply_hint": it.get("_detail_apply_hint"),
             "_detail_review_hint": it.get("_detail_review_hint"),
             "recruit": it["recruit"],
             "possibleDays": it["possibleDays"],
             "contact": it["contact"],
             "businessGuide": it["businessGuide"],
             "announceAt": it.get("announceAt", ""),
             "keywords": it["keywords"],
             "address": it.get("address", ""),
             "postingGuide": it.get("postingGuide", ""),
             "reservationCondition": it.get("reservationCondition", ""),
             "nearestStation": it.get("nearestStation", ""),
             "tmapUrl": it.get("tmapUrl", "")},
            status=it["status"], possible_time=it["possibleTime"],
            apply_end=it["applyEndAt"], review_end=it["reviewEndAt"],
            impossible_days=it["impossibleDays"],
            applied_checked=(auth_state == "ok"))
        for it in items]
    print(f"강남맛집 전송 신청 {len(applied_items)}건·후보 {len(candidate_items)}건 "
          f"(상세조회 {detail_calls}회, 인증 상태={auth_state}). "
          "시트 웹훅 전송 중...", flush=True)
    # 후보 0건·중단 회차도 parseStatus를 보내 조회 기록에 남긴다.
    # 후보 수집과 신청 목록 대조를 분리해 기록한다(2026-12-22 지시):
    # - 목록·상세 수집이 제한 신호 없이 끝났으면 후보 수집 정상(ok)으로
    #   기록하고, 신청 목록 대조 실패는 appliedChecked=0과 사유의 진단
    #   서명으로만 남긴다(전체 실패로 기록하지 않는다).
    # - 제한/이상 신호로 멈춘 회차는 그 상태(restricted/timeout 등)로
    #   기록해 후보 수집 정상으로 덮지 않는다.
    # 신청 0건 대조로 오인하지 않도록 확인불가 사유는 반드시 남긴다.
    applied_checked = auth_state == "ok"
    candidate_checked = not STOP_REQUESTS and auth_state != "stopped"
    if not candidate_checked:
        # parse_status_payload가 STOP_KIND를 쓰고, STOP 없이 stopped만
        # 온 예외 경로도 ok로 기록하지 않는다.
        final_status = None if STOP_KIND else "stopped"
        final_reason = (
            f"{STOP_REASON or '요청 중단'}; 후보 수집 중단, "
            + ("신청 목록 대조 완료" if applied_checked else
               f"신청 목록 대조 확인불가({auth_state})"))
    elif applied_checked:
        final_status = "ok"
        final_reason = _applied_status_reason(status_counts, applied_items,
                                                 unknown_diags)
    else:
        final_status = "ok"
        final_reason = (
            f"후보 수집 정상(후보 {len(candidate_items)}건), "
            f"신청 목록 대조 확인불가({auth_state}): "
            f"{AUTH_DIAG_PREFIX}{LAST_AUTH_DIAG or '진단서명 없음'}"
            + (" -> GANGNAM_AUTH 쿠키 갱신 필요"
               if "쿠키만료추정" in LAST_AUTH_DIAG else
               " -> 쿠키 갱신보다 경로·구조 확인 우선"
               if auth_state in ("auth_failed", "not_found") else ""))
    send_webhook(session, applied_items, candidate_items,
                 removed_applied_ids=removed_applied_ids,
                 applied_checked=applied_checked,
                 status=final_status,
                 reason=final_reason,
                 counts={"detailCalls": detail_calls,
                         "removed": len(removed_applied_ids),
                         **_applied_status_count_fields(status_counts),
                         "authState": auth_state,
                         "candidateChecked": 1 if candidate_checked else 0,
                         "appliedChecked": 1 if applied_checked else 0})


if __name__ == "__main__":
    try:
        main()
    except Exception as _exc:
        # 예상 못 한 크래시도 조회 기록에 남긴다(비밀값·예외문구 제외).
        print(f"예상 못 한 오류({type(_exc).__name__}) -> "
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
