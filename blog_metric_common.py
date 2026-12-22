#!/usr/bin/env python3
"""블로그 지수 지표 수집 공통 모듈 (2026-12-20 추가).

플랫폼별 전용 스크립트(ohmyblog_metric_to_sheet.py 등)가 이 모듈을
import해 주 1회 지표 페이지 1회만 조회하고, 결과를 체험단 시트
웹훅으로 metricItems/detailItems/parseStatus 형태로 전송한다.
'블로그 지표' 시트 반영과 변동 계산은 앱스크립트 metricItems 처리가
담당하고, 세부 지수(detailItems)는 항목명·값 쌍으로 함께 보낸다.

인증: 사용자가 로그인 후 복사한 Cookie 값을 저장소 비밀값
(OHMYBLOG_AUTH 등)으로 받아 Cookie 헤더로만 사용한다. 티블처럼
토큰 인증 가능성이 있는 곳은 값이 'Bearer ...'로 시작하거나
'='가 없는 토큰 형태면 Authorization 헤더로 보낸다.
값은 코드·로그에 남기지 않고 쿠키 이름만 로그에 남긴다.
지표 페이지 주소가 확인되지 않은 플랫폼(파블로체험단·티블)은
환경변수(PAVLOVU_METRIC_URL·TBLE_METRIC_URL)로 주소를 받아야 하며,
미설정이면 추측 경로에 접속하지 않고 config_missing parseStatus만
전송하고 중단한다. 쿠키 유출 방지를 위해 지표 URL 호스트가 해당
플랫폼 도메인이 아니면 요청하지 않는다.

제한 규칙(전 플랫폼 공통):
- 주 1회 배정 요일·시각 창(10분) 또는 강제 실행(*_FORCE_RUN=1)에서만
  지표 페이지 1회 조회. 오마이블로그는 하루 3회 제한이 있어
  주 1회로 하루 1회 이하를 지킨다(강제 실행도 하루 1회 이하로 쓸 것).
- 타임아웃 연결 15초·응답 90초, 타임아웃만 30초 대기 후 1회 재시도.
- 403/429/406·제한·캡차 문구는 즉시 중단·재시도 없음.
- 요청 간격 최소 8초(지표 조회는 1회뿐이라 실질적으로 웹훅과 분리).
- 지표 문구를 못 찾으면 값을 지어내지 않고 not_found로 로그만 남긴다.
"""
import html
import os
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import requests

WEBHOOK_URL = os.environ.get("APPS_SCRIPT_WEBHOOK_URL", "").strip()
REQUEST_DELAY = 8.0
SCHEDULE_WINDOW_MINUTES = 10
RESTRICTION_PHRASES = ["비정상적인 접근", "자동입력 방지", "보안문자",
                       "Too Many Requests", "접근이 제한",
                       "일시적으로 제한"]

# bare 'captcha' 문구 단독 매칭은 중단하지 않는다. 로그인 캡차 위젯·
# 스크립트 마크업이 정상 페이지에 박혀 있는 경우가 많아 오탐이 잦다.
# 실제 챌린지 문구/경로, 또는 위젯만 있는 빈 챌린지 페이지일 때만
# 제한으로 중단하고, 그 외에는 오탐 의심으로 기록해 계속 진행한다.
# 403·429와 RESTRICTION_PHRASES(비정상 접근·자동입력 방지·보안문자·
# Too Many Requests 등)는 종전대로 즉시 중단한다.
CAPTCHA_CHALLENGE_MARKERS = [
    "cf-challenge", "challenge-platform", "/cdn-cgi/challenge",
    "just a moment", "checking your browser", "verify you are human",
    "are you a robot", "please complete the captcha",
    "complete the captcha", "enter the captcha", "captcha를 입력",
    "캡차를 입력", "캡차 입력", "보안 확인을 완료", "사람인지 확인",
    "로봇인지 확인", "security check to continue", "unusual traffic",
]
CAPTCHA_WIDGET_MARKERS = ["g-recaptcha", "h-captcha", "cf-turnstile",
                          "grecaptcha", "hcaptcha"]
CAPTCHA_SUSPECT_NOTES = []


def captcha_challenge_or_suspect(text, label):
    """'challenge'(실제 챌린지, 중단) / 'suspect'(오탐 의심, 기록 후 계속) / ''."""
    low = (text or "").lower()
    if any(m in low for m in CAPTCHA_CHALLENGE_MARKERS):
        return "challenge"
    if "captcha" not in low:
        return ""
    if any(m in low for m in CAPTCHA_WIDGET_MARKERS):
        visible = re.sub(r"<(script|style)\b[^>]*>.*?</\1>", " ",
                         text or "", flags=re.I | re.S)
        visible = re.sub(r"<[^>]+>", " ", visible)
        if len(re.sub(r"\s+", " ", visible).strip()) < 300:
            return "challenge"
    note = f"{label} 'captcha' 문구 단독 매칭 오탐 의심(중단 없이 계속)"
    if note not in CAPTCHA_SUSPECT_NOTES:
        CAPTCHA_SUSPECT_NOTES.append(note)
        print(note, flush=True)
    return "suspect"
LOGIN_MARKERS = ["/login", "/signin", "/sign-in", "auth/login"]
LOGIN_PAGE_PHRASES = ["로그인이 필요", "로그인 후 이용", "로그인해주세요",
                      "로그인 해주세요", "회원 로그인", "아이디와 비밀번호"]


def diagnose_not_found(page, final_path=""):
    """지표 미발견 원인을 로그인 페이지 여부로 구분한다(값 추정 금지).

    로그인 문구가 있으면 쿠키 만료·비로그인 추정, 없으면 페이지 구조·
    추출 규칙 문제로 기록한다. 최종 경로는 진단용으로만 남긴다.
    """
    text = clean(page)
    if any(p in text for p in LOGIN_PAGE_PHRASES):
        kind = "로그인 페이지 문구 발견 -> 쿠키 만료·비로그인 추정"
    else:
        kind = "로그인 문구 없음 -> 페이지 구조·추출 규칙 확인 필요"
    # 값은 남기지 않고 구조 서명만: 등급 단어 종류 수·참여점수 문구
    # 유무로 JS 셸인지 등급표인지 다음 회차에 구분할 수 있게 한다.
    grade_kinds = len({w for w in GRADE_WORDS
                       if re.search(re.escape(w), page or "", re.I)})
    sig = (f"등급단어 {grade_kinds}종·"
           f"참여점수문구 {'있음' if '참여점수' in (page or '') else '없음'}·"
           f"본문 {len(page or '')}자")
    return f"{kind} (최종 경로 {final_path or '미확인'}, {sig})"
GRADE_WORDS = ["NEW", "BRONZE", "SILVER", "GOLD", "PLATINUM", "DIAMOND",
               "VIP", "VVIP", "BASIC", "PREMIUM", "브론즈", "실버",
               "골드", "플래티넘", "다이아몬드"]


def kst_now():
    return datetime.now(timezone(timedelta(hours=9)))


def clean(raw):
    txt = re.sub(r"<script.*?</script>", " ", raw or "", flags=re.I | re.S)
    txt = re.sub(r"<style.*?</style>", " ", txt, flags=re.I | re.S)
    txt = re.sub(r"<br\s*/?>", "\n", txt, flags=re.I)
    txt = re.sub(r"</p>|</div>|</li>|</tr>|</a>|</span>|</h\d>|</button>"
                 r"|</td>|</th>|</dt>|</dd>", "\n", txt, flags=re.I)
    txt = re.sub(r"<[^>]+>", " ", txt)
    lines = [re.sub(r"[ \t]+", " ", l).strip()
             for l in html.unescape(txt).splitlines()]
    return "\n".join(l for l in lines if l).strip()


def _num(raw):
    try:
        v = float(str(raw).replace(",", ""))
    except (TypeError, ValueError):
        return None
    return int(v) if v == int(v) else v


def label_number(text, labels, max_value=None):
    """'라벨 [:] 숫자' 또는 '숫자 라벨' 형태에서 값을 찾는다.

    '500점 만점' 같은 만점 설명, '0~100' 같은 범위 설명 숫자는
    사용자 값으로 오인하지 않도록 건너뛴다.
    """
    for label in labels:
        pat = re.compile(re.escape(label) +
                         r"(?:은|는|이|가)?\s*[:：]?\s*([\d,]+(?:\.\d+)?)")
        for m in pat.finditer(text):
            tail = text[m.end():m.end() + 12]
            if re.match(r"\s*점?\s*만점", tail) \
                    or tail.lstrip().startswith(("~", "-", "–")):
                continue
            v = _num(m.group(1))
            if v is None or (max_value is not None and v > max_value):
                continue
            return v
        pat2 = re.compile(r"([\d,]+(?:\.\d+)?)\s*(?:점\s*)?" + re.escape(label))
        for m in pat2.finditer(text):
            head = text[max(0, m.start() - 12):m.start()]
            if "만점" in head:
                continue
            # '이전항목값 라벨 실제값' 형태면 앞 숫자는 이전 항목 값이다.
            if re.match(r"\s*[:：]?\s*[\d,]", text[m.end():m.end() + 8]):
                continue
            v = _num(m.group(1))
            if v is None or (max_value is not None and v > max_value):
                continue
            return v
    return None


def unescape_raw(raw):
    """이스케이프된 JSON(\\uXXXX, \\" 등)과 HTML 엔티티를 풀어 검색 가능하게 한다.

    JS 렌더링 페이지(레뷰 대시보드 등)는 지표가 스크립트 안 JSON으로만
    들어 있는 경우가 많아, 원문을 그대로 검색하면 키·값을 놓친다.
    """
    txt = html.unescape(raw or "")
    txt = re.sub(r"\\\\u([0-9a-fA-F]{4})",
                 lambda m: chr(int(m.group(1), 16)), txt)
    return txt.replace('\\"', '"').replace("\\/", "/")


def json_number(raw, keys, max_value=None):
    """페이지 원문(JSON 포함)에서 키 이름으로 숫자 값을 찾는다.

    큰따옴표·작은따옴표·따옴표 없는 키, 이스케이프된 JSON을 모두 본다.
    """
    txt = unescape_raw(raw)
    for key in keys:
        pat = (r'["\']?' + re.escape(key) +
               r'["\']?\s*[:=]\s*["\']?([\d,]+(?:\.\d+)?)')
        for m in re.finditer(pat, txt):
            v = _num(m.group(1))
            if v is not None and (max_value is None or v <= max_value):
                return v
    return None


def json_grade(raw, keys):
    """JSON 키(gradeName 등)에서 등급 문자열을 찾는다."""
    txt = unescape_raw(raw)
    for key in keys:
        pat = (r'(?<![A-Za-z0-9_가-힣-])["\']?' + re.escape(key) +
               r'["\']?\s*[:=]\s*["\']([A-Za-z][A-Za-z+]{1,14}|'
               r'\d+\s*단계|[가-힣]{1,8})["\']')
        m = re.search(pat, txt)
        if m:
            g = m.group(1).strip()
            if g not in ("안내", "기준", "혜택", "조건"):
                return g.upper() if g.isascii() else g.replace(" ", "")
    return ""


# --- 레뷰 스크립트 데이터 등급 추출 (2026-12-22) ---
# 대시보드 HTML 본문에 등급이 없어도 __NEXT_DATA__·초기상태·RSC
# 이스케이프 문자열 안에 membership/grade 키로 들어 있을 수 있다.
# API 경로를 추측해 호출하지 않고, 이미 받은 페이지 원문만 더 넓게
# 흡수한다. 등급표 오인 방지: 같은 등급 키로 서로 다른 등급이
# 여러 개 나오면(등급 안내 표의 나열) 어느 것도 채택하지 않고,
# nextGrade·targetGrade 같은 다음/목표 등급 키는 키 경계로 제외한다.
_GRADE_STOPWORDS = {"안내", "기준", "혜택", "조건", "표", "별", "회원",
                    "입니다", "확인", "조회", "FREE", "PAID", "ACTIVE",
                    "INACTIVE", "NORMAL", "GENERAL", "USER", "MEMBER",
                    "TRUE", "FALSE", "NULL", "NONE", "UNKNOWN",
                    "DEFAULT", "STANDARD"}


def _grade_value_norm(value, allow_unknown=False):
    """등급 값 문자열을 정규화한다. 알려진 등급이 여럿 섞이면 버린다."""
    v = re.sub(r"\s+", " ", str(value or "")).strip(" \"'[]{}(),")
    if not v or len(v) > 40:
        return ""
    found = []
    for word in GRADE_WORDS:
        if word.isascii():
            if re.search(r"(?<![A-Za-z])" + re.escape(word) +
                         r"(?![A-Za-z])", v, flags=re.I):
                found.append(word.upper())
        elif word in v:
            found.append(word)
    if len(set(found)) == 1:
        return found[0]
    if len(set(found)) > 1:
        return ""
    m = re.fullmatch(r"(\d+)\s*단계(?:\s*등급)?", v)
    if m:
        return f"{m.group(1)}단계"
    if allow_unknown and v.upper() not in _GRADE_STOPWORDS \
            and v not in _GRADE_STOPWORDS:
        if re.fullmatch(r"[A-Za-z][A-Za-z+]{1,14}", v):
            return v.upper()
        if re.fullmatch(r"[가-힣]{2,8}", v):
            return v
    return ""


def _deep_unescape(raw):
    """이중 이스케이프된 JSON 문자열까지 풀어 검색 가능하게 한다."""
    txt = raw or ""
    for _ in range(3):
        nxt = unescape_raw(txt)
        if nxt == txt:
            break
        txt = nxt
    return txt


def _script_grade_values(txt, keys):
    """키 목록에 대한 등급 값 집합. keys는 (키, 미지등급허용) 쌍."""
    values = set()
    for key, allow_unknown in keys:
        k = re.escape(key)
        # 키 경계: nextGrade·next_grade·target-grade의 부분 매칭 제외
        head = r'(?<![A-Za-z0-9_가-힣-])["\']?' + k + r'["\']?\s*[:=]\s*'
        pats = [
            head + r'["\']([^"\']{1,40})["\']',          # "membership":"SILVER"
            head + r'([A-Za-z][A-Za-z+]{1,14})(?![A-Za-z])',  # membership=SILVER
            # ["membership","SILVER"] (dataLayer·RSC 튜플 형태)
            r'["\']' + k + r'["\']\s*,\s*["\']([^"\']{1,40})["\']',
        ]
        for pat in pats:
            for m in re.finditer(pat, txt, flags=re.I):
                g = _grade_value_norm(m.group(1), allow_unknown)
                if g:
                    values.add(g)
        # 중첩 객체: "membership":{"name":"SILVER"} / {"grade":"SILVER"}
        for m in re.finditer(head + r'[\[\{]([^{}]{0,300})\}', txt,
                             flags=re.I):
            inner = m.group(1)
            for sub in ("name", "label", "title", "text", "value",
                        "grade", "tier", "level", "membership", "등급"):
                sm = re.search(
                    r'(?<![A-Za-z0-9_가-힣-])["\']?' + re.escape(sub) +
                    r'["\']?\s*[:=]\s*["\']([^"\']{1,40})["\']',
                    inner, flags=re.I)
                if sm:
                    g = _grade_value_norm(sm.group(1), allow_unknown)
                    if g:
                        values.add(g)
                    break
    return values


def _revu_script_grade_state(raw):
    """(등급, 등급표로 보이는지). 여러 등급 나열이면 ('', True).

    강한 키(내/현재/회원/멤버십 등급)를 먼저 보고, 강한 키로 서로
    다른 등급이 여럿이면 등급표로 보고 채택하지 않는다. 강한 키가
    없을 때만 일반 키(grade/tier/level)를 보되 역시 단일 등급일
    때만 채택한다. data-grade 같은 속성도 일반 키로 함께 본다.
    """
    txt = _deep_unescape(raw)
    strong = [(k, True) for k in (
        "membershipGrade", "membership_grade", "membership-grade",
        "membershipTier", "membership_tier", "membershipLevel",
        "membership_level", "memberGrade", "member_grade",
        "memberTier", "memberLevel", "userGrade", "user_grade",
        "userTier", "userLevel", "myGrade", "my_grade", "myTier",
        "currentGrade", "current_grade", "currentTier",
        "currentMembership", "myMembership",
        "회원등급", "현재등급", "내등급", "멤버십등급")]
    # membership 단독 키는 유형(free/paid 등)일 수 있어 알려진 등급만
    strong += [(k, False) for k in (
        "membershipName", "membership_name", "membership",
        "memberShip", "멤버십")]
    values = _script_grade_values(txt, strong)
    if len(values) == 1:
        return values.pop(), False
    if len(values) > 1:
        return "", True  # 등급표 나열로 보고 오인 방지
    generic = [(k, True) for k in (
        "gradeName", "grade_name", "grade-name", "gradeLabel",
        "grade_label", "gradeNm", "tierName", "tier_name",
        "tierLabel", "levelName", "level_name", "등급명")]
    generic += [(k, False) for k in (
        "grade", "tier", "level", "등급",
        "data-grade", "data-membership", "data-membership-grade",
        "data-tier", "data-level")]
    values = _script_grade_values(txt, generic)
    if len(values) == 1:
        return values.pop(), False
    return "", len(values) > 1


def revu_script_grade(raw):
    """스크립트 JSON/데이터 패턴에서 현재 등급만 뽑는다(없으면 '')."""
    return _revu_script_grade_state(raw)[0]


def attr_number(raw, attrs, max_value=None):
    """data-score 같은 HTML 속성·게이지 너비(%)에서 값을 찾는다."""
    txt = unescape_raw(raw)
    for attr in attrs:
        pat = re.escape(attr) + r'\s*=\s*["\']?([\d,]+(?:\.\d+)?)'
        for m in re.finditer(pat, txt, flags=re.I):
            v = _num(m.group(1))
            if v is not None and (max_value is None or v <= max_value):
                return v
    return None


def script_text(raw):
    """스크립트 안 문자열까지 포함해 라벨 검색용 텍스트를 만든다."""
    return clean(re.sub(r"</?script[^>]*>", "\n", unescape_raw(raw),
                        flags=re.I))


def context_grade(text):
    """등급 단어(BRONZE/SILVER 등)를 등급 문맥 근처에서만 찾는다.

    등급표에 모든 등급이 나열된 페이지를 사용자 등급으로 오인하지
    않도록 '등급/멤버십/회원' 문맥이 가까이 있는 경우만 인정한다.
    """
    for word in GRADE_WORDS:
        for m in re.finditer(re.escape(word), text, flags=re.I):
            window = text[max(0, m.start() - 40):m.end() + 40]
            if "등급표" in window or "등급 안내" in window:
                continue
            if sum(1 for w in GRADE_WORDS
                   if re.search(re.escape(w), window, flags=re.I)) >= 3:
                continue
            if any(k in window for k in ("등급", "멤버십", "회원", "내 등급",
                                         "현재", "마이페이지", "참여점수",
                                         "레벨", "level", "grade")):
                return m.group(0).upper() if word.isascii() else m.group(0)
    return ""


def membership_sentence_grade(text):
    """'멤버십은 SILVER 입니다' / '멤버십\\nSILVER' 형태를 찾는다.

    레뷰 멤버십 모달 문장과 미디어 연결 화면의 세로 쌍(2026-12-21
    PC 크롬 확인)이 이 형태다. 등급 안내 표의 등급명 나열을 현재
    등급으로 오인하지 않도록 알려진 등급 단어만 인정한다.
    """
    words = "|".join(re.escape(w) for w in GRADE_WORDS)
    for m in re.finditer(r"멤버십(?:은|는|이|가)?\s*[:：]?\s*(" + words +
                         r")\s*(?:입니다|이에요|예요|등급)?(?![A-Za-z])",
                         text, flags=re.I):
        window = text[m.start():m.end() + 60]
        if sum(1 for w in GRADE_WORDS
               if re.search(re.escape(w), window, flags=re.I)) >= 3:
            continue  # 등급 안내 표의 나열로 본다
        g = m.group(1)
        return g.upper() if g.isascii() else g
    return ""


def standalone_grade(text):
    """라벨 없이 단독 줄로 표시된 등급 배지를 찾는다.

    레뷰 대시보드 프로필 카드는 'SILVER' 버튼만 있고 옆에 '등급'
    라벨이 없다(2026-12-21 PC 크롬 확인). 등급 안내 표처럼 등급명이
    여러 개 나열된 화면과 구분하려고, 단독 등급 줄이 한 종류뿐이고
    대시보드 통계 문구(포인트/등록 콘텐츠/프리미어 등)가 함께 있을
    때만 인정한다.
    """
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    found = []
    for line in lines:
        for word in GRADE_WORDS:
            if line.upper() == word.upper():
                found.append(word.upper() if word.isascii() else word)
    if len(set(found)) != 1:
        return ""
    if not any(k in text for k in ("포인트", "등록 콘텐츠", "프리미어",
                                   "참여점수", "멤버십", "마이페이지")):
        return ""
    return found[0]


def value_before_label(text, labels):
    """'값\\n라벨' 역순 표기에서 값을 찾는다.

    레뷰 멤버십 모달 통계는 값 위/라벨 아래('2'/'나의 참여점수')라,
    라벨 뒤 숫자를 읽으면 다음 통계 값(신청횟수 등)을 잘못 가져온다.
    """
    for label in labels:
        pat = re.compile(r"(?<![\d/])([\d,]+(?:\.\d+)?)\s*(?:점)?\s*\n\s*" +
                         re.escape(label) + r"(?![가-힣])")
        m = pat.search(text)
        if m:
            v = _num(m.group(1))
            if v is not None:
                return v
    return None


def fraction_before_label(text, labels):
    """'14/10\n12월 신청횟수' 역순 분수 표기에서 (분자, 분모)를 찾는다.

    레뷰 멤버십 모달 통계(신청횟수 14/10·출석 16/5, 2026-12-21
    화면 확인)가 값 위/라벨 아래 형태라 라벨 뒤 숫자만 읽으면
    다음 통계 값을 잘못 가져온다.
    """
    for label in labels:
        pat = re.compile(r"(?<![\d/])([\d,]+)\s*/\s*([\d,]+)\s*\n\s*"
                         r"(?:\d{1,2}월\s*)?" + re.escape(label) +
                         r"(?![가-힣])")
        m = pat.search(text)
        if m:
            return _num(m.group(1)), _num(m.group(2))
    return None, None


def labelled_grade(text):
    """'등급: X' / '내 등급 X' 형태의 등급 표기를 찾는다."""
    g = membership_sentence_grade(text)
    if g:
        return g
    m = re.search(r"(?:내|현재|회원|블로그|멤버십)?\s*등급(?![표별])(?:은|는|이|가)?"
                  r"\s*[:：]?\s*"
                  r"([A-Za-z][A-Za-z+]{1,14}|\d+\s*단계|[가-힣]{1,8})", text)
    if m:
        g = m.group(1).strip()
        if g not in ("안내", "기준", "혜택", "조건", "표", "별", "까지",
                     "유지", "상승", "하락", "혜택은", "회원", "입니다",
                     "이에요", "예요", "확인", "조회"):
            return (g.upper() if g.isascii() else g).replace(" ", "")
    m = re.search(r"([A-Za-z][A-Za-z+]{1,14}|[가-힣]{2,8})\s*등급"
                  r"(?:입니다|이에요|예요|회원)", text)
    if m:
        g = m.group(1).strip()
        return g.upper() if g.isascii() else g
    m = re.search(r"(\d+)\s*단계\s*(?:등급)?\s*(?:입니다|이에요|예요)", text)
    if m:
        return f"{m.group(1)}단계"
    m = re.search(r"(?:레벨|level|lv)\.?\s*[:：]?\s*(\d{1,2})", text,
                  flags=re.I)
    if m:
        return f"Lv.{m.group(1)}"
    return ""


def metric_item(cfg, now, source_url, grade="", blog_index=None,
                total_score=None, exposure_score=None, visitors=None,
                neighbors=None, daily_visitors=None, note="",
                index_score=None, membership_score=None):
    return {
        "platform": cfg["platform"],
        "date": now.strftime("%Y-%m-%d"),
        "grade": grade or "",
        "localPercentile": "",
        "overallPercentile": "",
        "exposureScore": exposure_score if exposure_score is not None else "",
        "visitors": visitors if visitors is not None else "",
        "neighbors": neighbors if neighbors is not None else "",
        "totalScore": total_score if total_score is not None else "",
        "blogIndex": blog_index if blog_index is not None else "",
        "dailyVisitors": daily_visitors if daily_visitors is not None else "",
        "indexScore": index_score if index_score is not None else "",
        "membershipScore": (membership_score
                            if membership_score is not None else ""),
        "note": note,
        "checkedAt": now.strftime("%Y-%m-%dT%H:%M:%S+09:00"),
        "sourceUrl": source_url,
    }


def detail_items(cfg, now, source_url, pairs):
    """(항목명, 값) 쌍 목록을 detailItems 형태로 만든다. 값 없는 항목 제외."""
    out = []
    for pair in pairs:
        name, value = pair[0], pair[1]
        unit = pair[2] if len(pair) > 2 else ""
        if value is None or value == "":
            continue
        out.append({
            "platform": cfg["platform"],
            "date": now.strftime("%Y-%m-%d"),
            "name": name,
            "value": value,
            "unit": unit,
            "lowerIsBetter": False,
            "checkedAt": now.strftime("%Y-%m-%dT%H:%M:%S+09:00"),
            "sourceUrl": source_url,
        })
    return out


# ---------------- 플랫폼별 추출 (확인된 지표만, 추측 금지) ----------------

def extract_ohmyblog(cfg, text, raw, now, url):
    """오마이블로그: 지수 0~100 + 7단계 등급(2026-12-20 확인).

    지표 주소가 /user/myExperience로 설정된 경우 점수·등급 표기가
    blog_score 페이지와 다를 수 있어, 라벨 변형(점수/스코어/레벨)과
    스크립트 JSON·data 속성까지 함께 본다. 값 없는 항목은 지어내지 않는다.
    """
    all_text = text + "\n" + script_text(raw)
    labels = ["블로그 지수", "블로그지수", "내 지수", "현재 지수",
              "종합 지수", "블로그 점수", "블로그점수", "내 점수",
              "현재 점수", "평가 점수", "지수", "스코어"]
    index = label_number(all_text, labels, max_value=100)
    if index is None:
        index = json_number(raw, ["blogScore", "blog_score", "blogIndex",
                                  "blog_index", "myScore", "my_score",
                                  "experienceScore", "score", "index"],
                            max_value=100)
    if index is None:
        index = attr_number(raw, ["data-score", "data-index",
                                  "data-blog-score"], max_value=100)
    grade = (labelled_grade(all_text) or context_grade(all_text)
             or json_grade(raw, ["gradeName", "grade_name", "grade",
                                 "levelName", "level_name", "tier"]))
    if index is None and not grade:
        return None, []
    item = metric_item(cfg, now, url, grade=grade, index_score=index,
                       note="지수 0~100·7단계 등급, 하루 3회 제한이라 주 1회 조회")
    return item, detail_items(cfg, now, url, [("블로그지수", index, "점")])


def extract_pavlovu(cfg, text, raw, now, url):
    """파블로체험단: 채널·매너(500점 만점)·활동·콘텐츠 지수."""
    specs = [("채널지수", ["채널 지수", "채널지수"],
              ["channelScore", "channelIndex"], None),
             ("매너지수", ["매너 지수", "매너지수"],
              ["mannerScore", "mannerIndex"], 500),
             ("활동지수", ["활동 지수", "활동지수"],
              ["activityScore", "activityIndex"], None),
             ("콘텐츠지수", ["콘텐츠 지수", "콘텐츠지수"],
              ["contentScore", "contentIndex", "contentsScore"], None)]
    pairs = []
    for name, labels, keys, cap in specs:
        v = label_number(text, labels, max_value=cap)
        if v is None:
            v = json_number(raw, keys, max_value=cap)
        pairs.append((name, v))
    found = [v for _, v in pairs if v is not None]
    if not found:
        return None, []
    # 세부 4개가 모두 있을 때만 합계를 총점으로 기록한다(부분 합계 금지).
    total = sum(found) if len(found) == len(pairs) else None
    item = metric_item(
        cfg, now, url, grade=labelled_grade(text) or context_grade(text),
        total_score=total,
        note="채널·매너(500점 만점)·활동·콘텐츠 지수, 세부값은 detailItems"
             + ("" if total is not None else " (일부만 확인돼 총점 미기록)"))
    return item, detail_items(cfg, now, url,
                              [(n, v, "점") for n, v in pairs])


def extract_tble(cfg, text, raw, now, url):
    """티블: 마이데이터 존재만 2차 출처로 확인돼 라벨 있는 값만 추출."""
    index = label_number(text, ["블로그 지수", "블로그지수", "지수"])
    if index is None:
        index = json_number(raw, ["blogScore", "blogIndex", "score", "index"])
    total = label_number(text, ["총점", "종합 점수", "종합점수"])
    grade = labelled_grade(text) or context_grade(text)
    visitors = label_number(text, ["방문자 수", "방문자수", "방문자"])
    neighbors = label_number(text, ["이웃 수", "이웃수"])
    if index is None and total is None and not grade:
        return None, []
    item = metric_item(cfg, now, url, grade=grade, index_score=index,
                       total_score=total, visitors=visitors,
                       neighbors=neighbors,
                       note="마이데이터 지표(페이지 구조 미검증, 라벨 추출)")
    return item, detail_items(cfg, now, url,
                              [("블로그지수", index), ("총점", total),
                               ("방문자", visitors), ("이웃수", neighbors)])


def extract_bqueens(cfg, text, raw, now, url):
    """뷰티의여왕: 디너의여왕 통합 계정, 멤버십 등급."""
    grade = labelled_grade(text) or context_grade(text)
    if not grade:
        return None, []
    item = metric_item(cfg, now, url, grade=grade,
                       note="멤버십 등급(디너의여왕 통합 계정)")
    return item, []


def extract_revu(cfg, text, raw, now, url):
    """레뷰: 등급(SILVER 등) 중심. JS 렌더링이라 원문 JSON도 함께 본다.

    대시보드는 등급·참여점수가 스크립트 JSON(__NEXT_DATA__ 등)이나
    이스케이프된 문자열로만 들어 있을 수 있어, 스크립트 텍스트와
    JSON 키 변형(membership/grade 계열, 중첩 객체, data 속성)까지
    본다. 등급표처럼 여러 등급이 나열된 스크립트는 revu_script_grade가
    채택하지 않으므로, 등급을 못 찾으면 지어내지 않고 not_found로
    남는다(API 경로 추측 호출 금지).
    """
    all_text = text + "\n" + script_text(raw)
    script_grade, grade_table = _revu_script_grade_state(raw)
    # 스크립트가 등급표로 보이면 문맥 근접 추출로 첫 등급을 집지 않는다.
    # 문맥 근접은 보이는 본문에만 쓴다: 스크립트 JSON의 next_grade 같은
    # 다음 등급 키 옆 등급을 현재 등급으로 오인하기 때문이다.
    grade = labelled_grade(text) or script_grade or (
        "" if grade_table else labelled_grade(all_text)
        or context_grade(text) or standalone_grade(text))
    exposure = label_number(all_text, ["노출 점수", "노출점수"])
    visitors = label_number(all_text, ["방문자 수", "방문자수", "방문자"])
    neighbors = label_number(all_text, ["이웃 수", "이웃수"])
    # 모달 통계는 값 위/라벨 아래 역순이라 역순을 먼저 본다.
    participate = value_before_label(
        text, ["나의 참여점수", "내 참여점수", "참여점수", "참여 점수"])
    if participate is None:
        participate = label_number(all_text, ["참여 점수", "참여점수",
                                              "등급 점수", "등급점수"])
    if participate is None:
        participate = json_number(raw, ["participateScore",
                                        "participationScore",
                                        "participatePoint",
                                        "participationPoint",
                                        "gradeScore", "gradePoint"])
    # 모달 통계 역순 분수: 신청횟수 14/10·커뮤니티 출석 16/5
    # (2026-12-21 화면 확인값과 같은 항목만, 없으면 지어내지 않음).
    apply_used, apply_limit = fraction_before_label(
        text, ["신청횟수", "신청 횟수"])
    attend_used, attend_limit = fraction_before_label(
        text, ["커뮤니티 출석", "출석"])
    if not grade and exposure is None and visitors is None \
            and participate is None:
        return None, []
    # 참여점수는 지표 시트 '멤버십점수' 열에도 매핑한다(수동 기록
    # 2026-12-21 SILVER·멤버십점수 2와 같은 열). detail에도 남긴다.
    item = metric_item(cfg, now, url, grade=grade,
                       exposure_score=exposure, visitors=visitors,
                       neighbors=neighbors,
                       membership_score=participate,
                       note="마이페이지 대시보드 등급·참여점수(직접 요청 "
                            "차단 이력 있어 406 시 즉시 중단)")
    return item, detail_items(cfg, now, url,
                              [("노출점수", exposure), ("방문자", visitors),
                               ("이웃수", neighbors),
                               ("참여점수", participate),
                               ("신청횟수", apply_used),
                               ("신청횟수한도", apply_limit),
                               ("커뮤니티출석", attend_used),
                               ("커뮤니티출석한도", attend_limit)])


EXTRACTORS = {
    "ohmyblog": extract_ohmyblog,
    "pavlovu": extract_pavlovu,
    "tble": extract_tble,
    "bqueens": extract_bqueens,
    "revu": extract_revu,
}


# ---------------- 실행 공통 ----------------

class MetricRunner:
    def __init__(self, cfg):
        self.cfg = cfg
        self.started_at = ""
        self.stop_kind = ""
        self.stop_reason = ""
        self.last_final_path = ""
        self.last_request_at = 0.0
        self.requests_made = 0

    def mark_stop(self, kind, reason):
        if not self.stop_kind:
            self.stop_kind, self.stop_reason = kind, reason

    def parse_status(self, status=None, reason="", counts=None):
        if CAPTCHA_SUSPECT_NOTES:
            _note = "; ".join(CAPTCHA_SUSPECT_NOTES)
            _base = reason or self.stop_reason
            reason = f"{_base} | {_note}" if _base else _note
            counts = {**(counts or {}),
                      "captchaSuspect": len(CAPTCHA_SUSPECT_NOTES)}
        return {
            "platform": self.cfg["platform"],
            "status": status or self.stop_kind or "ok",
            "reason": (reason or self.stop_reason)[:300],
            "startedAt": self.started_at,
            "finishedAt": kst_now().strftime("%Y-%m-%dT%H:%M:%S+09:00"),
            "forced": os.environ.get(self.cfg["force_env"], "").strip() == "1",
            "counts": counts or {},
        }

    def send_webhook(self, metric_items, details, status=None, reason="",
                     counts=None):
        merged = {"applied": 0, "candidates": 0,
                  "metricItems": len(metric_items),
                  "detailItems": len(details),
                  "metricRequests": self.requests_made}
        merged.update(counts or {})
        # 인증 헤더가 웹훅으로 새지 않도록 새 요청으로만 보낸다.
        hook = requests.post(WEBHOOK_URL, json={
            "items": [],
            "appliedItems": [],
            "candidateItems": [],
            "metricItems": metric_items,
            "detailItems": details,
            "removedAppliedIds": [],
            "parseStatus": self.parse_status(status, reason, merged),
        }, timeout=30)
        hook.raise_for_status()
        print("시트 반영 결과:", hook.text[:500], flush=True)

    def schedule_allowed(self, now):
        if os.environ.get(self.cfg["force_env"], "").strip() == "1":
            return True, f"KST {now:%Y-%m-%d %H:%M} 강제 실행(수동 검증)"
        weekday, hour, minute = self.cfg["schedule_kst"]
        mins = now.hour * 60 + now.minute
        start = hour * 60 + minute
        if now.weekday() == weekday and start <= mins < start + SCHEDULE_WINDOW_MINUTES:
            return True, f"KST {now:%Y-%m-%d %H:%M} 허용 (주 1회 지표 조회)"
        return False, (f"KST {now:%Y-%m-%d %H:%M} (허용: 요일 {weekday} "
                       f"{hour:02d}:{minute:02d}부터 {SCHEDULE_WINDOW_MINUTES}분)")

    def fetch_once(self, session, url, label):
        """지표 페이지 1회 조회. 타임아웃만 30초 대기 후 1회 재시도,
        403/429/406·제한·캡차는 즉시 중단·재시도 없음."""
        wait = REQUEST_DELAY - (time.time() - self.last_request_at)
        if self.last_request_at and wait > 0:
            time.sleep(wait)
        res = None
        for attempt in (1, 2):
            try:
                self.requests_made += 1
                res = session.get(url, timeout=(15, 90), allow_redirects=True)
                break
            except requests.Timeout as exc:
                if attempt == 1:
                    print(f"{label} 타임아웃({type(exc).__name__}) -> 30초 "
                          "기다린 뒤 1회만 재시도", flush=True)
                    time.sleep(30)
                    continue
                self.mark_stop("timeout", f"{label} 타임아웃 재시도 후에도 실패")
                print(f"{label} 타임아웃 재시도 후에도 실패 -> 중단", flush=True)
                return ""
            except Exception as exc:
                self.mark_stop("error", f"{label} 요청 실패({type(exc).__name__})")
                print(f"{label} 요청 실패({type(exc).__name__}) -> 중단", flush=True)
                return ""
        self.last_request_at = time.time()
        if res.status_code != 200:
            kind = "restricted" if res.status_code in (403, 429, 406) else "error"
            self.mark_stop(kind, f"{label} HTTP {res.status_code}")
            print(f"{label} HTTP {res.status_code} -> 중단, 재시도 없음",
                  flush=True)
            return ""
        final = res.url or ""
        final_path = urlparse(final).path or "/"
        self.last_final_path = final_path
        if any(m in final for m in LOGIN_MARKERS):
            self.mark_stop("auth_expired",
                           f"{label} 로그인 페이지로 이동 -> 인증 만료 추정")
            print(f"{label} 로그인 페이지로 이동 -> 인증 만료 추정, 중단. "
                  f"{self.cfg['auth_env']} 값을 갱신해 주세요.", flush=True)
            return ""
        if self.cfg.get("home_redirect_means_logout") and final_path == "/":
            self.mark_stop("auth_expired",
                           f"{label} 홈으로 리다이렉트 -> 비로그인 상태 추정")
            print(f"{label} 홈으로 리다이렉트 -> 비로그인 추정, 중단. "
                  f"{self.cfg['auth_env']} 값을 갱신해 주세요.", flush=True)
            return ""
        for phrase in RESTRICTION_PHRASES:
            if phrase.lower() in res.text.lower():
                self.mark_stop("restricted", f"{label} 제한/캡차 문구('{phrase}')")
                print(f"{label} 제한/캡차 문구('{phrase}') -> 중단, 재시도 없음",
                      flush=True)
                return ""
        if captcha_challenge_or_suspect(res.text, label) == "challenge":
            self.mark_stop("restricted", f"{label} 실제 캡차 챌린지 감지")
            print(f"{label} 실제 캡차 챌린지 감지 -> 중단, 재시도 없음",
                  flush=True)
            return ""
        res.encoding = res.apparent_encoding or "utf-8"
        return res.text

    def run(self):
        cfg = self.cfg
        now = kst_now()
        self.started_at = now.strftime("%Y-%m-%dT%H:%M:%S+09:00")
        allowed, reason = self.schedule_allowed(now)
        if not allowed:
            print(f"{cfg['platform']} 지표 스케줄 실행 건너뜀 ({reason})",
                  flush=True)
            return
        if not WEBHOOK_URL:
            print("APPS_SCRIPT_WEBHOOK_URL이 설정되지 않아 건너뜁니다.",
                  flush=True)
            return
        auth_raw = os.environ.get(cfg["auth_env"], "").strip()
        url = os.environ.get(cfg["url_env"], "").strip() or cfg.get("default_url", "")
        missing = []
        if not auth_raw:
            missing.append(cfg["auth_env"])
        if not url:
            missing.append(cfg["url_env"])
        if missing:
            names = "·".join(missing)
            print(f"{names} 미설정 -> 접속하지 않고 config_missing만 전송",
                  flush=True)
            self.send_webhook([], [], status="config_missing",
                              reason=f"{names} 미설정(지표 주소·인증 확인 필요)")
            return
        parsed = urlparse(url)
        if parsed.scheme != "https" or parsed.hostname not in cfg["hosts"]:
            print(f"지표 URL 호스트가 {cfg['platform']} 도메인이 아니어서 "
                  "인증 정보를 보내지 않고 중단합니다.", flush=True)
            self.send_webhook([], [], status="config_missing",
                              reason=f"{cfg['url_env']} 호스트가 플랫폼 도메인과 다름")
            return

        session = requests.Session()
        session.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                          "AppleWebKit/537.36 (KHTML, like Gecko) "
                          "Chrome/159.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml",
            "Referer": f"https://{parsed.hostname}/",
        })
        auth = auth_raw
        for prefix in ("cookie:", "Cookie:"):
            if auth.startswith(prefix):
                auth = auth[len(prefix):].strip()
                break
        if auth.lower().startswith("bearer "):
            session.headers["Authorization"] = auth
            print(f"{cfg['auth_env']} 토큰 인증 사용(값 비표시)", flush=True)
        elif "=" in auth:
            names = [p.split("=", 1)[0].strip()
                     for p in auth.split(";") if "=" in p]
            session.headers["Cookie"] = auth
            print(f"{cfg['auth_env']} 쿠키 이름 {len(names)}개: "
                  f"{', '.join(names)}", flush=True)
        else:
            # '=' 없는 값은 토큰으로 보고 Authorization으로만 보낸다(티블 등).
            session.headers["Authorization"] = f"Bearer {auth}"
            print(f"{cfg['auth_env']} 토큰 인증 사용(값 비표시)", flush=True)

        page = self.fetch_once(session, url, f"{cfg['platform']} 지표")
        if not page:
            self.send_webhook([], [])
            return
        item, details = EXTRACTORS[cfg["key"]](
            cfg, clean(page), page, now, url)
        if item is None:
            diag = diagnose_not_found(page, self.last_final_path)
            print(f"{cfg['platform']} 지표 문구 미발견 -> {diag}",
                  flush=True)
            self.send_webhook([], [], status="not_found",
                              reason=f"지표 문구 미발견: {diag}")
            return
        print(f"{cfg['platform']} 지표: 등급={item['grade'] or '-'} "
              f"지수={item['indexScore']} 총점={item['totalScore']} "
              f"세부 {len(details)}건", flush=True)
        self.send_webhook([item], details)


def run_metric(cfg):
    MetricRunner(cfg).run()

