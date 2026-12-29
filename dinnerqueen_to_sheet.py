#!/usr/bin/env python3
"""디너의여왕 인증 파싱 -> 체험단 시트 웹훅 전송.

사용자가 로그인 후 복사한 Cookie 값을 저장소 비밀값 DINNERQUEEN_AUTH로
받아 Cookie 헤더로만 사용한다. 값은 코드·로그에 남기지 않고
쿠키 이름만 로그에 남긴다. 비밀값이 없으면 config_missing으로
parseStatus만 전송하고 중단한다.

- 신청 목록: /mypage 한 곳만 본다(2026-12-21 확정). 추측 경로는 메인으로
  떨어져 공개 캠페인 카드를 신청으로 오인한 사고가 있어 쓰지 않는다.
  화면의 신청한/선정된 캠페인 건수와 추출 카드 수가 일치할 때만
  대조 완료로 기록하고, 어긋나면 신청목록 확인불가로 분리한다.
- 후보 수집: 지역 필터 /taste?ct=지역&area1/area2 4개(인천/부천/부평, 일산/파주/고양/김포/포천, 서울 강서/목동/마곡, 서울 여의도/영등포/구로; 2026-12-20 목록 페이지에서 확인) (검색 최대 4회, 상세 최대 8건, 간격 8초)
- 후보 기준: 블로그 방문형만(배송·재택·기자단·릴스·클립·인스타·유튜브 제외),
  지역(부천 원미구 제외·인천 연수/송도/강화/미추홀/남동/영종/검단 제외·
  서울 강서/영등포·김포·고양), 경쟁률 5:1 이상 또는 신청 300명 이상.
- 실행 창: 평일 05:00·14:00 / 주말 08:00·15:00 KST부터 45분. 수동 검증은
  DINNERQUEEN_FORCE_RUN=1. candidateItems/parseStatus/appliedItems 전송,
  웹훅 전송 시 인증 헤더 제거.
- 타임아웃 연결 15초·응답 90초, 재시도 없이 즉시 중단·기록.
  429·제한·캡차 신호는 즉시 중단·재시도 없음.
"""
import hashlib
import html
import os
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urljoin

import requests

from candidate_filter_common import (
    cap_candidates, gem_first, is_easy_gem,
    is_non_food, known_details, offer_amount,
    order_unknown, regions_for_now, rotate)

BASE_URL = "https://dinnerqueen.net"
WEBHOOK_URL = os.environ.get("APPS_SCRIPT_WEBHOOK_URL", "").strip()
AUTH_RAW = os.environ.get("DINNERQUEEN_AUTH", "").strip()
AUTH_ENV_NAME = "DINNERQUEEN_AUTH"
FORCE_ENV_NAME = "DINNERQUEEN_FORCE_RUN"
PLATFORM_NAME = "디너의여왕"

SCHEDULE_WEEKDAY_KST = ((5, 0), (14, 0))
SCHEDULE_WEEKEND_KST = ((8, 0), (15, 0))
SCHEDULE_WINDOW_MINUTES = 45
MAX_SEARCH_CALLS = 4
MAX_DETAIL_CALLS = 8
REQUEST_DELAY = 8.0

# /mypage/widget 등 추측 경로는 메인 페이지로 떨어진다. 로그인 상태
# 메인에는 '나의 캠페인' 내비 문구와 공개 캠페인 카드가 함께 있어
# 신청 목록으로 오인했다(2026-12-20 신청 32건 오기록). 실제 신청
# 목록인 /mypage만 시도한다.
APPLIED_PATH_CANDIDATES = ["/mypage"]
SEARCH_URLS = [("인천/부천", "/taste?ct=" + quote("지역") + "&area1=" + quote("경기")
               + "&area2=" + quote("인천/부천/부평")),
               ("고양/김포", "/taste?ct=" + quote("지역") + "&area1=" + quote("경기")
                + "&area2=" + quote("일산/파주/고양/김포/포천")),
               ("서울 강서", "/taste?ct=" + quote("지역") + "&area1=" + quote("서울")
                + "&area2=" + quote("강서/목동/마곡")),
               ("서울 영등포", "/taste?ct=" + quote("지역") + "&area1=" + quote("서울")
                + "&area2=" + quote("여의도/영등포/구로"))]
CARD_LINK_RE = re.compile(
    r'''href\s*=\s*["']((?:https?://(?:www\.)?dinnerqueen\.net)?/?taste/(\d+)[^"']*)["']'''
    r'''|href\s*=\s*((?:https?://(?:www\.)?dinnerqueen\.net)?/?taste/(\d+)[^\s>]*)'''
    r'''|location(?:\.href|\.replace|\.assign)?\s*(?:=|\()\s*["']((?:https?://(?:www\.)?dinnerqueen\.net)?/?taste/(\d+)[^"']*)["']''')
CARD_CLASS_MARKER = "qz-dq-card__link"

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
LOGIN_MARKERS = ["/login/form", "/login?"]

STOP = False
LAST_REQUEST_AT = 0.0
LAST_FINAL_URL = ""
LAST_REDIRECT_CHAIN = []  # 최근 fetch 이동 단계(상태:경로만)
LAST_SET_COOKIE_NAMES = []  # 최근 응답 Set-Cookie 이름만(값 금지)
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
    from urllib.parse import urljoin, urlsplit as _usplit
    globals()["LAST_REDIRECT_CHAIN"] = []
    seen = {url}
    for _ in range(5):
        _sync_cookie_header(session, res)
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
        globals()["LAST_REDIRECT_CHAIN"].append(
            f"{res.status_code}:{_usplit(target).path or '/'}")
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



_COOKIE_ATTR_NAMES = {"path", "domain", "expires", "max-age", "httponly",
                      "secure", "samesite", "partitioned", "priority"}


def _clean_cookie_header(raw):
    """복사 형식이 달라도 Cookie 헤더 값으로 정규화한다(값 자체는 불변).

    - 'Cookie:' 접두사·감싼 따옴표 제거
    - Set-Cookie를 복사한 경우 Path/Domain/Expires 등 속성 구간 제거
      (속성을 쿠키로 보내면 서버가 세션을 못 알아볼 수 있다)
    - 줄마다 name=value인 복사본은 '; '로 잇는다
    - 쿠키 편집기 JSON({"이름":"값"} 또는 [{"name":..,"value":..}]) 변환
    """
    v = (raw or "").strip()
    if v[:1] in ("{", "["):
        try:
            import json as _json
            data = _json.loads(v)
            pairs = []
            if isinstance(data, dict):
                pairs = [(str(k), str(val)) for k, val in data.items()]
            elif isinstance(data, list):
                pairs = [(str(r.get("name", "")), str(r.get("value", "")))
                         for r in data if isinstance(r, dict)]
            pairs = [(k.strip(), val) for k, val in pairs
                     if k.strip() and k.strip().lower()
                     not in _COOKIE_ATTR_NAMES]
            if pairs:
                return "; ".join(f"{k}={val}" for k, val in pairs)
        except Exception:
            pass
    v = v.strip("'\"").strip()
    v = re.sub(r"(?i)^cookie\s*:\s*", "", v)
    parts = []
    for chunk in re.split(r"[;\r\n]+", v):
        chunk = chunk.strip().strip("'\"").strip()
        if not chunk:
            continue
        name = chunk.split("=", 1)[0].strip().lower()
        if name in _COOKIE_ATTR_NAMES:
            continue
        if "=" not in chunk and name in ("httponly", "secure"):
            continue
        parts.append(chunk)
    return "; ".join(parts)


# 분석·광고 쿠키 이름 접두사. _fwb/fwb는 네이버 광고 전환 쿠키로
# 로그인 세션이 아니다. Cookie 줄이 이 이름으로 시작해도 뒤에 세션
# 쿠키가 함께 있어야 인증되며, 이런 이름만 있으면 다른 요청(분석
# 요청)의 Cookie를 복사한 것으로 본다.
_ANALYTICS_COOKIE_PREFIXES = ("_fwb", "fwb", "_ga", "_gid", "_gat",
                              "_gcl", "_fbp", "_fbc", "_scid", "wcs_bt",
                              "nwb", "na_", "kk_", "_clck", "_clsk")


def _analytics_only_cookie(names):
    """쿠키 이름이 전부 분석·광고 쿠키면 True(세션 쿠키 없음)."""
    return bool(names) and all(
        n.strip().lower().startswith(_ANALYTICS_COOKIE_PREFIXES)
        for n in names)


def _sync_cookie_header(session, res):
    """서버 Set-Cookie를 수동 Cookie 헤더에 반영한다.

    수동 헤더가 있으면 requests 쿠키 jar가 헤더를 만들지 못해,
    서버가 회전시킨 세션 ID·보조 쿠키가 다음 요청에 실리지 않는다
    (홈에서 세션을 새로 발급받고 마이페이지에서 못 알아보는 형태).
    브라우저처럼 응답 쿠키로 헤더를 갱신하되, 빈 값은 삭제한다.
    값은 로그에 남기지 않는다.
    """
    try:
        jar = getattr(res, "cookies", None)
        if not jar:
            return
        for _c in jar:
            if _c.name not in globals()["LAST_SET_COOKIE_NAMES"]:
                globals()["LAST_SET_COOKIE_NAMES"].append(_c.name)
        current = {}
        for chunk in (session.headers.get("Cookie") or "").split(";"):
            if "=" in chunk:
                k, val = chunk.split("=", 1)
                current[k.strip()] = val.strip()
        changed = False
        for c in jar:
            if c.value:
                if current.get(c.name) != c.value:
                    current[c.name] = c.value
                    changed = True
            elif c.name in current:
                del current[c.name]
                changed = True
        if changed:
            if current:
                session.headers["Cookie"] = "; ".join(
                    f"{k}={val}" for k, val in current.items())
            else:
                session.headers.pop("Cookie", None)
    except Exception:
        pass


def _match_href_id(m):
    """CARD_LINK_RE 대안 그룹 쌍에서 (href, campaignId)를 꺼낸다."""
    groups = m.groups()
    for i in range(0, len(groups) - 1, 2):
        if groups[i]:
            return groups[i], groups[i + 1]
    return "", ""


def _login_required_signal(page):
    """JS/메타 이동·로그인 요구 문구 신호. 없으면 빈 문자열.

    한국 PHP 체험단은 미인증 마이페이지에 HTTP 리다이렉트 대신
    alert('로그인 후...')+location.href 스텁을 주는 경우가 많다.
    clean()이 script를 지우므로 원본 HTML에서 봐야 한다. 이 신호는
    신청 확정 근거가 아니라 인증 상태 진단·기록용이다.
    """
    raw = page or ""
    targets = re.findall(
        r"location(?:\.href|\.replace|\.assign)?\s*(?:=|\()\s*['\"]([^'\"]+)['\"]", raw)
    targets += re.findall(
        r"<meta[^>]+http-equiv\s*=\s*['\"]?refresh['\"]?[^>]+"
        r"url\s*=\s*([^'\">\s]+)", raw, flags=re.I)
    for t in targets:
        if _is_login_url(t) or "login" in t.lower():
            return "js_login"
    if re.search(r"(alert|confirm)\s*\(\s*['\"][^'\"]*"
                 r"(로그인\s*(후|해|이\s*필요|하세요)|회원만|"
                 r"접근\s*권한|권한이\s*없)", raw):
        return "alert_login"
    if 'type="password"' in raw or "type='password'" in raw:
        return "login_form"
    for t in targets:
        from urllib.parse import urlsplit as _us
        if _us(t).path in ("", "/", "/index.php", "/index.html",
                           "/main.php", "/main"):
            return "js_main"
    return ""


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
        reason = STOP_REASON or reason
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
                 metric_items=None,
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
        "metricItems": metric_items or [],
        "removedAppliedIds": (list(dict.fromkeys(str(x) for x in (removed_applied_ids or []) if str(x)))
                              if applied_checked else []),
        "parseStatus": parse_status_payload(status, reason, merged),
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


def candidate_item(c, possible_time="", apply_end="", review_end="",
                   applied_checked=True):
    a, r = _to_int(c.get("applicants")), _to_int(c.get("recruit"))
    return {
        "platform": PLATFORM_NAME,
        "status": "후보",
        "region": c.get("region", ""),
        "storeName": c.get("name", ""),
        "benefit": (globals()["clean_offer_value"](c.get("offer", ""))
                    if "clean_offer_value" in globals()
                    else c.get("offer", "")),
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
        "reviewEndMissingReason": ("" if review_end else
                                   c.get("review_end_missing_reason", "")),
        "announceAt": c.get("announce_at") or c.get("announceAt", ""),
        "contact": c.get("contact", ""),
        "link": c.get("link", ""),
        "campaignId": str(c.get("campaignId", "")),
        "businessGuide": c.get("guide", ""),
        "keywords": c.get("keywords", ""),
        "address": c.get("address", ""),
        "postingGuide": c.get("postingGuide", ""),
        "reservationCondition": c.get("reservationCondition", ""),
        "nearestStation": c.get("nearestStation", ""),
        "tmapUrl": c.get("tmapUrl", ""),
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
    txt = html.unescape(txt).replace("\u00a0", " ").replace(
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
    _sync_cookie_header(session, res)
    _fix_encoding(res)
    return res.text


def parse_cards(page, applied=False):
    """캠페인 상세 링크 주변 텍스트로 카드 구성(링크 앞 600자 포함).

    applied=True면 링크부터 다음 링크 전까지만 본다. 앞 600자를
    포함하면 옆 카드의 신청완료·신청취소 표식이 섞여 공개 카드를
    신청 카드로 오인할 수 있다.
    """
    matches = list(CARD_LINK_RE.finditer(page))
    # 신청 목록에서는 카드 클래스 마커로 거르지 않는다. 하단 추천
    # 카드에만 마커가 있으면 실제 신청 카드가 탈락한다.
    marked = []
    if CARD_CLASS_MARKER and not applied:
        marked = [m for m in matches
                  if CARD_CLASS_MARKER in page[max(0, m.start() - 80):m.start()]]
        if marked:
            matches = marked
    by_id = {}
    for i, m in enumerate(matches):
        _href, cid = _match_href_id(m)
        end = matches[i + 1].start() if i + 1 < len(matches) else m.start() + 12000
        prev_end = matches[i - 1].end() if i > 0 else 0
        # 카드 클래스 마커가 붙은 링크는 카드 맨 앞(<a class=... href=...>)이다.
        # 앞 600자를 포함하면 앞 카드 끝의 '신청 n/m'을 이 카드의 숫자로
        # 읽는다(2026-12-27 확인: 인현통닭 47/7을 앞 카드 9/1로 기록).
        # 태그 시작(<a)부터 잘라 자기 카드만 본다.
        if applied:
            start = m.start()
        elif marked:
            start = max(prev_end, page.rfind("<", 0, m.start()))
        else:
            start = max(prev_end, m.start() - 600)
        inner = page[start:min(end, m.start() + 12000)]
        card = card_dict(urljoin(BASE_URL, html.unescape(_href)), cid, inner)
        # 같은 캠페인이 중복되면 필드 단위로 병합한다(제공 있는 쪽 채택).
        if cid not in by_id:
            by_id[cid] = card
        else:
            prev = by_id[cid]
            for key in ("name", "offer", "region", "applicants", "recruit"):
                if not prev.get(key) and card.get(key):
                    prev[key] = card[key]
            if len(card["text"]) > len(prev["text"]):
                prev["text"] = card["text"]
    return list(by_id.values())


def card_dict(link, cid, inner):
    inner = re.sub(r"^href\s*=\s*['\"][^'\"]*['\"]>", "", inner)
    text = clean(inner)
    # title 속성(디너의여왕·링블 h3)이 있으면 제목으로 우선 쓴다.
    attr = re.search(r"title\s*=\s*[\'\"]([^\'\"]{2,120})[\'\"]", inner)
    if attr:
        text = html.unescape(attr.group(1)) + "\n" + text
    title_m = re.search(r"\[\s*([^\]]{1,30})\]\s*([^\n]{1,80})", text)
    region = title_m.group(1).strip() if title_m else ""
    if region in ("블로그", "방문형", "배송형", "기자단", "인스타",
                  "릴스", "클립", "유튜브", "맛집", "카페", "뷰티",
                  "생활", "제품", "서비스"):
        region = ""  # 유형/카테고리 bracket은 지역이 아니다
    name = title_m.group(2).strip() if title_m else ""
    name = re.sub(r"\s*신청하기\s*$", "", name)
    name = re.sub(r"^href\s*=\s*['\"][^'\"]*['\"]>\s*", "", name).strip()
    if not name:
        for line in text.splitlines():
            if len(line) >= 2 and not re.fullmatch(r"[\d,./:~\- ]+", line):
                name = line[:60]
                break
    cnt = (re.search(r"신청\s*([\d,]+)\s*/\s*모집\s*([\d,]+)", text)
           or re.search(r"신청\s*([\d,]+)\s*/\s*([\d,]+)\s*명", text)
           or re.search(r"신청\s*([\d,]+)\s*/\s*([\d,]+)(?!\d)", text)
           or re.search(r"([\d,]+)\s*/\s*([\d,]+)\s*명", text))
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
    # 제공 내역: 제목 뒤 구간에서 제공형 줄을 우선하고, 없으면
    # 카드 전체(앞 14줄)에서 제공형 줄을 찾는다. 2026-12-21 후보
    # 제공 빈칸 10/18이 상세 상한 8건과 정확히 맞아 카드 단계
    # 추출이 비어 있던 것이 확인돼 구간을 넓혔다. 지역/카테고리/
    # 날짜/D-day/신청수 줄은 제공으로 집지 않는다.
    offer = ""
    lines = text.splitlines()
    _offer_good = re.compile(
        r"(?:₩|￦)\s*[\d,]+|\d[\d,]*\s*(?:만\s*\d\s*천|천|만)?\s*원"
        r"|\d+\s*만\s*(?:상당|원어치)|세트|이용권|식사권|체험권|인분|"
        r"코스|무료|제공|상품권|금액권|자유이용")
    def _offer_cand(nxt):
        return (len(nxt) >= 4
                # CSS 클래스 토큰 잔재(qz-collapse 등)는 제공 후보 아님
                and not re.fullmatch(r"[a-z][a-z0-9_-]*", nxt.strip())
                and not re.search(r"신청|마감|남음|Only|모집", nxt)
                and not re.fullmatch(
                    r"(제공\s*(내역|내용|혜택|상품)|리뷰\s*정보|"
                    r"[^\[\]]{1,20}\]|D\s*-\s*\d+|"
                    r"\d{1,2}[./]\d{1,2}.*)", nxt.strip()))
    for i, line in enumerate(lines):
        if name and name[:20] in line:
            cands = [nxt for nxt in lines[i + 1:i + 11]
                     if _offer_cand(nxt)]
            for nxt in cands:
                if _offer_good.search(nxt):
                    offer = nxt[:120]
                    break
            if not offer and cands:
                offer = cands[0][:120]
            break
    if not offer or not _offer_good.search(offer):
        for nxt in lines[:20]:
            if _offer_cand(nxt) and _offer_good.search(nxt) \
                    and (not name or name[:20] not in nxt):
                offer = nxt[:120]
                break
    return {"campaignId": cid, "link": link, "region": region,
            "name": name, "offer": offer, "applicants": applicants,
            "recruit": recruit, "text": text}


def region_ok(text):
    # 부산 강서구처럼 비수도권 동명 지역을 서울 강서로 오인하지 않는다.
    if re.search(r"부산|대구|광주|대전|울산|세종|제주|강원|충북|충남|"
                 r"전북|전남|경북|경남", text or "") and not re.search(
                     r"서울|인천|경기|부천|김포|고양", text or ""):
        return False
    if any(t in text for t in EXCLUDE_TOKENS):
        return False
    return any(t in text for t in INCLUDE_TOKENS)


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


# 발표일 라벨 단일 출처(2026-12-24 결산 개선 2 후속): 후보 상세만
# 선정일·당첨자 발표를 보고 신청 카드·신청 상세 보완·카드 폴백은
# 좁은 목록을 써서, 같은 문구가 경로에 따라 잡히거나 빠졌다.
# 모든 발표일 추출 경로가 이 목록을 쓴다. '선정 안내'처럼 날짜가
# 체험 마감일 수 있는 표현은 안내일·공지일 형태만 인정한다.
_ANNOUNCE_KEYWORDS = ["리뷰어 발표", "선정자 발표", "당첨자 발표",
                      "선정 발표", "결과 발표", "발표 예정일",
                      "선정 예정일", "발표일", "선정일", "당첨일",
                      "선정 공지일", "선정 안내일", "당첨 안내일",
                      "결과 안내일", "발표"]
_ANNOUNCE_HINT_RE = re.compile(
    r"발표|선정일|당첨일|선정\s*예정|공지일|안내일")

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
        elif _ANNOUNCE_HINT_RE.search(kw):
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
                # 라벨 줄과 날짜 줄 사이에 빈 줄이 낀 표 구조도 본다.
                nxt = next((ln for ln in lines[1:3] if ln.strip()), "")
                if not re.search(r"리뷰|신청|모집|체험|방문|키워드|가이드", nxt):
                    seg = nxt
                    dates = [d for d in date_re.finditer(seg)
                             if _fmt_deadline_date(d.group(1), d.group(2),
                                                   d.group(3))]
            if not dates or dates[0].start() > 30:
                continue
            pick = dates[0]
            if not _ANNOUNCE_HINT_RE.search(kw) and len(dates) >= 2 and re.search(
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


def extract_offer_detail(text, fallback=""):
    """상세 텍스트의 제공내역 라벨 뒤 내용을 뽑는다."""
    _val = _offer_from_text(text, "")
    if _val:
        return _val
    lines = [l.strip() for l in (text or "").splitlines() if l.strip()]
    for i, line in enumerate(lines):
        m = re.search(r"제공\s*(내역|내용|혜택|상품)", line)
        if m:
            rest = line[m.end():].strip(" :/-")
            parts = [rest] if len(rest) >= 3 else []
            for nxt in lines[i + 1:i + 4]:
                if re.search(r"신청|마감|체험|방문|키워드|가이드", nxt):
                    break
                parts.append(nxt)
            val = " ".join(parts).strip()
            if len(val) >= 3:
                return val[:200]
    return fallback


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
                # '매일 18:00 / 19:30 (2타임 중 1개)'처럼 시작 시각만 나열.
                pm = re.search(
                    r"(평일|주말|매일)?\s*((?:[01]?\d|2[0-3]):[0-5]\d"
                    r"(?:\s*[/,·]\s*(?:[01]?\d|2[0-3]):[0-5]\d)+)", cand)
                if pm:
                    times = re.findall(r"\d{1,2}:\d{2}", pm.group(2))
                    return f"{pm.group(1) or ''} {', '.join(times)}".strip()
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
            first = f"{day} {rng}".strip()
            # 같은 줄의 추가 시간대(예: 12~14시, 17~19시 / 평일·토 분리)도 붙인다.
            extras = []
            for m2 in TIME_RANGE_RE.finditer(cand, m.end()):
                d1, d2 = m2.group(1) or "", m2.group(2) or ""
                hh1, hh2 = int(m2.group(4)), int(m2.group(8))
                if hh1 > 24 or hh2 > 24:
                    continue
                mm1 = 30 if m2.group(6) else int(m2.group(5) or 0)
                mm2 = 30 if m2.group(10) else int(m2.group(9) or 0)
                dd = f"{d1}~{d2}" if d1 and d2 else d1
                extras.append(
                    f"{dd} {hh1:02d}:{mm1:02d}~{hh2:02d}:{mm2:02d}".strip())
            result = ", ".join([first] + extras)
            # 휴무일/체험불가 요일을 함께 남긴다(예: 일요일 체험불가).
            for ln in lines:
                hm = re.search(r"휴무일\s*[:：]?\s*([^\n]{2,40})", ln)
                if hm and "연중무휴" not in hm.group(1):
                    result += f" (휴무: {hm.group(1).strip()})"
                    break
            return result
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
    # '[서울 강서] 3만원 식사권'·'서울 강서 ] 3만원 식사권'처럼 지역
    # bracket이 제공 앞에 붙은 값은 bracket만 떼고 살린다. '[2인] 세트'
    # 처럼 숫자·인분이 든 bracket은 제공 정보라 떼지 않는다.
    _bm = re.match(r"^\[?([^\[\]]{1,20})\]\s*(.+)$", v)
    if _bm and _OFFER_GOOD.search(_bm.group(2)) and not re.search(
            r"\d|원|인분|세트|코스", _bm.group(1)):
        v = _bm.group(2).strip(" :-/")
    if len(v) < 3 or v.startswith("href="):
        return ""
    # CSS 클래스 토큰 잔재('qz-collapse' 등, 2026-12-22 폴트버거
    # 제공 오염)는 제공이 아니다. 한글·금액 없이 영문 소문자
    # 식별자만으로 된 값과 qz- 접두 토큰을 버려 빈칸으로 돌린다
    # (상세 보완 우선순위에 오르고, 라벨 뒤 실제 제공 줄을 막지 않음).
    if re.fullmatch(r"[a-z][a-z0-9_-]*", v) or \
            re.search(r"(^|\s)qz-[a-z0-9_-]+(\s|$)", v) and \
            not _OFFER_GOOD.search(v):
        return ""
    # 라벨 자체('제공 내역')·지역 bracket 잔재('서울 강서 ]')·HTML
    # 조각은 제공이 아니다. 빈칸으로 돌려 상세 보완 우선순위에
    # 오르게 한다(2026-12-21 디너의여왕 후보 27건 중 20건이 이런 값).
    if re.fullmatch(r"(제공\s*(내역|내용|혜택|상품)|리뷰\s*정보|"
                    r"체험\s*(상품|내역)|협찬\s*상품|진행\s*옵션)", v):
        return ""
    if re.fullmatch(r"[^\[\]]{1,20}\]", v) or \
            re.search(r"<|>|href\s*=|type\s*=|name\s*=", v):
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



def extract_detail_counts(text):
    """상세 상단의 '신청수 / 모집수명'을 뽑는다(목록 카드 수보다 우선).

    리뷰정보 이전 구간에서 처음 나오는 'N / M명'만 본다. 다른
    캠페인 추천 카드의 숫자를 집지 않기 위해서다.
    """
    head = (text or "").split("리뷰정보")[0]
    m = re.search(r"([\d,]+)\s*/\s*([\d,]+)\s*명", head)
    if not m:
        return None, None
    return (int(m.group(1).replace(",", "")),
            int(m.group(2).replace(",", "")))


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


def _review_end_missing_reason(text):
    """상세를 열었는데도 리뷰마감이 빈칸인 이유를 구분한다.

    상세에 리뷰 기간/마감 문구 자체가 없으면 '미표시(상세에 없음)',
    문구는 있는데 날짜·상대 표기를 뽑지 못했으면 '추출 실패'로
    나눠 기록한다(2026-12-23 아침 검증: 디너 리뷰마감 빈칸 87%가
    원래 없는지 추출 실패인지 구분이 없었음). 확인불가로 뭉개지
    않는다.
    """
    if re.search(r"리뷰\s*(기간|등록|마감)|후기\s*마감|콘텐츠\s*등록"
                 r"|포스팅\s*(기간|마감|등록)", text or ""):
        return "리뷰마감 추출 실패(상세에 리뷰 문구 있음)"
    return "리뷰마감 미표시(상세에 없음)"


def extract_schedule_table(text):
    """라벨 3개가 먼저, 날짜 3개가 뒤에 오는 일정표를 순서대로 짝짓는다.

    디너의여왕 상세는 '신청 기간 / 발표 날짜 / 리뷰 기간' 다음에
    '26.12.24 – 26.12.30 / 26.12.31 / 27.01.01 – 27.01.15'가 온다.
    라벨 바로 뒤 날짜를 읽으면 신청 마감이 리뷰 마감으로 들어간다
    (2026-12-26 수정). 반환: (신청 마감, 발표일, 리뷰 마감). 표가
    없거나 순서가 맞지 않으면 세 값 모두 빈칸.
    """
    d = r"(\d{2,4})\s*\.\s*(\d{1,2})\s*\.\s*(\d{1,2})\.?"
    dash = r"\s*[~\-–—]\s*"
    m = re.search(
        r"신청\s*기간\s*발표\s*(?:날짜|일)\s*리뷰\s*기간\s*"
        + d + dash + d + r"\s+" + d + r"\s+" + d + dash + d, text or "")
    if not m:
        return "", "", ""
    g = m.groups()
    dates = [_fmt_deadline_date(*g[i:i + 3]) for i in range(0, 15, 3)]
    if not all(dates) or dates != sorted(dates):
        return "", "", ""
    return dates[1], dates[2], dates[4]


def _drop_name_offer(c):
    """제공이 업체명과 같으면 제공이 아니다(삼계 마곡본점 등)."""
    squash = lambda v: re.sub(r"[\s\[\]]|\d+차", "", str(v or ""))
    offer = c.get("offer") or ""
    name = squash(c.get("name"))
    return "" if name and squash(offer) in (
        name, squash(c.get("region")) + name) else offer


def enrich_card_from_detail(c, text):
    """상세 텍스트로 카드 빈칸(제공·시간·마감·연락처·가이드·키워드) 채움."""
    if not _mark_detail_result(c, text):
        return c  # 상세 빈 응답: checked를 세우지 않고 사유만 남긴다
    c["offer"] = extract_offer_v2(text, c.get("offer", ""))
    # 상세 신청/모집 수가 목록 카드와 다르면 상세를 따른다.
    _da, _dr = extract_detail_counts(text)
    if _da is not None and _dr:
        c["applicants"], c["recruit"] = _da, _dr
    # 상세 체험시간은 목록 추정보다 우선한다(요일 오독 방지).
    _dt = extract_experience_time(text)
    if _dt:
        c["experience_time"] = _dt
    if not c.get("experience_time"):
        c["experience_time"] = (extract_experience_time(text)
                                or extract_experience_time(c["text"]))
    _apply, _announce, _review = extract_schedule_table(text)
    if _review:
        c["apply_end"], c["announce_at"], c["review_end"] = (
            _apply, _announce, _review)
    if not c.get("apply_end"):
        c["apply_end"] = (extract_deadline(
            text, ["신청기간", "신청 마감", "모집 마감", "마감"])
            or extract_dday_deadline(text))
    if not c.get("review_end"):
        c["review_end"] = (extract_deadline(
            text, ["리뷰기간", "리뷰 등록기간", "리뷰 마감", "후기 마감",
                   "리뷰 등록"]) or _relative_review_deadline(text))
    c["review_end_missing_reason"] = (
        "" if c.get("review_end")
        else _review_end_missing_reason(text))
    if not c.get("announce_at"):
        c["announce_at"] = extract_deadline(text, _ANNOUNCE_KEYWORDS)
    # 발표일 빈칸 사유 구분: 상세에 발표 문구 자체가 없는지,
    # 문구는 있는데 날짜 추출이 실패했는지 나눠 기록한다.
    c["announce_missing_reason"] = (
        "" if c.get("announce_at") else
        "발표일 추출 실패(상세에 발표 문구 있음)"
        if _ANNOUNCE_HINT_RE.search(text or "")
        else "발표일 미표시(상세에 없음)")
    c["contact"] = c.get("contact") or extract_contact_detail(text)
    c["guide"] = c.get("guide") or extract_guide_detail(text)
    c["keywords"] = c.get("keywords") or extract_keywords_detail(text)
    for _k, _v in sheet_fill_fields(
            text, c.get("name") or c.get("storeName", "")).items():
        c[_k] = c.get(_k) or _v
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
        or not it.get("address")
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
                "keywords": it.get("keywords", ""),
                "address": it.get("address", ""),
                "postingGuide": it.get("postingGuide", ""),
                "reservationCondition": it.get("reservationCondition", ""),
                "nearestStation": it.get("nearestStation", ""),
                "tmapUrl": it.get("tmapUrl", "")}
        enrich_card_from_detail(card, text)
        it["benefit"] = card["offer"] or it.get("benefit", "")
        it["possibleTime"] = card["experience_time"] or it.get("possibleTime", "")
        it["applyEndAt"] = card["apply_end"] or it.get("applyEndAt", "")
        it["reviewEndAt"] = card["review_end"] or it.get("reviewEndAt", "")
        it["announceAt"] = card.get("announce_at", "") or it.get("announceAt", "")
        it["contact"] = card["contact"] or it.get("contact", "")
        it["businessGuide"] = card["guide"] or it.get("businessGuide", "")
        it["keywords"] = card["keywords"] or it.get("keywords", "")
        it["address"] = card.get("address", "") or it.get("address", "")
        it["postingGuide"] = card.get("postingGuide", "") or it.get("postingGuide", "")
        it["reservationCondition"] = card.get("reservationCondition", "") or it.get("reservationCondition", "")
        it["nearestStation"] = card.get("nearestStation", "") or it.get("nearestStation", "")
        it["tmapUrl"] = card.get("tmapUrl", "") or it.get("tmapUrl", "")
        print(f"신청 상세 보완 id={it.get('campaignId')} "
              f"{str(it.get('storeName',''))[:30]} "
              f"제공={'있음' if it['benefit'] else '빈칸'} "
              f"리뷰마감={it['reviewEndAt'] or '빈칸'} "
              f"발표={it.get('announceAt') or '빈칸'}", flush=True)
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
                         "아직 신청", "신청한 내역이 없")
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


# 실제 신청 카드에만 있는 표식. 공개 캠페인 카드는 신청하기·
# 신청 n/모집 표기가 있고 이 표식이 없다.
APPLIED_CARD_MARKERS = ("신청완료", "신청 완료", "신청취소", "신청 취소",
                        "발표일", "선정완료", "선정 완료",
                        "미선정", "리뷰등록완료", "리뷰 등록완료",
                        "등록완료", "리뷰작성", "리뷰 작성",
                        "선정발표", "선정 발표", "체험하기", "신청중",
                        "체험완료", "체험 완료")


def applied_summary_counts(page):
    """마이페이지 상단 신청한/선정된/리뷰한 캠페인 건수.

    실제 신청 목록 화면(2026-12-21 사용자 화면: 신청 01·선정 00·
    리뷰 25)에만 있는 요약이다. 메인 페이지에는 없으므로 이 값이
    없으면 신청 목록으로 인정하지 않는다.
    """
    text = clean(page or "")
    out = {}
    for key, label in (("applied", r"신청(?:한|중)?\s*캠페인"),
                       ("selected", r"선정(?:된|완료)?\s*캠페인"),
                       ("reviewed", r"리뷰(?:한|등록)?\s*캠페인")):
        m = re.search(label + r"\s*[:：]?\s*(\d{1,4})", text)
        out[key] = int(m.group(1)) if m else None
    if out["applied"] is None or out["selected"] is None:
        # '신청 01 선정 00 리뷰 25' 쌍 표기(구분자·줄바꿈 포함).
        # 메인 공개 카드의 '신청 n/모집 m'과 섞이지 않게 신청 수
        # 바로 뒤에 선정 수가 붙은 쌍일 때만 본다.
        m = re.search(r"신청\s*[:：]?\s*(\d{1,4})\s*(?:건|개)?\s*[·|/]?"
                      r"\s*선정\s*[:：]?\s*(\d{1,4})", text)
        if m:
            if out["applied"] is None:
                out["applied"] = int(m.group(1))
            if out["selected"] is None:
                out["selected"] = int(m.group(2))
    return out


def parse_applied_cards(page):
    """신청 카드만 추출한다. 공개/추천 카드는 버린다."""
    cards = []
    for c in parse_cards(page, applied=True):
        text = c.get("text") or ""
        if not any(m in text for m in APPLIED_CARD_MARKERS):
            continue
        if "신청하기" in text and "신청완료" not in text \
                and "신청 완료" not in text:
            continue
        cards.append(c)
    return cards


def applied_status(text):
    """신청 카드 상태. 명시 표식만 인정하고 기본값으로 선정 추정 금지."""
    t = text or ""
    if "미선정" in t:
        return "미선정"
    # 이미지/사진 등록완료는 리뷰 등록완료가 아니다(2026-12-24 공통 점검).
    t_done = re.sub(r"(이미지|사진|썸네일)\s*등록\s*완료", " ", t)
    if "리뷰등록완료" in t_done or "리뷰 등록완료" in t_done \
            or "등록완료" in t_done:
        return "등록완료"
    # 선정 발표/대기/예정은 선정이 아니고, 선정대기는 신청중이다.
    t_sel = re.sub(r"선정\s*(발표|대기|예정|후보|시|후|자)", " ", t)
    if "선정완료" in t or "선정 완료" in t or "체험중" in t \
            or "선정" in t_sel:
        return "선정(체험중)"
    if "선정대기" in t or "선정 대기" in t or "발표대기" in t \
            or "접수완료" in t:
        return "신청중"
    if "신청취소" in t or "신청 취소" in t or "취소완료" in t:
        return "취소"
    # 신청자수 표기('30명 신청중')는 내 상태가 아니다(2026-12-24 공통 점검).
    t_pending = re.sub(r"[\d,]+\s*명\s*신청중|신청중\s*[\d,]+\s*명", " ", t)
    if "신청완료" in t or "신청 완료" in t or "신청중" in t_pending or "발표일" in t:
        # 발표일 표식은 신청 카드의 명시 근거다(기본값 추정이 아님).
        return "신청중"
    if "종료" in t:
        return "종료"
    return "상태 확인불가"


def applied_page_evidence(page, cards):
    """신청 목록 확정 근거: 건수 요약 + 추출 수 일치.

    '나의 캠페인' 같은 내비 문구는 로그인 메인에도 있어 근거로
    쓰지 않는다. 요약의 신청+선정 건수와 신청 표식이 있는 카드
    수가 정확히 일치할 때만 대조 완료다. 어긋나면 확인불가로
    분리해 가짜 신청 행이 시트에 들어가지 않게 한다.
    """
    counts = applied_summary_counts(page)
    if counts["applied"] is None or counts["selected"] is None:
        return False
    return len(cards) == counts["applied"] + counts["selected"]


def applied_has_blanks(items):
    return any(it.get("link") and (
        not it.get("benefit") or not it.get("reviewEndAt")
        or not it.get("announceAt")
        or not it.get("businessGuide") or not it.get("keywords")
        or not it.get("contact") or not it.get("possibleTime")
        or not it.get("address"))
        for it in items)




def candidate_ok(c, applied_ids, seen_ids):
    if c["campaignId"] in applied_ids or c["campaignId"] in seen_ids:
        return False
    if is_non_food(c["name"], c.get("offer", "")):
        return False
    head = c["text"][:400]
    if _type_excluded_text(head, EXCLUDE_TYPES) or _is_closed_text(head):
        return False
    if _candidate_deadline_passed(c):
        return False  # 신청 마감 경과(날짜/D+ 기준)
    if not region_ok(f"{c['region']} {c['name']}"):
        return False
    a, r = c["applicants"], c["recruit"]
    if is_easy_gem(f"{c['region']} {c['name']}", c.get("offer", ""), a, r):
        return True
    if not a or (not r and a < 300) or (r and a / r < 3 and a < 300):
        return False
    return True


def discover_applied_path(session, page):
    """마이페이지/신청 목록 링크를 페이지에서 찾아 후보로 둔다.

    외부 도메인·프로토콜 상대 주소(//evil/...)는 인증 쿠키가
    새지 않게 버리고, 신청하기 액션 링크(apply/숫자)는 방문하지
    않으며, &amp;를 풀고 중복을 제거한다.
    """
    # 앵커 텍스트가 신청내역/신청현황인 링크는 경로 이름과 무관하게
    # 후보로 둔다(경로 추측이 아니라 사이트가 건 링크). 확정은
    # 각 플랫폼의 근거 검사(표식·건수 일치)가 따로 한다.
    label_hrefs = set()
    for href, label in re.findall(
            r"<a\b[^>]*href\s*=\s*['\"]([^'\"]+)['\"][^>]*>(.*?)</a>",
            page or "", flags=re.I | re.S):
        text = clean(label)
        if any(k in text for k in ("신청내역", "신청 내역", "신청현황",
                                   "신청 현황", "내 캠페인", "나의 캠페인",
                                   "참여내역", "참여 내역", "신청한 캠페인")):
            label_hrefs.add(html.unescape(href).strip())
    found = []
    for href in re.findall(r"href\s*=\s*[\'\"]([^\'\"]+)[\'\"]", page or ""):
        href = html.unescape(href).strip()
        low = href.lower()
        if any(k in low for k in ("login", "logout", "sess_destroy", "partners", "partner", "advertiser", "business",
                                  "register", "javascript:")):
            continue
        if href not in label_hrefs and not any(
                k in low for k in ("mypage", "/my/", "/my?", "my_campaign",
                                   "mycampaign", "my_list", "application",
                                   "applied", "participate")):
            continue
        if re.search(r"apply[/_-]?\d|/apply/?($|\?)", low):
            continue
        if href.startswith("//"):
            continue
        if href.startswith("http"):
            if not _same_site_url(href):
                continue
            from urllib.parse import urlsplit
            parts = urlsplit(href)
            path = parts.path + (("?" + parts.query) if parts.query else "")
        elif href.startswith("/"):
            path = href
        else:
            path = "/" + href
        path = path.split("#")[0]
        if path and path not in found:
            found.append(path)
    return found[:4]


def metric_due(now):
    """PASS 등급은 매주 월요일 배정. 월요일 아침 회차와 강제 실행에서만 1회 조회."""
    if os.environ.get(FORCE_ENV_NAME, "").strip() == "1":
        return True
    return now.weekday() == 0 and now.hour < 12


def fetch_pass_metric(session, now):
    """디너패스 페이지 1회 조회로 등급·상위% 추출. 실패해도 후보 수집은 계속하되
    제한 신호면 fetch가 STOP을 세운다."""
    if STOP or not metric_due(now):
        return []
    page = fetch(session, BASE_URL + "/pass", "디너패스 등급", allow_404=True)
    if not page:
        print("디너패스 등급 확인 불가(페이지 없음/중단)", flush=True)
        return []
    text = clean(page)
    # 등급 안내표에는 모든 등급이 나열된다. 서로 다른 등급이 둘 이상이면
    # 내 등급이 아니므로 적지 않는다(로그인 안 된 화면의 Bronze 오기록).
    _grades = set(re.findall(r"\b(Bronze|Silver|Gold|Platinum)\b", text))
    grade_m = (re.search(r"\b(Bronze|Silver|Gold|Platinum)\b", text)
               if len(_grades) == 1 else None)
    local_m = re.search(r"로컬 키워드 노출[^%]{0,40}상위\s*([\d.]+)\s*%", text)
    overall_m = re.search(r"전체 블로그 기준\s*상위\s*([\d.]+)\s*%", text)
    if not (grade_m or local_m or overall_m):
        print("디너패스 등급 문구 미발견(로그인 상태·페이지 구조 확인 필요)", flush=True)
        return []
    item = {
        "platform": PLATFORM_NAME,
        "date": now.strftime("%Y-%m-%d"),
        "grade": grade_m.group(1) if grade_m else "",
        "localPercentile": float(local_m.group(1)) if local_m else "",
        "overallPercentile": float(overall_m.group(1)) if overall_m else "",
        "note": "PASS 등급 매주 월요일 배정",
        "checkedAt": now.strftime("%Y-%m-%dT%H:%M:%S+09:00"),
        "sourceUrl": BASE_URL + "/pass",
    }
    print(f"디너패스 지표: {item['grade']} 로컬 상위 {item['localPercentile']}% "
          f"전체 상위 {item['overallPercentile']}%", flush=True)
    return [item]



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
    global PARSE_STARTED_AT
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

    # 1단계: 내 신청 목록. /mypage 한 곳만 본다. 메인·추측 경로는
    # 공개 카드를 신청으로 오인하므로 시도하지 않는다.
    paths = list(APPLIED_PATH_CANDIDATES)
    print(f"신청 목록 경로: {paths}", flush=True)
    page = None
    applied_cards = []
    applied_checked = False
    applied_diag = []
    auth_suspected = False
    _probed_discovered = False
    _idx = 0
    while _idx < len(paths) and _idx < 6:
        path = paths[_idx]
        _idx += 1
        LAST_SET_COOKIE_NAMES.clear()
        page = fetch(session, urljoin(BASE_URL, path),
                     f"신청 목록({path})", allow_404=True)
        if STOP:
            break
        if page is None:
            applied_diag.append(f"{path} 응답없음/404")
            continue
        cards = parse_applied_cards(page) if page else []
        summary = applied_summary_counts(page) if page else {}
        # 다음 검증용 진단만 기록한다(추가 접속 없음, 확정 기준 불변):
        # 최종 경로·요약 건수·표식 카드 수·로그인 문구·HTML 길이.
        # 메인 리다이렉트+로그아웃 없음+요약 없음은 경로 문제가
        # 아니라 인증 미인식 서명으로 기록한다(쿠키 재복사 요구 없이
        # 기록만 남기고 후보 수집은 계속한다).
        from urllib.parse import urlsplit as _usplit
        _final = _usplit(LAST_FINAL_URL or "").path or "?"
        _text = clean(page)
        _logged_in = "로그아웃" in _text
        _signal = _login_required_signal(page)
        _main = _final in ("/", "/index.php", "/index.html", "/main")
        if _signal in ("js_login", "alert_login", "login_form") or (
                _main and not _logged_in
                and summary.get("applied") is None):
            auth_suspected = True
        # 쿠키 이름(값 제외)과 페이지가 건 신청내역 링크 경로는
        # 추가 접속 없이 기록만 한다. 쿠키 복사 대상 오류(분석
        # 쿠키만 있음)와 실제 신청 목록 경로를 다음 회차 기록만으로
        # 구분하기 위함이다.
        _discovered = discover_applied_path(session, page)
        # '로그인문구'는 실제로 로그아웃 유무였다(오표기 정정).
        # 메인 이동이 비로그인 렌더링인지(로그인링크 있음·마이페이지
        # 문구 없음) 로그인 상태인데 경로만 틀렸는지(로그아웃·
        # 마이페이지 있음)를 기록만으로 가른다. 응답이 새 세션
        # 쿠키를 발급했는지(응답쿠키)도 함께 남긴다.
        _login_link = bool(re.search(
            r'href\s*=\s*[\'"][^\'"]*login', page or "", re.I)) or \
            "로그인" in _text.replace("로그아웃", "")
        _session_names = [n for n in names if not n.strip().lower(
        ).startswith(_ANALYTICS_COOKIE_PREFIXES)]
        applied_diag.append(
            f"{path}→{_final} "
            f"이동={','.join(LAST_REDIRECT_CHAIN) or '없음'} "
            f"요약 신청={summary.get('applied')} "
            f"선정={summary.get('selected')} 리뷰={summary.get('reviewed')} "
            f"표식카드={len(cards)} "
            f"로그아웃={'있음' if _logged_in else '없음'} "
            f"로그인링크={'있음' if _login_link else '없음'} "
            f"마이페이지문구={'있음' if '마이페이지' in _text else '없음'} "
            f"신호={_signal or '-'} html={len(page)}자 "
            f"세션후보쿠키={','.join(_session_names[:6]) or '없음'}"
            f"(분석{len(names) - len(_session_names)}개) "
            f"응답쿠키={','.join(LAST_SET_COOKIE_NAMES[:6]) or '없음'} "
            f"발견링크={','.join(_discovered[:4]) or '없음'}")
        if applied_page_evidence(page, cards):
            print(f"신청 목록 확정: {path} (신청 {summary.get('applied')}건·"
                  f"선정 {summary.get('selected')}건·추출 {len(cards)}건 일치)",
                  flush=True)
            applied_cards = cards
            applied_checked = True
            break
        print(f"신청 목록 {path}: 건수 요약 {summary}와 추출 {len(cards)}건이 "
              "일치하지 않아 신청목록 확인불가로 분리합니다"
              "(신청 행을 만들지 않음).", flush=True)
        # 로그인 상태인데 /mypage가 신청 목록이 아니면, 페이지가 건
        # 신청내역 링크만 최대 2개 더 본다(추측 경로 금지·건수 일치
        # 게이트 유지). 미로그인 서명이면 추가 접속하지 않는다.
        if _logged_in and not _probed_discovered:
            _probed_discovered = True
            for _p in _discovered:
                if _p not in paths and len(paths) < 3:
                    paths.append(_p)
            if len(paths) > 1:
                print(f"로그인 상태 확인 -> 발견 링크 추가 확인: {paths[1:]}",
                      flush=True)
        page = None
    if STOP:
        print(f"{PLATFORM_NAME} 인증/접속 실패로 중단합니다. 재시도하지 않습니다.",
              flush=True)
        send_webhook(session, [], [], counts={"detailCalls": 0})
        return
    if not applied_checked:
        print("신청 목록 근거를 확인하지 못해 신청목록 확인불가로 "
              "후보 수집만 계속합니다(신청 0건으로 기록하지 않음).",
              flush=True)
        applied_cards = []
    if applied_checked:
        auth_suspected = False
    applied_ids = {c["campaignId"] for c in applied_cards if c["campaignId"]}
    print(f"신청 목록 카드 {len(applied_cards)}건 추출 "
          f"(대조 {'완료' if applied_checked else '불가'})", flush=True)

    applied_items = []
    removed_applied_ids = []
    status_counts = _new_applied_status_counts()
    unknown_diags = []
    for c in applied_cards:
        _st = applied_status(c["text"])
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
            "announceAt": c.get("announce_at") or extract_deadline(c["text"], _ANNOUNCE_KEYWORDS),
            "contact": extract_contact_detail(c["text"]),
            "link": c["link"],
            "campaignId": c["campaignId"],
            "businessGuide": extract_guide_detail(c["text"]),
            "keywords": extract_keywords_detail(c["text"]),
            "address": sheet_fill_fields(c["text"], c["name"])["address"],
            "postingGuide": sheet_fill_fields(c["text"], c["name"])["postingGuide"],
            "reservationCondition": sheet_fill_fields(c["text"], c["name"])["reservationCondition"],
            "nearestStation": sheet_fill_fields(c["text"], c["name"])["nearestStation"],
            "tmapUrl": sheet_fill_fields(c["text"], c["name"])["tmapUrl"],
            "applicants": a,
            "recruit": r,
            "competitionRatio": round(a / r, 1) if a is not None and r else "",
        })

    metric_items = fetch_pass_metric(session, now)

    # 2단계: 후보 수집 (검색 최대 4회)
    candidates = {}
    search_calls = 0
    search_cards_total = 0
    for label, path in SEARCH_URLS:
        if STOP or search_calls >= MAX_SEARCH_CALLS:
            break
        search_calls += 1
        page = fetch(session, urljoin(BASE_URL, path),
                     f"지역 검색({label})", allow_404=True)
        if STOP:
            break
        if not page:
            print(f"지역 검색 {label}: 응답 없음/404", flush=True)
            continue
        cards = parse_cards(page)
        search_cards_total += len(cards)
        kept = 0
        for c in cards:
            if candidate_ok(c, applied_ids, candidates):
                candidates[c["campaignId"]] = c
                kept += 1
        print(f"지역 검색 {label}: 카드 {len(cards)}건, "
              f"기준 통과 신규 {kept}건", flush=True)

    # 3단계: 보고 후보 상세 최대 8건 (제공·체험시간·마감 확인)
    # 보고에 오르는 후보(경쟁률 5:1 이상)를 우선 확인한다. 제공이
    # 비었거나 체험시간·마감이 없는 후보를 먼저, 그다음 경쟁률 순으로
    # 연다. 신청내역 빈칸 보완이 후보 슬롯을 먼저 가져가지 않는다.
    # (상세 상한 8건·간격 8초는 그대로, 추가 요청 없음)
    ordered = sorted(candidates.values(),
                     key=lambda c: -(c["applicants"] / c["recruit"]))
    ordered = cap_candidates(ordered)
    for c in ordered:
        c["offer"] = _drop_name_offer(c)
    # 추가 요청 없이 카드 텍스트에서 제공을 먼저 보완한다(상세 슬롯 절약).
    for c in ordered:
        if not clean_offer_value(c.get("offer", "")):
            c["offer"] = extract_offer_v2(c.get("text", ""),
                                          c.get("offer", ""))
    # 신청중인데 발표일이 빈 신청내역 행은 상세 슬롯 1건을 먼저
    # 예약한다(스킬: 신청중 발표일 빈 행 우선 보완). 후보 상세가
    # 상한을 전부 가져가면 enrich_applied_items가 매 회차 0슬롯이라
    # 발표일이 영원히 빈칸으로 남는다(2026-12-24 진단). 총 상한
    # MAX_DETAIL_CALLS와 간격·실패 시 중단 규칙은 그대로다.
    _announce_reserve = 1 if any(
        it.get("link") and str(it.get("status", "")) == "신청중"
        and not it.get("announceAt") for it in applied_items) else 0
    # 상세 배분은 다른 파서와 같은 _main_detail_priority(마감 임박
    # 우선 + 빈칸 점수)로 한다(기존 _detail_order는 마감 임박을
    # 보지 않아 양문숯불갈비처럼 마감 지난 후보 확인이 늦었다).
    # 알짜를 먼저, 회차마다 다른 후보를 열어 빈칸을 차례로 채운다
    # (시트는 빈 값으로 기존 값을 지우지 않는다).
    _slots = MAX_DETAIL_CALLS - _announce_reserve
    _turn = now.date().toordinal() * 2 + (0 if now.hour < 12 else 1)
    _prior = sorted(ordered, key=_main_detail_priority)
    _known = known_details(WEBHOOK_URL, PLATFORM_NAME)
    if _known:
        detail_order = order_unknown(
            [c for c in _prior if c.get("_gem")],
            [c for c in _prior if not c.get("_gem")], _known,
            lambda c: offer_amount(c.get("offer")),
            lambda c: c["campaignId"])[:_slots]
    else:
        detail_order = rotate(gem_first(_prior), _slots, _turn)[:_slots]
    detail_calls = 0
    candidate_detail_calls = 0
    for c in detail_order:
        if detail_calls >= MAX_DETAIL_CALLS or STOP:
            break
        detail_calls += 1
        candidate_detail_calls += 1
        detail = fetch(session, c["link"], "상세", allow_404=True) or ""
        if STOP:
            break
        text = clean(detail)
        _mark_detail_result(c, text)
        enrich_card_from_detail(c, text)
        c["offer"] = _drop_name_offer(c)
        if not c.get("apply_end"):
            c["apply_end"] = extract_dday_deadline(text)
        print(f"상세 확인 id={c['campaignId']} {c['name'][:30]} "
              f"신청 {c['applicants']}명·모집 {c['recruit']}명 "
              f"{c['applicants'] / c['recruit']:.1f}대1 "
              f"제공={c.get('offer') or '미확인'} "
              f"체험시간={c.get('experience_time') or '미확인'} "
              f"신청마감={c.get('apply_end') or '미확인'}", flush=True)

    print(f"{PLATFORM_NAME} 후보 {len(ordered)}건 (검색 {search_calls}회, "
          f"상세조회 {detail_calls}회), 신청내역 반영 {len(applied_items)}건",
          flush=True)
    for c in ordered:
        if not c.get("apply_end"):
            c["apply_end"] = (extract_deadline(
                c["text"], ["신청 마감", "모집 마감", "마감"])
                or extract_dday_deadline(c["text"]))
        if not c.get("review_end"):
            c["review_end"] = (extract_deadline(
                c["text"], ["리뷰 마감", "후기 마감"])
                or _relative_review_deadline(c["text"]))
        if c.get("review_end"):
            c["review_end_missing_reason"] = ""
        elif not c.get("review_end_missing_reason"):
            # 상세를 연 후보는 enrich가 미표시/추출 실패를 이미
            # 구분했다. 남은 건 상세 상한으로 못 연 후보뿐이다.
            c["review_end_missing_reason"] = (
                "리뷰마감 미확인(상세 미조회·상한)")
        if not c.get("announce_at"):
            # 상세 상한으로 못 연 후보도 카드 텍스트의 발표일은 뽑는다
            # (신청/리뷰 마감 카드 폴백과 같은 자리, 추가 요청 없음).
            c["announce_at"] = extract_deadline(
                c["text"], _ANNOUNCE_KEYWORDS)
            if c["announce_at"]:
                c["announce_missing_reason"] = ""
        if not c.get("experience_time"):
            c["experience_time"] = extract_experience_time(c["text"])
    # 남은 상세 슬롯(상한 내)으로 신청내역 빈칸 보완: 선정 우선·날짜 로테이션.
    if not STOP:
        detail_calls = enrich_applied_items(
            session, applied_items, detail_calls, fetch, clean,
            MAX_DETAIL_CALLS)
    # 상세 enrich 뒤 신청 마감 경과 재검사(날짜/D+ 기준, 미확인 포함)
    _passed = [c for c in ordered if _candidate_deadline_passed(c)]
    if _passed:
        print(f"신청 마감 경과 후보 {len(_passed)}건 제외(상세·카드 날짜 기준)", flush=True)
    ordered = [c for c in ordered if c not in _passed]

    candidate_items = [
        candidate_item(c, possible_time=c.get("experience_time", ""),
                       apply_end=c.get("apply_end", ""),
                       review_end=c.get("review_end", ""),
                       applied_checked=applied_checked)
        for c in ordered]
    _rev_reasons = [c.get("review_end_missing_reason", "")
                    for c in ordered if not c.get("review_end")]
    _rev_absent = sum(1 for r in _rev_reasons if "미표시" in r)
    _rev_extract_fail = sum(1 for r in _rev_reasons if "추출 실패" in r)
    _rev_no_detail = sum(1 for r in _rev_reasons if "상세 미조회" in r)
    _rev_summary = (
        f"후보 리뷰마감 빈칸 {len(_rev_reasons)}/{len(ordered)}건"
        f"(미표시 {_rev_absent}·추출실패 {_rev_extract_fail}"
        f"·상세미조회 {_rev_no_detail})")
    _ann_reasons = [c.get("announce_missing_reason", "")
                    for c in ordered if not c.get("announce_at")]
    _rev_summary += (
        f" / 후보 발표일 빈칸 {len(_ann_reasons)}/{len(ordered)}건"
        f"(미표시 {sum(1 for r in _ann_reasons if '미표시' in r)}"
        f"·추출실패 {sum(1 for r in _ann_reasons if '추출 실패' in r)}"
        f"·상세미조회 {sum(1 for r in _ann_reasons if not r)})")
    send_webhook(session, applied_items, candidate_items,
                 removed_applied_ids=removed_applied_ids,
                 applied_checked=applied_checked,
                 metric_items=metric_items,
                 status=None if applied_checked else "not_found",
                 reason=((_applied_status_reason(status_counts, applied_items,
                                                 unknown_diags)
                          + " / " + _rev_summary)
                         if applied_checked else
                         (("쿠키 복사 대상 오류 추정"
                           "(분석 쿠키만 있음·세션 쿠키 없음) / "
                           if _analytics_only_cookie(names) else
                           "인증 미인식 추정(메인 이동·로그아웃 없음) / ")
                          if auth_suspected else "")
                         + f"후보 제공 빈칸 "
                           f"{sum(1 for c in ordered if not clean_offer_value(c.get('offer', '')))}/{len(ordered)}건"
                         + " / " + _rev_summary
                         + " / 신청 목록 확인 불가: "
                         + "; ".join(applied_diag)),
                 counts={"detailCalls": detail_calls,
                         "authSuspected": 1 if auth_suspected else 0,
                         "appliedChecked": 1 if applied_checked else 0,
                         "removed": len(removed_applied_ids),
                         **_applied_status_count_fields(status_counts),
                         "candidateDetailCalls": candidate_detail_calls,
                         "offerMissing": sum(
                             1 for c in ordered
                             if not clean_offer_value(c.get("offer", ""))),
                         "reviewEndMissing": len(_rev_reasons),
                         "reviewEndMissingAbsent": _rev_absent,
                         "reviewEndMissingExtractFail": _rev_extract_fail,
                         "reviewEndMissingNoDetail": _rev_no_detail,
                         "searchCalls": search_calls,
                         "searchCards": search_cards_total})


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
