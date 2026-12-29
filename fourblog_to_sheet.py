#!/usr/bin/env python3
"""포블로그(4blog.net) 인증 파싱 -> 체험단 시트 웹훅 전송.

사용자가 로그인 후 복사한 Cookie 값을 저장소 비밀값 FOURBLOG_AUTH로 받아
Cookie 헤더로만 사용한다. 값은 코드·로그에 남기지 않는다.

동작:
- 내 신청 목록(https://4blog.net/user/campaigns/req/, 2026-12-19 PC 크롬
  확인: 신청캠페인 51건·진행중 1건)을 가져와 신청내역 시트에 반영한다
  (payload appliedItems, 기존 파서들과 동일). 마이페이지
  https://4blog.net/user/campaigns/, 키워드 검색 https://4blog.net/?search=검색어.
  로그인 페이지로 이동하면 인증 만료로 보고 즉시 중단한다.
- 지역 목록 최대 4회(인천/부천·강서/목동/양천·구로/영등포·경기북부),
  상세는 신규 후보만 최대 8건, 요청 간격 최소 8초.
  목록 카드에는 신청자수가 없어 상세에서 신청/모집 인원을 확인한 뒤
  경쟁률 5:1 이상 또는 신청 300명 이상인 방문형 블로그 캠페인만 후보로 남긴다.
  이미 신청한 캠페인은 후보에서 제외한다.
- 실행 창: 평일 06:30·15:30 / 주말 09:30·16:30 KST부터 45분.
  수동 검증은 FOURBLOG_FORCE_RUN=1. 후보는 candidateItems, 실행 상태는
  parseStatus로 웹훅에 실어 보낸다(중단 회차 포함).
- 인증 만료·실패·제한 신호 시 그 회차 중단, 재시도 없음.
- 403 쿨다운(2026-12-24 사용자 승인): 파서는 시트를 직접 읽을 수
  없어, 포블로그 접속 전에 웹훅에 stateQuery를 보내 '조회 기록'의
  최근 포블로그 행으로 판정한 쿨다운 결정을 받아온다. 본문분류
  진단(34129f4) 이후 403이 처음이면 다음 1회차 접속 없이 건너뛰고
  그다음 회차 1회 확인한다. 확인에서도 403이면(연속 2회 징조)
  제외 검토 대상으로 기록하고 3회차 건너뛴 뒤 1회 확인, 그래도
  403이면(연속 3회 이상) 7회차 건너뛴 뒤 1회 확인을 반복한다.
  확인에서 정상 응답이면 쿨다운이 풀려 다음 회차부터 정상 복귀한다.
  건너뛴 회차는 parseStatus status=cooldown_skip으로 조회 기록에
  남긴다. 수동 강제 실행(FOURBLOG_FORCE_RUN=1)은 쿨다운을 건너뛰고
  1회 확인한다(사용자 검증용). 웹훅이 아직 쿨다운 판정을 모르면
  (앱스크립트 미재배포) 결정 없음으로 보고 이번 회차 1회만 확인하며
  그 사실을 로그와 중단 사유에 남긴다.
"""
import html
import json as _json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin

import requests

from candidate_filter_common import is_easy_gem

BASE_URL = "https://4blog.net"
WEBHOOK_URL = os.environ.get("APPS_SCRIPT_WEBHOOK_URL", "").strip()
AUTH_RAW = os.environ.get("FOURBLOG_AUTH", "").strip()

# 실행 창(2026-12-20 재설계): 평일 06:30, 15:30 / 주말 09:30, 16:30 KST부터 45분
SCHEDULE_WEEKDAY_KST = ((6, 30), (15, 30))
SCHEDULE_WEEKEND_KST = ((9, 30), (16, 30))
SCHEDULE_WINDOW_MINUTES = 45
MAX_DETAIL_CALLS = 8
REQUEST_DELAY = 8.0  # 서버 지연 배려: 요청 간격 여유 있게

# 내 신청 목록 경로 후보 (마이페이지 > 내 캠페인 > 참여중 캠페인)
APPLIED_PATH_CANDIDATES = [
    "/user/campaigns/req/",   # 신청캠페인 (실주소 확인)
    "/user/campaigns/",       # 마이페이지 (폴백)
]
APPLIED_PAGE_MARKERS = ["신청캠페인", "진행중", "내 캠페인", "참여중",
                        "신청한 캠페인", "신청 내역", "마이페이지"]

# 지역 목록 최대 4회: 블로그 채널만
REGION_LISTS = [
    ("인천/부천", "/list/blog/local/icnb"),
    ("강서/목동/양천", "/list/blog/local/sseoul/gsmd"),
    ("구로/영등포", "/list/blog/local/sseoul/sdgr"),
    ("경기북부(김포·고양)", "/list/blog/local/ggbb"),
]

INCLUDE_TOKENS = ["인천", "부천", "김포", "고양", "일산", "강서", "마곡",
                  "화곡", "발산", "영등포", "여의도", "문래"]
EXCLUDE_TOKENS = ["연수", "송도", "강화", "미추홀", "남동", "영종", "검단",
                  "원미", "종로", "용산", "천호", "광진", "성북", "동작",
                  "서초", "강남구", "은평", "구로", "광명", "파주",
                  "의정부", "양주", "시흥", "양천", "목동"]
EXCLUDE_TYPES = ["배송", "재택", "기자단", "릴스", "클립", "인스타", "유튜브"]
INCLUDE_TOKENS += ["등촌", "가양", "방화", "우장산", "까치산", "신길", "당산", "양평동", "부평", "계양", "청라", "검암", "가정동", "석남", "송내", "소사", "범박", "옥길", "역곡", "원종", "고강", "구래", "풍무", "사우", "걸포", "운양", "화정", "마두", "정발산", "주엽", "행신", "원흥", "삼송", "덕양"]
EXCLUDE_TOKENS += ["주안", "용현", "학익", "구월", "간석", "만수", "동춘", "옥련", "운서", "당하", "논현", "상동", "중동", "춘의", "심곡", "도당", "약대"]
EXCLUDE_TYPES += ["숏폼", "틱톡", "쇼츠", "스레드", "페이스북"]
RESTRICTION_PHRASES = ["비정상적인 접근", "자동입력 방지", "보안문자",
                       "captcha", "Too Many Requests"]

STOP = False
LAST_REQUEST_AT = 0.0
LAST_FINAL_URL = ""
LAST_APPLIED_DIAG = ""
LAST_REDIRECT_CHAIN = []  # 최근 fetch 이동 단계(상태:경로만)
LAST_SET_COOKIE_NAMES = []  # 최근 응답 Set-Cookie 이름만(값 금지)

PLATFORM_NAME = "포블로그"
PARSE_STARTED_AT = ""
STOP_KIND = ""
STOP_REASON = ""
# 쿨다운 상태 조회 결과: 지금까지의 연속 403(본문분류 진단 이후)
# 횟수와 판정 출처. 이번 회차 확인이 또 403이면 streak+1이 된다.
COOLDOWN_STREAK = 0
COOLDOWN_STATE_KNOWN = False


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


def _raw_status_attr_tokens(inner, limit=6):
    """카드 원본 HTML의 상태 관련 속성 토큰(data-*/class/aria-label).

    텍스트 배지가 없어 상태 확인불가가 된 카드도 다음 파싱에서
    매핑할 수 있게 원본 표식 후보를 진단으로 남기기 위함이다.
    값은 짧게 자르고 상태 관련 키워드가 있는 것만 모은다.
    """
    out = []

    def add(tok):
        tok = re.sub(r"\s+", " ", str(tok or "")).strip(" \"'<>")[:40]
        if tok and tok not in out and len(out) < limit:
            out.append(tok)

    for m in re.finditer(
            r"(data-[\w-]*(?:status|state|apply|select)[\w-]*)"
            r"\s*=\s*[\"']([^\"']{1,40})[\"']", inner or "", re.I):
        add(f"{m.group(1).lower()}={m.group(2)}")
    for m in re.finditer(r"class\s*=\s*[\"']([^\"']{1,200})[\"']",
                         inner or "", re.I):
        for tok in m.group(1).split():
            if re.search(r"status|state|badge|apply|applied|select|"
                         r"pending|waiting|wait|review|complete|done|"
                         r"finish|cancel|reject", tok, re.I):
                add("class:" + tok)
    for m in re.finditer(
            r"(?:aria-label|alt)\s*=\s*[\"']([^\"']{1,40})[\"']",
            inner or "", re.I):
        if re.search(r"신청|선정|대기|심사|검토|발표|진행|참여|체험|"
                     r"등록|완료|종료|취소|당첨|접수|결과|승인|반려|"
                     r"탈락|리뷰", m.group(1)):
            add("attr:" + m.group(1))
    return out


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
        return (1 if _explicit_status(c.get("statusPrefixText") or "")
                or _explicit_status(c.get("text") or "") else 0,
                1 if c.get("applicants") is not None else 0,
                len(c.get("name") or ""), len(c.get("offer") or ""))
    keep, other = (new, old) if score(new) > score(old) else (old, new)
    for k, v in other.items():
        if not keep.get(k) and v:
            keep[k] = v
    _attr = list(dict.fromkeys(
        (keep.get("statusAttrTokens") or [])
        + (other.get("statusAttrTokens") or [])))[:6]
    if _attr:
        keep["statusAttrTokens"] = _attr
    if other.get("text") and other["text"] not in (keep.get("text") or ""):
        # 상태 배지/신청자수가 한쪽에만 있을 수 있어 텍스트를 합친다.
        keep["text"] = ((keep.get("text") or "") + "\n"
                        + other["text"])[:6000]
    return keep



def cooldown_skip_rounds(streak):
    """연속 403 징조 횟수별 쿨다운 스킵 회차 수.

    1회: 다음 1회차 스킵 후 1회 확인(기존 규칙).
    2회: 제외 검토 대상, 3회차 스킵 후 1회 확인.
    3회 이상: 제외 검토 대상, 7회차 스킵 후 1회 확인 반복.
    웹훅(apps_script_parser_webhook.gs)의 같은 규칙과 맞춘다.
    """
    streak = int(streak or 0)
    if streak <= 1:
        return 1
    if streak == 2:
        return 3
    return 7


_COOLDOWN_MARKER_RE = re.compile(
    r"FOURBLOG_COOLDOWN:(run|skip)"
    r"(?::streak=(\d+))?(?::skip=(\d+)/(\d+))?")


def parse_cooldown_decision(payload):
    """웹훅 응답에서 쿨다운 결정을 뽑는다(없으면 None).

    앱스크립트 doPost가 parserResult 필드를 골라 복사하는 구조라
    결정은 metricChanges 문자열 마커와 cooldownDecision 객체 두
    곳에 실려 온다. 응답 JSON 전체를 문자열로 훑어 마커를 찾으면
    어느 쪽이 복사돼도 판정할 수 있다.
    """
    if payload is None:
        return None
    text = payload if isinstance(payload, str) else _json.dumps(
        payload, ensure_ascii=False)
    m = _COOLDOWN_MARKER_RE.search(text)
    if not m:
        return None
    return {
        "action": m.group(1),
        "streak": int(m.group(2) or 0),
        "skipIndex": int(m.group(3) or 0),
        "skipTotal": int(m.group(4) or 0),
    }


def query_cooldown_decision():
    """포블로그 접속 전에 웹훅으로 쿨다운 결정을 조회한다.

    시트 '조회 기록'은 웹훅(앱스크립트)만 읽을 수 있어 stateQuery
    payload를 보내고 결정 마커를 받아온다. 조회 자체는 포블로그
    접속이 아니며 조회 기록 행도 만들지 않는다. 실패·미반영이면
    None을 돌려 이번 회차 1회 확인으로 진행한다(기존 동작 유지).
    """
    if not WEBHOOK_URL.lower().startswith("https://"):
        return None
    try:
        res = requests.post(
            WEBHOOK_URL,
            json={"stateQuery": {"platform": PLATFORM_NAME,
                                 "kind": "cooldown403"}},
            timeout=30)
        res.raise_for_status()
        return parse_cooldown_decision(res.text)
    except Exception as exc:
        print(f"쿨다운 상태 조회 실패({type(exc).__name__}) -> "
              "이번 회차 1회 확인으로 진행", flush=True)
        return None


def cooldown_gate():
    """쿨다운 스킵 회차면 기록을 남기고 True, 확인 회차면 False.

    강제 실행은 사용자 검증이므로 쿨다운을 건너뛰고 확인한다.
    """
    global COOLDOWN_STREAK, COOLDOWN_STATE_KNOWN
    COOLDOWN_STREAK, COOLDOWN_STATE_KNOWN = 0, False
    if os.environ.get("FOURBLOG_FORCE_RUN", "").strip() == "1":
        print("강제 실행 -> 쿨다운 건너뛰고 1회 확인", flush=True)
        return False
    decision = query_cooldown_decision()
    if decision is None:
        print("쿨다운 결정 없음(웹훅 미반영 추정) -> 이번 회차 "
              "1회 확인(본문분류 진단)", flush=True)
        return False
    COOLDOWN_STATE_KNOWN = True
    COOLDOWN_STREAK = decision["streak"]
    if decision["action"] != "skip":
        if COOLDOWN_STREAK:
            print(f"쿨다운 후 1회 확인 회차(연속 403 "
                  f"{COOLDOWN_STREAK}회, 정상 응답이면 쿨다운 해제)",
                  flush=True)
        return False
    skip_index = decision["skipIndex"] or 1
    skip_total = decision["skipTotal"] or cooldown_skip_rounds(
        COOLDOWN_STREAK)
    remaining = max(0, skip_total - skip_index)
    reason = (
        f"포블로그 403 쿨다운 스킵 {skip_index}/{skip_total}회차"
        f"(연속 403 {COOLDOWN_STREAK}회"
        + (", 제외 검토 대상" if COOLDOWN_STREAK >= 2 else "")
        + f", 포블로그 접속 없음, 다음 확인까지 "
          f"{remaining + 1}회차 뒤 1회 확인)")
    print(reason, flush=True)
    send_webhook(requests.Session(), [], [],
                 status="cooldown_skip", reason=reason,
                 counts={"detailCalls": 0,
                         "cooldownStreak": COOLDOWN_STREAK,
                         "cooldownSkipIndex": skip_index,
                         "cooldownSkipTotal": skip_total,
                         "appliedChecked": 0})
    return True


def mark_stop(kind, reason):
    """첫 중단 사유만 parseStatus용으로 남긴다(비밀값 금지)."""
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


def parse_status_payload(status=None, reason="", counts=None):
    # 캡차·타임아웃·인증 만료 중단은 not_found로 덮지 않는다.
    if STOP_KIND in ("restricted", "timeout", "auth_expired", "error") \
            and status in (None, "not_found"):
        status = STOP_KIND
        reason = STOP_REASON or reason
    if status is None:
        status = STOP_KIND or ("stopped" if STOP else "ok")
    _reason = reason or STOP_REASON
    if status in ("restricted", "timeout") and "쿨다운" not in _reason:
        # 403·타임아웃은 재시도하지 않는다. 쿨다운 규칙(다음 회차
        # 스킵 후 1회 확인, 연속 징조 시 스킵 연장·제외 검토)을
        # 조회 기록만 봐도 알 수 있게 사유에 남긴다.
        if COOLDOWN_STATE_KNOWN:
            _streak = COOLDOWN_STREAK + 1
            _skip = cooldown_skip_rounds(_streak)
            _review = ", 제외 검토 대상" if _streak >= 2 else ""
            _reason = (f"{_reason} (재시도 없음, 연속 징조 {_streak}회"
                       f"{_review}, 다음 {_skip}회차 쿨다운 스킵 후 "
                       f"그다음 회차 1회 확인)")
        else:
            # 웹훅 미재배포·강제 실행이라 연속 횟수를 단정하지 않는다.
            _reason = (f"{_reason} (재시도 없음, 쿨다운 상태 미확인"
                       f"(웹훅 미반영 또는 강제 실행), 다음 회차 "
                       f"쿨다운 판정 후 스킵/1회 확인)")
    return {
        "platform": PLATFORM_NAME,
        "status": status,
        "reason": _reason[:300],
        "startedAt": PARSE_STARTED_AT,
        "slot": _scheduled_slot_label(PARSE_STARTED_AT or None),
        "finishedAt": kst_now().strftime("%Y-%m-%dT%H:%M:%S+09:00"),
        "forced": os.environ.get("FOURBLOG_FORCE_RUN", "").strip() == "1",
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
                 reason="", counts=None, items=None, removed_applied_ids=None, applied_checked=False):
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
        "metricItems": metric_items or [],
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
        "timeConfirmed": bool(possible_time),
        "appliedChecked": applied_checked,
        "appliedCheckReason": ("" if applied_checked
                               else "경로 확인 불가"),
        "source": "parser",
        "checkedAt": kst_now().strftime("%Y-%m-%dT%H:%M:%S+09:00"),
    }



def kst_now():
    return datetime.now(timezone(timedelta(hours=9)))


def schedule_allowed(now):
    if os.environ.get("FOURBLOG_FORCE_RUN", "").strip() == "1":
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
    txt = re.sub(r"</p>|</div>|</li>|</tr>", "\n", txt, flags=re.I)
    txt = re.sub(r"<[^>]+>", " ", txt)
    txt = html.unescape(txt).replace("\u00a0", " ").replace(
        "\u3000", " ").replace("\u200b", "").replace("\ufeff", "")
    lines = [re.sub(r"[ \t]+", " ", l).strip() for l in txt.splitlines()]
    return "\n".join(l for l in lines if l).strip()


def is_login_page(final_url, text):
    if _is_login_url(final_url):
        return True
    return bool(re.search(r"type\s*=\s*[\'\"]password[\'\"]", text or "")) \
        and "로그아웃" not in (text or "")


def stop_timeout(label, exc):
    mark_stop("timeout", f"{label} 요청 타임아웃({type(exc).__name__}) 재시도 없이 중단")
    print(f"{label} 요청 타임아웃({type(exc).__name__}) 재시도 없이 중단 "
          "-> 서버 지연으로 이번 회차 중단", flush=True)


def stop_fail(label, exc):
    mark_stop("error", f"{label} 요청 실패({type(exc).__name__})")
    print(f"{label} 요청 실패({type(exc).__name__}) -> 중단", flush=True)


def _http_error_diag(res):
    """HTTP 오류 응답 분류(추가 접속 없음, 본문 원문·헤더 값 미기록).

    403이 챌린지인지, 제한 문구인지, 로그인 폼인지, 일반 오류
    페이지인지 기록만으로 가른다. cf-ray/retry-after는 유무만.
    """
    body = getattr(res, "text", "") or ""
    low = body.lower()
    if _captcha_is_challenge(body):
        kind = "챌린지"
    elif any(p.lower() in low for p in RESTRICTION_PHRASES):
        kind = "제한문구"
    elif 'type="password"' in low or "type='password'" in low:
        kind = "로그인폼"
    elif not body.strip():
        kind = "빈본문"
    else:
        kind = "일반오류페이지"
    headers = getattr(res, "headers", {}) or {}
    title_m = re.search(r"<title[^>]*>(.*?)</title>", body, re.I | re.S)
    title = clean(title_m.group(1)).lower() if title_m else ""
    title_kw = [k for k in ("403", "forbidden", "just a moment",
                            "attention required", "접근", "차단")
                if k in title]
    return (f"본문분류={kind} html={len(body)}자 "
            f"cf-ray={'있음' if headers.get('cf-ray') else '없음'} "
            f"retry-after={'있음' if headers.get('retry-after') else '없음'} "
            f"제목키워드={','.join(title_kw) or '없음'}")


def fetch(session, url, label, allow_404=False):
    """실패·인증 만료 시 STOP을 세우고 빈 문자열 반환. 재시도 없음.
    allow_404면 404에서 STOP 없이 None 반환(경로 후보 탐색용)."""
    global STOP, LAST_REQUEST_AT, LAST_FINAL_URL
    if STOP:
        print("이전 실패로 이번 회차 포블로그 요청을 중단합니다.", flush=True)
        return ""
    if not _same_site_url(url):
        print(f"{label} 외부 주소라 접속하지 않습니다(인증 헤더 보호).", flush=True)
        return ""
    wait = min(REQUEST_DELAY,
               REQUEST_DELAY - (time.time() - LAST_REQUEST_AT))
    if LAST_REQUEST_AT and wait > 0:
        time.sleep(wait)
    # 연결 15초·응답 90초로 넉넉히 기다린다. 타임아웃이면 충분히
    # 쉰 뒤 같은 회차에서 1회만 다시 시도하고, 그래도 안 되면 중단.
    # 429·제한·캡차는 아래 상태/문구 검사에서 즉시 중단(재시도 없음).
    res = None
    try:
        res = session.get(url, timeout=(15, 90), allow_redirects=False)
    except requests.Timeout as exc:
        stop_timeout(label, exc)
        return ""
    except Exception as exc:
        stop_fail(label, exc)
        return ""
    LAST_REQUEST_AT = time.time()
    res = _follow_redirects(session, res, url, label)
    if res is None:
        return ""
    _fix_encoding(res)
    LAST_FINAL_URL = res.url or ""
    if res.status_code in (404, 410) and allow_404:
        print(f"{label} HTTP 404 -> 다음 경로 후보로", flush=True)
        return None
    if res.status_code != 200:
        _diag = _http_error_diag(res)
        mark_stop("restricted" if res.status_code in (403, 429) else "auth_expired" if res.status_code == 401 else "error",
                  f"{label} HTTP {res.status_code} {_diag}")
        print(f"{label} HTTP {res.status_code} {_diag} -> 중단, 재시도 없음", flush=True)
        return ""
    _fix_encoding(res)
    if is_login_page(res.url or "", res.text):
        mark_stop("auth_expired", f"{label} 로그인 페이지로 이동 -> 인증 만료 추정 "
                  f"최종={(res.url or '').split('?')[0][-80:]}")
        print(f"{label} 로그인 페이지로 이동 -> 인증 만료 추정, 중단. "
              "FOURBLOG_AUTH 값을 갱신해 주세요.", flush=True)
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
            print(f"{label} 제한/캡차 문구('{phrase}') -> 중단, 재시도 없음", flush=True)
            return ""
    return res.text



def _card_status_prefix(page, start):
    """카드 링크 앞 상태 배지 구간(2026-12-22 가보자7·링블5·포블로그13).

    신청 목록 배지는 상세 링크 앞 형제 요소에 있는 경우가 많은데
    기존 parse_cards는 링크 위치부터만 잘라 배지를 버렸다(문서에는
    '링크 앞 600자 포함'이라고 적혀 있었음). 이전 카드의 배지를
    가져오지 않도록 직전 카드 경계(</li>·</tr>·</article>) 뒤부터,
    경계가 없으면 링크 앞 300자만 본다. 이 구간은 상태 판정과
    진단 토큰에만 쓰고 업체명·제공 추출에는 섞지 않는다.
    """
    window = page[max(0, start - 800):start]
    cut = 0
    for m in re.finditer(r"</(?:li|tr|article)>", window, re.I):
        cut = m.end()
    if not cut:
        window = window[-300:]
    else:
        window = window[cut:]
    # 링크 매칭은 <a ... href= 중간에서 시작하므로 끝에 남는 미완성
    # 태그 조각(<a 등)이 배지 줄 끝에 붙어 판정을 막지 않게 자른다.
    return re.sub(r"<[^>]*$", "", window)

def parse_cards(page):
    """캠페인 상세 링크(/campaign/<id>/) 기준 카드 추출. 같은 id는 첫 카드만.

    신청 목록 상태 배지는 링크 밖 형제 요소에 있을 수 있어
    (2026-12-21 상태 확인불가 20건) 링크 안쪽만 보지 않고 다음
    캠페인 링크 전까지를 카드로 본다. 업체명·제공·날짜는 첫
    등장 기준이라 뒤쪽 배지·버튼이 섞여도 그대로다.
    """
    matches = list(re.finditer(
        r'''href\s*=\s*["']((?:https?://4blog\.net)?/campaign/(\d+)/?)["']''',
        page))
    out, seen = [], set()
    for i, m in enumerate(matches):
        cid = m.group(2)
        if cid in seen:
            continue
        seen.add(cid)
        end = m.start() + 6000
        for nxt in matches[i + 1:]:
            if nxt.group(2) != cid:
                end = nxt.start()
                break
        inner = page[m.start():min(end, m.start() + 6000)]
        out.append(card_dict(
            cid, urljoin(BASE_URL, html.unescape(m.group(1))), inner,
            _card_status_prefix(page, m.start())))
    return out


def card_dict(cid, link, inner, prefix=""):
    inner = re.sub(r"^href\s*=\s*['\"][^'\"]*['\"]>", "", inner)
    text = clean(inner)
    name_m = re.search(r"(\[[^\]]+\]\s*[^\n]{1,60})", text)
    name = name_m.group(1).strip() if name_m else (text.splitlines()[0] if text else "")
    region_m = re.match(r"\[([^\]]+)\]", name)
    cnt = re.search(r"신청\s*([\d,]+)\s*/\s*([\d,]+)\s*명", text)
    recruit_m = re.search(r"모집\s*([\d,]+)\s*명", text)
    dates = re.search(r"모집\s*(\d{1,2})\.(\d{1,2})\s*~\s*(\d{1,2})\.(\d{1,2})"
                      r"(?:\s*·\s*리뷰\s*(\d{1,2})\.(\d{1,2})\s*~\s*(\d{1,2})\.(\d{1,2}))?",
                      text)
    offer = ""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if name and name in line and i + 1 < len(lines):
            offer = lines[i + 1]
            break
    return {
        "campaignId": cid,
        "link": link if link.endswith("/") else link + "/",
        "region": region_m.group(1) if region_m else "",
        "name": name,
        "offer": offer,
        "applicants": int(cnt.group(1).replace(",", "")) if cnt else None,
        "recruit": (int(cnt.group(2).replace(",", "")) if cnt
                    else int(recruit_m.group(1).replace(",", "")) if recruit_m else None),
        "applyEndAt": f"{int(dates.group(3))}/{int(dates.group(4))}" if dates else "",
        "reviewEndAt": (f"{int(dates.group(7))}/{int(dates.group(8))}"
                        if dates and dates.group(7) else ""),
        "text": text,
        "statusPrefixText": clean(prefix),
        "statusAttrTokens": list(dict.fromkeys(
            _raw_status_attr_tokens(prefix)
            + _raw_status_attr_tokens(inner))),
    }


def region_ok(text):
    # 부산 강서구처럼 비수도권 동명 지역을 서울 강서로 오인하지 않는다.
    if re.search(r"부산|대구|광주|대전|울산|세종|제주|강원|충북|충남|"
                 r"전북|전남|경북|경남", text or "") and not re.search(
                     r"서울|인천|경기|부천|김포|고양", text or ""):
        return False
    if any(t in text for t in EXCLUDE_TOKENS):
        return False
    return any(t in text for t in INCLUDE_TOKENS)


def type_ok(text):
    head = (text or "")[:600]
    if _type_excluded_text(head, EXCLUDE_TYPES) or _is_closed_text(head):
        return False
    return "방문" in head or "지역" in head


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


def _fmt_deadline_date(y, m, d):
    """연도가 있으면 ISO로 보존하고, 없으면 M/D로 둔다. 없는 날짜는 버린다."""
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
        datetime(2028, m, d)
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
            # 발표일은 단일 날짜다. 뒤 체험/리뷰 기간의 마지막 날짜를
            # 발표일로 오인하지 않게 그 구간 앞에서 끊는다
            # (예: '발표 12.23 체험 12.24~01.05' -> 12/23).
            cut_re = (r"체험\s*(기간|가능)|방문\s*(기간|가능)|"
                      r"리뷰\s*(마감|등록|기간)|후기\s*마감|"
                      r"신청\s*(마감|기간)|모집\s*(마감|기간)")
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
        c["announce_at"] = extract_deadline(text, ["리뷰어 발표", "선정자 발표", "선정 발표", "결과 발표", "발표일", "발표"])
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
        it["benefit"] = card.get("offer", "") or it.get("benefit", "")
        it["possibleTime"] = card.get("experience_time", "") or it.get("possibleTime", "")
        it["applyEndAt"] = card.get("apply_end", "") or it.get("applyEndAt", "")
        it["reviewEndAt"] = card.get("review_end", "") or it.get("reviewEndAt", "")
        it["announceAt"] = card.get("announce_at", "") or it.get("announceAt", "")
        it["contact"] = card.get("contact", "") or it.get("contact", "")
        it["businessGuide"] = card.get("guide", "") or it.get("businessGuide", "")
        it["keywords"] = card.get("keywords", "") or it.get("keywords", "")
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
            "취소": 0, "등록완료": 0, "상태 확인불가": 0,
            "확인불가만료": 0}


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
            "appliedStatusUnknown": counts["상태 확인불가"],
            "appliedStatusUnknownExpired": counts.get("확인불가만료", 0)}


def _unknown_status_tokens(text, attr_tokens=None, limit=8):
    """확인불가 카드의 원본 상태 표식 후보(짧은 상태 관련 줄+속성 토큰).

    다음 파싱에서 매핑을 추가할 수 있게 진단으로 기록한다. 업체명·
    신청자수·날짜 줄은 빼고, 긴 숫자열은 가린다.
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


def _deadline_date(value, today=None):
    """ISO 또는 M/D 마감 표기를 date로. 연도 없는 M/D는 오늘과 가장
    가까운 연도로 본다(12월에 본 1/5는 내년, 1월에 본 12/1은 작년)."""
    today = today or kst_now().date()
    v = str(value or "").strip()
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", v)
    if m:
        try:
            return datetime(int(m.group(1)), int(m.group(2)),
                            int(m.group(3))).date()
        except ValueError:
            return None
    m = re.fullmatch(r"(\d{1,2})/(\d{1,2})", v)
    if not m:
        return None
    month, day = int(m.group(1)), int(m.group(2))
    try:
        d = datetime(today.year, month, day).date()
    except ValueError:
        return None
    try:
        if (d - today).days > 182:
            d = datetime(today.year - 1, month, day).date()
        elif (today - d).days > 182:
            d = datetime(today.year + 1, month, day).date()
    except ValueError:
        pass
    return d


def _unknown_status_diagnostic(card, today=None):
    """확인불가 카드 진단: 표식 후보 토큰과 마감 경과(만료 대상) 여부.

    리뷰 마감이 있으면 그 날짜, 없으면 신청 마감을 기준으로 하고,
    선정 발표일이 아직 안 지났으면 신청 마감이 지났어도 만료로
    보지 않는다. 행은 만들지 않는 규칙은 그대로다.
    """
    today = today or kst_now().date()
    text = ((card.get("statusPrefixText") or "") + "\n"
            + (card.get("text") or ""))
    apply_end = (card.get("applyEndAt") or extract_deadline(
        text, ["신청 마감", "모집 마감", "마감"]))
    review_end = (card.get("reviewEndAt") or extract_deadline(
        text, ["리뷰 마감", "후기 마감"]))
    announce = extract_deadline(text, ["리뷰어 발표", "선정자 발표", "선정 발표", "결과 발표", "발표일", "발표"])
    if not apply_end:
        # '오늘 마감'·D-n 상대 표기는 신청 마감일로만 기록한다.
        # 상태 표식이 아니므로 신청중 등으로 단정하지 않는다.
        for _m in re.finditer(
                r"(오늘|내일)\s*마감|마감\s*(오늘|내일)|D\s*-\s*day\b",
                text, re.I):
            if not re.search(r"리뷰|후기",
                             text[max(0, _m.start() - 8):_m.start()]):
                _word = _m.group(1) or _m.group(2) or "오늘"
                apply_end = (today + timedelta(
                    days=1 if _word == "내일" else 0)).isoformat()
                break
        if not apply_end:
            _rel = re.search(r"(?:신청\s*)?마감까지\s*(\d{1,3})\s*일", text)
            if not _rel:
                for _m in re.finditer(r"\bD\s*-\s*(\d{1,3})\b", text):
                    if re.search(r"리뷰|후기|체험",
                                 text[max(0, _m.start() - 14):_m.start()]):
                        continue
                    _rel = _m
                    break
            if not _rel:
                _rel = re.search(r"(\d{1,3})\s*일\s*(?:남음|남았)", text)
            if _rel:
                apply_end = (today + timedelta(
                    days=int(_rel.group(1)))).isoformat()
    basis_date = _deadline_date(review_end or apply_end, today)
    announce_date = _deadline_date(announce, today)
    expired = bool(basis_date and basis_date < today
                   and not (announce_date and announce_date >= today))
    _tokens = _unknown_status_tokens(text, card.get("statusAttrTokens"))
    # 리뷰 등록 폼(review-extra-hint·리뷰 링크·이미지 등록)은 선정 후
    # 단계에서만 열리는 구조 표식이지만, 과거 선정 이력에도 폼이
    # 남아 있어(신청캠페인 51건·진행중 1건, 2026-12-19 확인) 이것만으로
    # 선정 행을 만들지 않는다. 진단에서 폼 유무를 구분해 남긴다.
    if any("review-extra" in t for t in _tokens) or \
            ("리뷰 링크" in text and "이미지 등록" in text):
        _tokens = ["리뷰등록폼(선정단정아님)"] + [
            t for t in _tokens if "review-extra" not in t]
    return {"campaignId": str(card.get("campaignId") or ""),
            "tokens": _tokens,
            "applyEndAt": apply_end, "reviewEndAt": review_end,
            "announceAt": announce, "expired": expired}


def _unknown_token_summary(diags, max_chars=100):
    counts = {}
    for d in diags or []:
        for tok in d.get("tokens") or []:
            counts[tok] = counts.get(tok, 0) + 1
    parts = [f"{tok}×{n}" for tok, n in
             sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:5]]
    s = ",".join(parts)
    return s[:max_chars - 1] + "…" if len(s) > max_chars else s


def _applied_status_reason(counts, applied_items, unknown_diags=None):
    expire_targets = (counts["종료"] + counts["미선정"]
                      + counts["취소"] + counts["등록완료"]
                      + counts.get("확인불가만료", 0))
    # 마감일 미확보는 신청내역 행뿐 아니라 상태 확인불가 카드도 센다
    # (2026-12-22 포블로그13: 행이 없어 0건으로 뭉개졌다).
    deadline_missing = sum(
        1 for it in applied_items
        if not it.get("applyEndAt") and not it.get("reviewEndAt")) + sum(
        1 for d in (unknown_diags or [])
        if not d.get("applyEndAt") and not d.get("reviewEndAt"))
    reason = (f"신청 상태별 신청중 {counts['신청중']}건·선정 {counts['선정']}건·"
              f"종료 {counts['종료']}건·미선정 {counts['미선정']}건·"
              f"취소 {counts['취소']}건·등록완료 {counts['등록완료']}건·"
              f"상태 확인불가 {counts['상태 확인불가']}건"
              f"(신청내역 행 미생성, 마감경과 만료 "
              f"{counts.get('확인불가만료', 0)}건)·"
              f"만료 처리 대상 {expire_targets}건·"
              f"마감일 미확보 {deadline_missing}건·발표일 빈칸 "f"{sum(1 for it in applied_items if not it.get('announceAt'))}건")
    if unknown_diags:
        reason += f"·확인불가토큰[{_unknown_token_summary(unknown_diags)}]"
    return reason

# 신청 목록에서 끝난 상태: appliedItems 대신 removedAppliedIds로 보내
# 후보 행을 '신청함'으로 표시한다(리뷰노트 EXCLUDED_APPLIED_STATUSES와 동일).
EXCLUDED_APPLIED_STATUSES = {"등록완료", "취소", "미선정", "종료"}


def applied_page_evidence(page, cards, requested_path=""):
    """신청 목록 페이지라는 근거가 있으면 True.

    2026-12-21 수정: 근거 검사를 너무 좁혀 어제 통과하던
    리뷰플레이스·츄블·어디야·아싸뷰·모두모여 등이 전부
    not_found로 떨어졌다. 실제 신청 목록은 제목 문구가
    플랫폼마다 달라(신청현황·참여내역 등) 고정 문구만으로는
    못 잡는다. 대신 (1) 신청 카드 표식, (2) 신청 목록 제목,
    (3) 요청한 마이페이지 경로에 그대로 머물렀고(메인으로
    리다이렉트되지 않음) 로그인 내비가 있는 경우를 근거로
    인정한다. 메인으로 떨어진 공개 카드 페이지는 최종 경로가
    '/'라 (3)에 걸리지 않아 디너의여왕 가짜 신청 사고를 막는다.
    """
    text = clean(page or "")
    from urllib.parse import urlsplit as _us
    final_path = _us(globals().get("LAST_FINAL_URL") or "").path.lower()
    req_path = _us(requested_path or "").path.lower()
    main_redirect = final_path in ("", "/", "/index.php", "/index.html",
                                  "/main.php", "/main")
    specific = ("신청한 캠페인", "신청캠페인", "신청 캠페인", "내 캠페인",
                "나의 캠페인", "참여중 캠페인", "참여 중인 캠페인",
                "선정된 캠페인", "진행중인 캠페인", "진행 중인 캠페인",
                "마이 캠페인", "내가 신청한", "신청현황", "신청 현황",
                "참여내역", "참여 내역", "신청한 내역", "체험내역",
                "진행중인 체험", "진행 중인 체험")
    if not main_redirect and any(m in text for m in specific):
        return True
    if cards and any(_explicit_status(c.get("statusPrefixText") or "")
                     or _explicit_status(c.get("text") or "")
                     or any(m in (c.get("text") or "") for m in
                            ("신청취소", "리뷰작성", "발표일", "선정발표"))
                     for c in cards):
        return True
    nav = any(m in text for m in ("마이페이지", "로그아웃", "내 정보",
                                  "마이 페이지"))
    if not main_redirect and nav and any(m in text for m in ("신청내역", "신청 내역",
                                       "신청 목록", "내 신청")):
        return True
    if not main_redirect and nav and any(m in text for m in APPLIED_EMPTY_MARKERS):
        return True
    # 요청한 마이페이지 경로에 머물렀고 로그인 상태면 신청 목록으로 본다.
    stayed = bool(req_path) and not main_redirect and (
        final_path == req_path or final_path.startswith(req_path.rstrip("/")))
    my_like = any(k in (req_path or final_path) for k in
                  ("mypage", "/my", "happy_member", "my_campaign"))
    if stayed and my_like and nav:
        return True
    return False



def applied_has_blanks(items):
    return any(it.get("link") and (
        not it.get("benefit") or not it.get("reviewEndAt")
        or not it.get("announceAt")
        or not it.get("businessGuide") or not it.get("keywords")
        or not it.get("contact") or not it.get("possibleTime")
        or not it.get("address"))
        for it in items)


def parse_detail(page):
    text = clean(page)
    cnt = re.search(r"신청\s*([\d,]+)\s*/\s*([\d,]+)\s*명\s*모집", text)
    use_time = re.search(r"블로거\s*이용시간\s*:?\s*([^\n]{1,40})", text)
    closed = re.search(r"휴무일\s*:?\s*([^\n]{1,30})", text)
    impossible = re.findall(r"([월화수목금토일][^\n]{0,12}?체험\s*불가)", text)
    recruit_dates = re.search(r"모집\s*\d{4}-\d{1,2}-\d{1,2}\s*~\s*(\d{4})-(\d{1,2})-(\d{1,2})", text)
    review_dates = re.search(r"체험·리뷰\s*\d{4}-\d{1,2}-\d{1,2}\s*~\s*(\d{4})-(\d{1,2})-(\d{1,2})", text)
    return {
        "applicants": int(cnt.group(1).replace(",", "")) if cnt else None,
        "recruit": int(cnt.group(2).replace(",", "")) if cnt else None,
        "possibleTime": use_time.group(1).strip() if use_time else "",
        "impossibleDays": ", ".join(impossible) if impossible else (
            f"휴무일 {closed.group(1).strip()}" if closed else ""),
        "applyEndAt": (f"{int(recruit_dates.group(1)):04d}-"
                       f"{int(recruit_dates.group(2)):02d}-"
                       f"{int(recruit_dates.group(3)):02d}"
                       if recruit_dates else ""),
        "reviewEndAt": (f"{int(review_dates.group(1)):04d}-"
                        f"{int(review_dates.group(2)):02d}-"
                        f"{int(review_dates.group(3)):02d}"
                        if review_dates else ""),
        "announce_at": extract_deadline(text, ["리뷰어 발표", "선정자 발표", "선정 발표", "결과 발표", "발표일", "발표"]),
        "offer": extract_offer_v2(text),
        "contact": extract_contact_detail(text),
        "businessGuide": extract_guide_detail(text),
        "keywords": extract_keywords_detail(text),
        **sheet_fill_fields(text),
    }


def fetch_applied(session):
    """신청 목록 페이지 확정. 인증 실패면 STOP, 경로를 못 찾으면 None."""
    for path in APPLIED_PATH_CANDIDATES:
        page = fetch(session, BASE_URL + path, f"신청 목록({path})", allow_404=True)
        if STOP:
            return None
        if page is None:
            continue
        cards = parse_cards(page)
        if applied_page_evidence(page, cards, path):
            print(f"신청 목록 경로 확정: {path} (카드 {len(cards)}건)", flush=True)
            return cards
        title = re.search(r"<title>(.*?)</title>", page, re.S)
        _text = clean(page)
        from urllib.parse import urlsplit as _usplit
        globals()["LAST_APPLIED_DIAG"] = (
            f"{path}→{_usplit(LAST_FINAL_URL or '').path or '?'} "
            f"카드={len(cards)} "
            f"로그아웃={'있음' if '로그아웃' in _text else '없음'} "
            f"마이페이지문구={'있음' if '마이페이지' in _text else '없음'} "
            f"이동={','.join(LAST_REDIRECT_CHAIN) or '없음'} "
            f"html={len(page)}자")
        print(f"신청 목록 후보 {path}: 캠페인 카드·마이페이지 표식 없음"
              f"(제목: {clean(title.group(1))[:40] if title else '없음'}) -> 다음 후보",
              flush=True)
    print("신청 목록 경로 후보를 모두 확인했으나 찾지 못해 이번 회차 중단합니다. "
          "마이페이지 > 내 캠페인 주소 확인이 필요합니다.", flush=True)
    return None


BLOG_ID = os.environ.get("BLOG_ID", "moovlog").strip() or "moovlog"
POPOMON_PROFILE_URL = os.environ.get("POPOMON_PROFILE_URL", "").strip()


def metric_due(now):
    """블지수·포포몬 지표는 주 1회(월요일 아침)와 강제 실행에서만 조회."""
    if os.environ.get("FOURBLOG_FORCE_RUN", "").strip() == "1":
        return True
    return now.weekday() == 0 and now.hour < 12


def fetch_bljisu_metric(now):
    """포블로그 블지수 공개 조회(SSE) 1회. 로그인·쿠키 없이 조회한다."""
    if not metric_due(now):
        return []
    from urllib.parse import quote as _quote
    url = ("https://bjs.4blog.net/bjs/check/stream?blogIds="
           + _quote(BLOG_ID, safe=""))
    try:
        time.sleep(REQUEST_DELAY)
        with requests.get(url, timeout=(15, 90), stream=True, headers={
                "User-Agent": "Mozilla/5.0", "Accept": "text/event-stream"}) as res:
            if res.status_code != 200:
                print(f"블지수 조회 HTTP {res.status_code} -> 지표 확인 불가",
                      flush=True)
                return []
            blog = None
            for _i, line in enumerate(res.iter_lines(decode_unicode=True)):
                if _i >= 200:  # 무한 스트림 방지
                    break
                if line and line.startswith("data:"):
                    try:
                        data = _json.loads(line[5:])
                    except Exception:
                        continue
                    if data.get("type") == "analyzed":
                        blog = data.get("blog") or {}
                        break
    except Exception as exc:
        print(f"블지수 조회 실패({type(exc).__name__}) -> 지표 확인 불가, 재시도 없음",
              flush=True)
        return []
    if not blog or blog.get("score") is None:
        print("블지수 값 미발견 -> 지표 확인 불가", flush=True)
        return []
    info = blog.get("info") or {}
    score = max(1.0, min(10.0, int(blog["score"] // 100000) / 10))
    rank = (blog.get("percentile") or {}).get("rank", "")
    item = {
        "platform": PLATFORM_NAME,
        "date": now.strftime("%Y-%m-%d"),
        "blogIndex": score,
        "visitors": info.get("todayVisitors", ""),
        "dailyVisitors": info.get("todayVisitors", ""),
        "neighbors": info.get("neighborCount", ""),
        "note": f"블지수 공개 조회 {rank}, 최근 방문자 합계 "
                f"{info.get('recentVisitorSum', '')}, 총 방문자 "
                f"{info.get('totalVisitors', '')}",
        "checkedAt": now.strftime("%Y-%m-%dT%H:%M:%S+09:00"),
        "sourceUrl": "https://bjs.4blog.net/check",
    }
    print(f"블지수 지표: {score} {rank} 이웃 {item['neighbors']}", flush=True)
    return [item]


def fetch_popomon_metric(now):
    """포포몬 공개 프로필 1회 조회. POPOMON_PROFILE_URL 미설정이면 확인 불가."""
    if not metric_due(now):
        return []
    if not POPOMON_PROFILE_URL:
        print("POPOMON_PROFILE_URL 미설정 -> 포포몬 지표 확인 불가", flush=True)
        return []
    try:
        time.sleep(REQUEST_DELAY)
        if not POPOMON_PROFILE_URL.lower().startswith("https://"):
            print("POPOMON_PROFILE_URL이 https가 아니어서 조회하지 않습니다.",
                  flush=True)
            return []
        res = requests.get(POPOMON_PROFILE_URL, timeout=(15, 90),
                           allow_redirects=False,
                           headers={"User-Agent": "Mozilla/5.0"})
        if res.status_code != 200:
            print(f"포포몬 프로필 HTTP {res.status_code} -> 지표 확인 불가",
                  flush=True)
            return []
    except Exception as exc:
        print(f"포포몬 프로필 조회 실패({type(exc).__name__}) -> 확인 불가, 재시도 없음",
              flush=True)
        return []
    text = clean(res.text)
    grade_m = re.search(r"(최적\d\+?|준최적\d|일반)\s*\n?\s*총 방문자", text) or \
        re.search(r"블로그 등급 분석[\s\S]{0,400}?(최적\d\+?|준최적\d|일반)", text)
    daily_m = re.search(r"일 방문자\s*\n?\s*([\d,]+)", text)
    neigh_m = re.search(r"총 이웃수\s*\n?\s*([\d,]+)", text)
    if not (grade_m or daily_m):
        print("포포몬 등급·일방문자 문구 미발견 -> 지표 확인 불가", flush=True)
        return []
    item = {
        "platform": "포포몬",
        "date": now.strftime("%Y-%m-%d"),
        "grade": grade_m.group(1) if grade_m else "",
        "dailyVisitors": int(daily_m.group(1).replace(",", "")) if daily_m else "",
        "visitors": int(daily_m.group(1).replace(",", "")) if daily_m else "",
        "neighbors": int(neigh_m.group(1).replace(",", "")) if neigh_m else "",
        "note": "공개 프로필 블로그 등급 분석",
        "checkedAt": now.strftime("%Y-%m-%dT%H:%M:%S+09:00"),
        "sourceUrl": POPOMON_PROFILE_URL,
    }
    print(f"포포몬 지표: {item['grade']} 일방문자 {item['dailyVisitors']}",
          flush=True)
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
    # 403 쿨다운: 포블로그에 접속하기 전에 조회 기록 기반 판정을
    # 받아 스킵 회차면 접속 없이 기록만 남긴다.
    if cooldown_gate():
        return
    if not AUTH_RAW:
        print("FOURBLOG_AUTH가 설정되지 않아 건너뜁니다.", flush=True)
        send_webhook(requests.Session(), [], [], status="config_missing",
                     reason="FOURBLOG_AUTH 미설정")
        return
    cookie = AUTH_RAW
    for prefix in ("cookie:", "Cookie:"):
        if cookie.startswith(prefix):
            cookie = cookie[len(prefix):].strip()
    session = requests.Session()
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                      "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml",
        "Referer": BASE_URL + "/",
        "Cookie": cookie,
    })

    # 1단계: 지역 목록 1개를 먼저 열어 세션을 데운 뒤 신청 목록을
    # 연다(2026-12-22 신청 목록 첫 요청 HTTP 403 중단). 목록 응답은
    # 아래 후보 수집에서 재사용해 총 요청 수를 늘리지 않는다.
    _warm_label, _warm_path = REGION_LISTS[0]
    _warm_page = fetch(session, BASE_URL + _warm_path,
                       f"지역 목록({_warm_label})")
    if STOP:
        send_webhook(session, [], [], counts={"detailCalls": 0})
        return
    applied_cards = fetch_applied(session)
    if applied_cards is None:
        print("포블로그 인증/신청 목록 확인 실패로 이번 회차 중단합니다. "
              "재시도하지 않습니다.", flush=True)
        send_webhook(session, [], [],
                     status=None if STOP else "not_found",
                     reason="" if STOP else ("신청 목록 경로를 찾지 못함: " + LAST_APPLIED_DIAG),
                     counts={"detailCalls": 0})
        return
    applied_ids = {c.get("campaignId") for c in applied_cards if c.get("campaignId")}
    print(f"신청 목록 카드 {len(applied_cards)}건 추출", flush=True)

    applied_items = []
    removed_applied_ids = []
    skipped_history = 0
    status_counts = _new_applied_status_counts()
    unknown_diags = []
    for c in applied_cards:
        _st = status_of(c.get("text") or "",
                        c.get("statusPrefixText", ""))
        _count_applied_status(status_counts, _st)
        # 신청캠페인 목록에는 과거 이력(수십 건)이 섞여 있어 종료·미선정·
        # 취소·등록완료는 신청내역에 다시 넣지 않는다(만료 처리 대상).
        if _st in EXCLUDED_APPLIED_STATUSES:
            skipped_history += 1
            if c.get("campaignId"):
                removed_applied_ids.append(str(c["campaignId"]))
            continue
        if _st == APPLIED_STATUS_UNKNOWN:
            # 상태 미검증: 신청내역 행을 만들지 않는다. 대신 원본
            # 표식 후보를 진단으로 기록하고, 마감일이 지난 건은
            # 만료 처리 대상(removedAppliedIds)으로 분류한다.
            _diag = _unknown_status_diagnostic(c)
            unknown_diags.append(_diag)
            if _diag["expired"]:
                status_counts["확인불가만료"] += 1
                if c.get("campaignId"):
                    removed_applied_ids.append(str(c["campaignId"]))
            print(f"상태 확인불가 진단 id={_diag['campaignId']} "
                  f"{str(c.get('name') or '')[:30]} "
                  f"토큰={','.join(_diag['tokens'])} "
                  f"신청마감={_diag['applyEndAt'] or '미확인'} "
                  f"리뷰마감={_diag['reviewEndAt'] or '미확인'} "
                  f"발표={_diag['announceAt'] or '미확인'} "
                  f"{'마감경과->만료 처리 대상' if _diag['expired'] else '행 미생성'}",
                  flush=True)
            continue
        if not c.get("name"):
            continue
        a, r = c.get("applicants"), c.get("recruit")
        applied_items.append({
            "platform": "포블로그",
            "status": _st,
            "region": c.get("region", ""),
            "storeName": c.get("name", ""),
            "benefit": clean_offer_value(c.get("offer", "")),
            "possibleDays": "",
            "possibleTime": extract_experience_time(c.get("text") or ""),
            "impossibleDays": "",
            "applyEndAt": (c.get("applyEndAt", "")
                           or extract_deadline(c.get("text") or "",
                                               ["신청 마감", "모집 마감", "마감"])),
            "reviewEndAt": (c.get("reviewEndAt", "")
                            or extract_deadline(c.get("text") or "",
                                                ["리뷰 마감", "후기 마감"])),
            "announceAt": c.get("announce_at") or extract_deadline(c.get("text") or "", ["리뷰어 발표", "선정자 발표", "선정 발표", "결과 발표", "발표일", "발표"]),
            "contact": extract_contact_detail(c.get("text") or ""),
            "link": c.get("link", ""),
            "campaignId": c.get("campaignId", ""),
            "businessGuide": extract_guide_detail(c.get("text") or ""),
            "keywords": extract_keywords_detail(c.get("text") or ""),
            "address": sheet_fill_fields(c.get("text") or "", c.get("name", ""))["address"],
            "postingGuide": sheet_fill_fields(c.get("text") or "", c.get("name", ""))["postingGuide"],
            "reservationCondition": sheet_fill_fields(c.get("text") or "", c.get("name", ""))["reservationCondition"],
            "nearestStation": sheet_fill_fields(c.get("text") or "", c.get("name", ""))["nearestStation"],
            "tmapUrl": sheet_fill_fields(c.get("text") or "", c.get("name", ""))["tmapUrl"],
            "applicants": a,
            "recruit": r,
            "competitionRatio": round(a / r, 1) if a is not None and r else "",
        })
    print(f"신청내역 반영 대상 {len(applied_items)}건 "
          f"(과거 이력 종료·완료·미선정 {skipped_history}건 제외)", flush=True)

    # 2단계: 지역 목록 최대 4회, 후보 수집 (신청자수는 상세에서 확인)
    pool = {}
    for label, path in REGION_LISTS:
        page = (_warm_page if path == _warm_path
                else fetch(session, BASE_URL + path, f"지역 목록({label})"))
        if STOP:
            break
        cards = parse_cards(page)
        kept = 0
        for c in cards:
            if c.get("campaignId") in applied_ids or c.get("campaignId") in pool:
                continue
            if not type_ok(c.get("text") or ""):
                continue
            if _candidate_deadline_passed(c):
                continue  # 신청 마감 경과(날짜/D+ 기준)
            if not region_ok(f"{c.get('region','')} {c.get('name','')}"):
                continue
            # 카드에 신청자수가 있으면 여기서 먼저 거른다
            a, r = c.get("applicants"), c.get("recruit")
            if a and r and a / r < 5 and a < 300 and not is_easy_gem(
                    f"{c.get('region', '')} {c.get('name', '')}",
                    c.get("offer") or c.get("benefit") or "", a, r):
                continue
            pool[c.get("campaignId")] = c
            kept += 1
        print(f"지역 목록 {label}: 카드 {len(cards)}건, 지역·유형 통과 신규 {kept}건",
              flush=True)

    # 3단계: 신규 후보 상세 최대 8건 (신청자수·체험 시간 확인)
    # 신청자수 미상 카드는 모집 인원이 적을수록 경쟁률이 높을 가능성이 커 먼저 본다.
    ordered = sorted(pool.values(), key=_main_detail_priority)
    candidates, detail_calls = [], 0
    candidate_detail_cap = MAX_DETAIL_CALLS  # 본 후보 우선, 신청내역 보완은 남은 슬롯만
    for c in ordered:
        if detail_calls >= candidate_detail_cap or STOP:
            break
        detail_calls += 1
        detail = fetch(session, c.get("link", ""), "상세")
        if STOP:
            break
        _mark_detail_result(c, clean(detail or ""))
        info = parse_detail(detail)
        if info.get("businessGuide"):
            c["businessGuide"] = info.pop("businessGuide")
        c.update({k: v for k, v in info.items() if v not in (None, "")})
        a, r = c.get("applicants"), c.get("recruit")
        ratio = a / r if a and r else None
        passed = bool((ratio and ratio >= 5) or (a and a >= 300)
                      or is_easy_gem(
                          f"{c.get('region', '')} {c.get('name', '')}",
                          c.get("offer") or c.get("benefit") or "", a, r))
        print(f"상세 확인 id={c.get('campaignId')} {str(c.get('name',''))[:30]} "
              f"신청 {a}명·모집 {r}명 "
              f"{f'{ratio:.1f}대1' if ratio else '경쟁률 미확인'} "
              f"체험시간={c.get('possibleTime') or '미확인'} "
              f"{'후보 통과' if passed else '기준 미달'}", flush=True)
        if passed:
            candidates.append(c)

    print(f"포블로그 후보 {len(candidates)}건 (상세조회 {detail_calls}회, "
          f"지역·유형 통과 {len(ordered)}건 중), "
          f"신청내역 반영 {len(applied_items)}건", flush=True)
    for c in candidates:
        print(f"후보: {c.get('region','')} {c.get('name','')} 신청 {c.get('applicants')}명·"
              f"모집 {c.get('recruit')}명 {((c.get('applicants') or 0) / (c.get('recruit') or 1)):.1f}대1 "
              f"체험시간={c.get('possibleTime') or '미확인'} {c.get('link','')}",
              flush=True)

    # 남은 상세 슬롯(상한 내)으로 신청내역 빈칸 보완: 선정 우선·날짜 로테이션.
    if not STOP:
        detail_calls = enrich_applied_items(
            session, applied_items, detail_calls, fetch, clean,
            MAX_DETAIL_CALLS)
    # 상세 enrich 뒤 신청 마감 경과 재검사(날짜/D+ 기준, 미확인 포함)
    _passed = [c for c in candidates if _candidate_deadline_passed(c)]
    if _passed:
        print(f"신청 마감 경과 후보 {len(_passed)}건 제외(상세·카드 날짜 기준)", flush=True)
    candidates = [c for c in candidates if c not in _passed]

    candidate_items = [
        candidate_item(
            c, possible_time=c.get("possibleTime", ""),
            apply_end=c.get("applyEndAt", ""),
            review_end=c.get("reviewEndAt", ""),
            impossible_days=c.get("impossibleDays", ""))
        for c in candidates]
    metric_items = []
    if not STOP:
        metric_items = fetch_bljisu_metric(now) + fetch_popomon_metric(now)
    send_webhook(session, applied_items, candidate_items,
                 removed_applied_ids=removed_applied_ids,
                 applied_checked=True,
                 metric_items=metric_items,
                 reason=_applied_status_reason(status_counts, applied_items, unknown_diags),
                 counts={"detailCalls": detail_calls,
                         "appliedChecked": 1 if True else 0,
                         "removed": len(removed_applied_ids),
                         **_applied_status_count_fields(status_counts)})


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
