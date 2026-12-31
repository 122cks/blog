import html
import os
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
import requests

from candidate_filter_common import (
    cap_candidates, is_easy_gem, is_non_food, known_details, offer_amount,
    order_unknown, rotate)

# 리뷰노트 서버 접속 완전 차단 스위치 (제한 해제 후 False로 변경하면 재개)
REVIEWNOTE_PAUSED = False

REVIEWNOTE_API_URL = os.environ.get("REVIEWNOTE_API_URL", "").strip()
DEFAULT_APPLIED_API_URL = (
    "https://www.reviewnote.co.kr/api/v2/applies/myCampaigns"
    "?tab=all&page=0&limit=100"
)
REVIEWNOTE_APPLIED_API_URL = (
    os.environ.get("REVIEWNOTE_APPLIED_API_URL", "").strip() or DEFAULT_APPLIED_API_URL
)
# 신청 목록의 쪽 번호는 0부터다. page=1로 시작하면 신청중·선정이 모인 첫
# 28건을 건너뛴다(2026-12-29 화면 요청 주소로 확인). Secret에 옛 주소가
# 남아 있어도 항상 첫 쪽부터 읽는다.
REVIEWNOTE_APPLIED_API_URL = re.sub(
    r"([?&]page=)\d+", r"\g<1>0", REVIEWNOTE_APPLIED_API_URL)
REVIEWNOTE_PROFILE_URL = os.environ.get("REVIEWNOTE_PROFILE_URL", "").strip()
REVIEWNOTE_AUTH = os.environ.get("REVIEWNOTE_AUTH", "").strip()
WEBHOOK_URL = os.environ.get("APPS_SCRIPT_WEBHOOK_URL", "").strip()

MY_CAMPAIGN_REFERER = "https://www.reviewnote.co.kr/users/my_campaign?menuLayout=true"
MY_CAMPAIGN_URL = MY_CAMPAIGN_REFERER
# 신청/선정 목록은 기존 applies/myCampaigns API로 읽는다.
# 2026-12-21 21:17 my_campaign HTML 카드 방식은 카드 0건으로 실패했다
# (화면은 JS 렌더링, 파서 HTML에는 카드 없음). 그래서 알려진 API 주소로
# 되돌리고, 상태 확인불가 건의 원본 상태 토큰 이름만 조회 기록에 남겨
# 다음 정기 파싱에서 실제 토큰을 확인한 뒤 매핑한다(토큰 추측 금지).
# my_campaign 카드 파서(parse_my_campaign_cards)는 픽스처 테스트용으로 남긴다.
# 기존 applies/myCampaigns?tab=all API는 과거 등록완료·미선정 건이 앞쪽을
# 채워 수집 상한에 걸리고, 새로 선정된 인라이크(#1590689)가 상태 확인불가/
# 범위 밖으로 밀려 시트에 들어가지 않았다. my_campaign 카드는 #ID와
# D-day·리뷰 등록·신청 N/M·취소·수정하기·등록 완료 표식이 한 카드에 있어
# 1회 요청으로 현재 신청/선정 상태를 그대로 판정할 수 있다.
# 선정/신청 목록은 요청 횟수를 늘리지 않고(각각 최대 2페이지) 페이지당
# limit=100을 명시해 스캔 범위를 넓힌다. 기존에는 size 파라미터가 URL에
# 있을 때만 target을 넣고 수집 상한도 50건이라, tab=all의 과거 미선정·
# 완료 건이 앞쪽을 채우면 새로 선정된 건이 50건 밖으로 밀려 누락될 수
# 있었다(2026-12-21 인라이크 선정 점검). 상한에 닿으면 정상 ok로 숨기지
# 않고 coverage_warning과 스캔 건수를 기록한다.
TARGET_COUNT = 100
MAX_PAGES = 2  # 목록은 선정/신청내역 각각 최대 2페이지까지만 (429 방지)
EXCLUDED_APPLIED_STATUSES = {"등록완료", "취소", "미선정"}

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


UNKNOWN_STATUS_TOKENS = []


def _applied_status_reason(counts, applied_items):
    expire_targets = (counts["종료"] + counts["미선정"]
                      + counts["취소"] + counts["등록완료"])
    deadline_missing = sum(
        1 for it in applied_items
        if not it.get("applyEndAt") and not it.get("reviewEndAt"))
    unknown_note = ""
    if UNKNOWN_STATUS_TOKENS:
        # 토큰 이름만 남긴다(비밀값·업체명 아님). 다음 회차 매핑 근거.
        unknown_note = ("·확인불가 원본토큰 "
                        + ",".join(re.sub(r"\d{4,}", "#", t)[:28] for t in sorted(set(UNKNOWN_STATUS_TOKENS))[:10]))
    return (f"신청 상태별 신청중 {counts['신청중']}건·선정 {counts['선정']}건·"
            f"종료 {counts['종료']}건·미선정 {counts['미선정']}건·"
            f"취소 {counts['취소']}건·등록완료 {counts['등록완료']}건·"
            f"상태 확인불가 {counts['상태 확인불가']}건(신청내역 행 미생성)·"
            f"만료 처리 대상 {expire_targets}건·"
            f"마감일 미확보 {deadline_missing}건·발표일 빈칸 "f"{sum(1 for it in applied_items if not it.get('announceAt'))}건{unknown_note}")


# 429 방지: 하루 4번만 허용한다(2026-12-21 사용자 지시로 2회 추가).
# 평일 05:45/10:45/14:45/20:45, 주말 05:45/10:45/14:45/20:45
# KST부터 45분 창 허용한다. 실패한 요청은 재시도하지 않는다.
# 후보 수집(2026-12-20 추가): 공개 목록 API(/api/v2/campaigns) 최대
# 2페이지(page=0,1), 간격 10초, 상세 접속 없이 목록 카드 정보만으로
# 후보를 뽑는다. channel=BLOG&sort=VISIT&limit=96을 반드시 붙인다.
# limit을 안 주면 페이지당 16건만 와서 2페이지 32건만 스캔하게 되고,
# 블로그 방문형이 아닌 카드까지 섞여 강서구 등 포함 지역 후보가
# 누락된다(2026-12-21 limit 누락 복원). 체험시간은 확인 불가로
# 표시한다. 실패하면 그 회차
# 전부 중단·재시도 없음(fetch_json의 중단 규칙 그대로).
# 기준: 포함 지역(서울 강서·영등포, 부천, 김포·고양, 인천 제외구 제외)
# 경쟁률 5:1 이상 또는 신청 300명 이상은 본 후보, 포함 지역 3:1~5:1은
# 조건밖 추천으로 함께 수집한다. 지역 밖이어도 서울·경기·인천 안에서
# 경쟁률 20:1 이상 또는 신청 400명 이상이면 추천 후보로 포함해 표시한다.
# 제외 지역(종로·용산·연수 등)은 추천에도 넣지 않는다.
# 재발 방지(2026-12-21): 요청 URL 불변조건을 코드로 검증하고, 페이지별
# 반환 건수·스캔 범위·지역/기준별 탈락 건수를 parseStatus counts에 남긴다.
# 페이지당 16건(limit 미적용 기본값)처럼 수집 범위가 줄면 정상 ok로
# 기록하지 않고 coverage_warning으로 분리한다.
REVIEWNOTE_SCHEDULE_WEEKDAY_KST = ((5, 45), (10, 45), (14, 45), (20, 45))
REVIEWNOTE_SCHEDULE_WEEKEND_KST = ((5, 45), (10, 45), (14, 45), (20, 45))
REVIEWNOTE_SCHEDULE_WINDOW_MINUTES = 45
# 상세 조회는 최소한으로: 기본 5회, 환경변수로 올려도 5회를 넘지 않는다.
try:
    DEFAULT_MAX_DETAIL_CALLS = min(max(int(os.environ.get(
        "REVIEWNOTE_DETAIL_LIMIT", "5").strip() or "5"), 0), 5)
except ValueError:
    DEFAULT_MAX_DETAIL_CALLS = 5
DETAIL_REQUEST_DELAY = 10.0
# 상세 슬롯 배분(2026-12-24 사용자 승인): 총 상한 5건 불변,
# 선정·신청 보완 3건 + 후보 상세 2건 예약. 선정·신청 보완이
# 3건 미만이면 남은 슬롯은 후보가 쓴다(후보 상한은 총 상한까지).
# 후보 리뷰마감이 17/17 빈칸인데 선정·신청이 슬롯을 다 써 후보
# 상세 보완이 매 회차 0건이던 문제의 대책이다.
CANDIDATE_DETAIL_RESERVED = 2


def detail_slot_budgets(cap):
    """(선정·신청 예산, 후보 예약) 반환. 총 상한 cap은 늘리지 않는다."""
    cap = max(0, int(cap or 0))
    reserved = min(CANDIDATE_DETAIL_RESERVED, cap)
    return max(0, cap - reserved), reserved


class DetailSlotBudget:
    """상세 슬롯 배분 판정(합성 테스트 대상).

    phase='applied'(선정·신청)는 applied_budget까지만 새 상세를
    열고, phase='candidate'는 총 상한 cap까지 연다. 캐시 히트는
    슬롯을 쓰지 않는다. 예산 초과로 못 연 선정·신청 건은
    deferred에 모아 조회 기록에 남긴다.
    """

    def __init__(self, cap):
        self.cap = max(0, int(cap or 0))
        self.applied_budget, self.candidate_reserved = \
            detail_slot_budgets(self.cap)
        self.used = 0
        self.applied_used = 0
        self.candidate_used = 0
        self.deferred_applied = []

    def allow(self, phase, cid, cached=False):
        if cached:
            return True
        if self.used >= self.cap:
            if phase != "candidate" and cid not in self.deferred_applied:
                self.deferred_applied.append(cid)
            return False
        if phase != "candidate" and self.used >= self.applied_budget:
            if cid not in self.deferred_applied:
                self.deferred_applied.append(cid)
            return False
        return True

    def record_use(self, phase):
        self.used += 1
        if phase == "candidate":
            self.candidate_used += 1
        else:
            self.applied_used += 1


# 실패하면 그 회차의 리뷰노트 요청을 전부 멈춘다. 실패한 요청을 반복하지 않는다.
STOP_REQUESTS = False

PLATFORM_NAME = "리뷰노트"
PARSE_STARTED_AT = ""
PROFILE_METRIC = {}
STOP_KIND = ""
STOP_REASON = ""
# 로그인이 만료돼 공개 목록만 읽는 회차(상세·신청 대조 못 함).
PUBLIC_ONLY = False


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
    # 캡차·타임아웃·인증 만료 중단은 not_found로 덮지 않는다.
    if STOP_KIND in ("restricted", "timeout", "auth_expired", "error") \
            and status in (None, "not_found"):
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
        "reason": _reason[:300],
        "startedAt": PARSE_STARTED_AT,
        "slot": _scheduled_slot_label(PARSE_STARTED_AT or None),
        "finishedAt": get_kst_now().strftime("%Y-%m-%dT%H:%M:%S+09:00"),
        "forced": os.environ.get("REVIEWNOTE_FORCE_RUN", "").strip() == "1",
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


def _competition_fields(c, detail=None):
    """신청자수/모집인원/경쟁률 (목록·상세 응답에 있을 때만).

    선정 건도 applicantCount/infNum이 응답에 있으면 블로그 체험단
    T열(경쟁률)을 채울 수 있다. 없으면 빈 값으로 두고 지어내지 않는다.
    """
    # 이미 연 상세가 목록보다 최신이다. 신청중 행이 옛
    # 신청자수에 머물지 않게 상세값을 우선하고, 상세에
    # 없으면 목록값을 유지한다(빈값으로 덮지 않음).
    a = _to_int((detail or {}).get("applicantCount"))
    if a is None:
        a = _to_int((c or {}).get("applicantCount"))
    r = _to_int((detail or {}).get("infNum"))
    if r is None:
        r = _to_int((c or {}).get("infNum"))
    return {
        "applicants": a if a is not None else "",
        "recruit": r if r is not None else "",
        "competitionRatio": round(a / r, 1) if a is not None and r else "",
    }



def _announce_at_from_obj(obj):
    """이미 받은 목록/상세 응답에서 발표일만 뽑는다(추가 요청 없음).

    키 이름에 announce/selection/result/notice가 있고 날짜 값이
    있는 경우만 인정한다. 신청/리뷰 마감 키는 제외해 오인을 막고,
    없으면 빈 값으로 둔다(지어내지 않음).
    """
    found = []

    def walk(o):
        if isinstance(o, dict):
            for k, v in o.items():
                lk = str(k).lower().replace("_", "").replace("-", "")
                if any(h in lk for h in ("announce", "selectiondate",
                                         "resultdate", "noticedate",
                                         "winnerdate")) and not any(
                        h in lk for h in ("review", "apply", "deadline")):
                    d = format_date(v)
                    if d:
                        found.append(d)
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(obj or {})
    return found[0] if found else ""

def _end_date_from_obj(obj, hints, exclude=()):
    """이미 받은 응답의 중첩 객체에서 마감 날짜를 뽑는다(추가 요청 없음).

    최상위 키만 보던 기존 방식은 schedule/period 같은 중첩 객체에
    마감일이 있으면 빈칸으로 남았다(리뷰마감 빈칸 10/10). 키 이름에
    hints가 있고 exclude가 없는 날짜 값만 인정한다.
    """
    found = []

    def walk(o):
        if isinstance(o, dict):
            for k, v in o.items():
                lk = str(k).lower().replace("_", "").replace("-", "")
                if any(h in lk for h in hints) and not any(
                        h in lk for h in exclude):
                    d = format_date(v)
                    if d:
                        found.append(d)
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(obj or {})
    return found[0] if found else ""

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
        "announceAt": c.get("announceAt", ""),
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
        "timeConfirmed": bool(possible_time) and possible_time != "확인 불가",
        "appliedChecked": applied_checked,
        "source": "parser",
        "checkedAt": get_kst_now().strftime("%Y-%m-%dT%H:%M:%S+09:00"),
    }

LIST_PAGE_DELAY = 10.0

# 명시 시간 필드를 scheduleInformation(가이드 문장)보다 먼저 본다.
# 2026-12-21 인라이크: scheduleInformation의 "픽업하시기 이틀전까지
# 예약부탁드립니다"가 시간으로 먼저 잡혀 실제 체험시간(오후 12:30~7:30)이
# 밀리고, possible_time이 비어 있지 않아 상세 조회까지 건너뛰었다.
TIME_FIELD_KEYS = [
    "possibleTime",
    "visitTime",
    "availableTime",
    "businessHours",
    "openTime",
    "useTime",
    "reservationTime",
    "scheduleInformation",
    "timeGuide",
    "visitGuide",
    "reservationGuide",
    "guide",
    "notice",
    "description",
]

GUIDE_FIELD_KEYS = [
    "scheduleInformation",
    "visitGuide",
    "reservationGuide",
    "businessHours",
    "openTime",
    "useTime",
    "timeGuide",
    "notice",
    "guide",
    "information",
    "mission",
    "description",
    # 캠페인 하단 체험 가이드 블록이 담길 수 있는 키(2026-12-23
    # 삼정집: 필수 가이드 라인·업체 특징·운영 정보가 시트에서 누락).
    # 키 이름이 달라도 아래 하단 블록 스캔이 중첩 문자열까지 본다.
    "experienceGuide",
    "campaignGuide",
    "guideLine",
    "essentialGuide",
    "requiredGuide",
    "storeGuide",
    "businessGuide",
    "companyGuide",
    "detailGuide",
    "feature",
    "features",
    "storeFeature",
    "businessFeature",
    "operationInfo",
    "operatingInfo",
    "storeInfo",
    "businessInfo",
    "additionalInfo",
    "visitInformation",
    "experienceInformation",
]

KEYWORD_FIELD_KEYS = [
    "keyword1",
    "keyword2",
    "keyword3",
    "keyword4",
    "keyword5",
    "keywords",
    "keyword",
    "searchKeywords",
    "searchKeyword",
    "hashTags",
    "hashtags",
    "tags",
]

CONTACT_FIELD_KEYS = [
    "contact",
    "phone",
    "tel",
    "phoneNumber",
    "reservationPhone",
    "managerPhone",
    "storePhone",
]


def get_kst_now():
    return datetime.now(timezone(timedelta(hours=9)))


def is_reviewnote_schedule_allowed(kst_now):
    # 사용자가 명시적으로 강제 실행을 선택한 경우에만 시간 검사를 건너뛴다.
    if os.environ.get("REVIEWNOTE_FORCE_RUN", "").strip() == "1":
        return True, f"KST {kst_now.strftime('%Y-%m-%d %H:%M')} 사용자 강제 실행"
    # 그 외 수동 실행(workflow_dispatch) 포함 모든 실행에 시간 검사를 적용한다.
    weekend = kst_now.weekday() >= 5
    times = (REVIEWNOTE_SCHEDULE_WEEKEND_KST if weekend
             else REVIEWNOTE_SCHEDULE_WEEKDAY_KST)
    label = "주말" if weekend else "평일"
    for hour, minute in times:
        start = hour * 60 + minute
        now_minutes = kst_now.hour * 60 + kst_now.minute
        if start <= now_minutes < start + REVIEWNOTE_SCHEDULE_WINDOW_MINUTES:
            return True, (
                f"KST {kst_now.strftime('%Y-%m-%d %H:%M')} 허용 "
                f"({label} {hour:02d}:{minute:02d} 실행)"
            )
    allowed = ", ".join(f"{h:02d}:{m:02d}" for h, m in times)
    return False, (
        f"KST {kst_now.strftime('%H:%M')}"
        f"({label} 허용: {allowed} 창)"
    )


def format_date(iso_str):
    """ISO/epoch 날짜를 KST 날짜로. 시간대 없는 값은 날짜 그대로 쓴다.

    기존 코드는 naive datetime을 시스템 시간대로 해석해 변환해
    저녁 시각이 다음 날로 밀릴 수 있었다.
    """
    if iso_str is None or iso_str == "":
        return ""
    if isinstance(iso_str, (int, float)):
        ts = float(iso_str)
        if ts > 1e11:  # 밀리초 epoch
            ts /= 1000
        try:
            return datetime.fromtimestamp(
                ts, timezone(timedelta(hours=9))).strftime("%Y-%m-%d")
        except Exception:
            return ""
    s = str(iso_str).strip()
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except Exception:
        m = re.match(r"(\d{4})[-./](\d{1,2})[-./](\d{1,2})", s)
        if m:
            try:
                return datetime(int(m.group(1)), int(m.group(2)),
                                int(m.group(3))).strftime("%Y-%m-%d")
            except ValueError:
                return ""
        return s[:10]
    if dt.tzinfo is None:
        return dt.strftime("%Y-%m-%d")
    return dt.astimezone(timezone(timedelta(hours=9))).strftime("%Y-%m-%d")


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
    txt = re.sub(r"</p>|</div>|</li>", "\n", txt, flags=re.I)
    txt = re.sub(r"<[^>]+>", " ", txt)
    txt = html.unescape(txt).replace("\u00a0", " ").replace(
        "\u3000", " ").replace("\u200b", "").replace("\ufeff", "")
    lines = [re.sub(r"[ \t]+", " ", l).strip() for l in txt.splitlines()]
    return "\n".join(l for l in lines if l).strip()


def build_headers(auth_raw):
    auth_val = (auth_raw or "").strip().strip("'\"").strip()
    auth_val = re.sub(r"(?i)^(cookie|authorization)\s*:\s*", "", auth_val)
    auth_val = auth_val.replace("\r", " ").replace("\n", " ").strip()
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Accept": "application/json, text/plain, */*",
        "Referer": MY_CAMPAIGN_REFERER,
    }
    if auth_val.lower().startswith("bearer "):
        headers["Authorization"] = auth_val
    elif "=" in auth_val:
        headers["Cookie"] = auth_val.rstrip(";").strip()
    elif auth_val:
        headers["Authorization"] = f"Bearer {auth_val}"
    return headers


def extract_campaigns(data):
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("objects", "items", "campaigns", "list", "applies", "rows"):
            val = data.get(key)
            if isinstance(val, list):
                return val
        inner = data.get("data")
        if isinstance(inner, list):
            return inner
        if isinstance(inner, dict):
            return extract_campaigns(inner)
    return []


def normalize_campaign_record(raw):
    if not isinstance(raw, dict):
        return {}
    if isinstance(raw.get("campaign"), dict):
        merged = dict(raw["campaign"])
        # 래퍼에만 있는 상태 필드를 버리지 않는다. status 외 이름
        # (applyStatus/state 등)으로 오면 기존 코드는 전부 버려
        # 선정 건이 상태 확인불가가 됐다(인라이크 의심 원인 중 하나).
        wrapper_statuses = []
        for key, value in raw.items():
            if key == "campaign" or not isinstance(value, (str, int)):
                continue
            if "status" in key.lower() or key.lower() in ("state", "result"):
                wrapper_statuses.append(str(value))
        if wrapper_statuses and not merged.get("_applyStatuses"):
            merged["_applyStatuses"] = wrapper_statuses
        if raw.get("status") and not merged.get("_applyStatus"):
            merged["_applyStatus"] = raw.get("status")
        if raw.get("createdAt") and not merged.get("_appliedAt"):
            merged["_appliedAt"] = raw.get("createdAt")
        # 신청 레코드에만 있는 상태/applies를 버리면 선정 건이 신청중·
        # 미선정으로 남거나 선정 목록에서 빠질 수 있다.
        if isinstance(raw.get("applies"), list) and not merged.get("applies"):
            merged["applies"] = raw.get("applies")
        return merged
    return raw


def fetch_json(session, url):
    if not _same_site_url(url, "https://www.reviewnote.co.kr"):
        mark_stop("error", "리뷰노트 API 주소가 reviewnote.co.kr이 아니어서 중단")
        print("리뷰노트 API 외부 주소 -> 인증 헤더 보호를 위해 중단", flush=True)
        return {}
    if STOP_REQUESTS:
        print("이전 요청 실패로 이번 회차 리뷰노트 요청을 중단합니다.", flush=True)
        return {}
    res = None
    try:
        res = session.get(url, timeout=(15, 90),
                          allow_redirects=False)
    except requests.Timeout as exc:
        mark_stop("timeout", f"목록 API 요청 타임아웃({type(exc).__name__}) 재시도 없이 중단")
        print("목록 API 요청 타임아웃 재시도 없이 중단 -> 이번 회차 중단", flush=True)
        return {}
    except Exception as exc:
        mark_stop("error", f"목록 API 요청 실패({type(exc).__name__})")
        print(f"목록 API 요청 실패({type(exc).__name__}) -> 이번 회차 추가 요청 중단", flush=True)
        return {}
    if res.status_code in (301, 302, 303, 307, 308, 401):
        mark_stop("auth_expired",
                  f"리뷰노트 인증 만료 추정 (HTTP {res.status_code})")
        print(f"목록 API 인증 오류 HTTP {res.status_code} -> 이번 회차 중단. "
              "REVIEWNOTE_AUTH 값을 갱신해 주세요.", flush=True)
        return {}
    if res.status_code == 403:
        mark_stop("restricted", "목록 API 403 제한 감지")
        print("목록 API 403 제한 감지 -> 이번 회차 추가 요청 중단", flush=True)
        return {}
    if res.status_code == 429:
        mark_stop("restricted", "목록 API 429 제한 감지")
        print("목록 API 429 제한 감지 -> 이번 회차 추가 요청 중단", flush=True)
        return {}
    if res.status_code != 200:
        mark_stop("error", f"목록 API HTTP {res.status_code}")
        print(f"목록 API HTTP {res.status_code} -> 이번 회차 추가 요청 중단", flush=True)
        return {}
    try:
        return res.json()
    except Exception:
        mark_stop("error", f"JSON 응답이 아닙니다 (HTTP {res.status_code})")
        print(f"JSON 응답이 아닙니다 (HTTP {res.status_code}, "
              f"Content-Type: {res.headers.get('Content-Type')}) -> 중단",
              flush=True)
        return {}

def extract_profile_metric(raw):
    """프로필 응답(HTML/JSON)에서 노출점수·등급·방문자 추출. 추가 요청 없음."""
    text = clean_text(raw or "")
    metric = {}
    score_m = re.search(r"노출점수\s*([\d.]+)\s*점", text) or \
        re.search(r'"(?:exposureScore|exposure_score|score)"\s*:\s*([\d.]+)', raw or "")
    if score_m:
        metric["exposureScore"] = float(score_m.group(1))
    grade_m = re.search(r"(프리미어|인플루언서|고급|중급|초급|일반)\s*(?:등급)?", text)
    if grade_m:
        metric["grade"] = grade_m.group(1)
    vis_m = re.search(r"방문자\s*([\d,]+)\s*명", text) or \
        re.search(r'"(?:visitorCount|visitors|dailyVisitors)"\s*:\s*([\d,]+)', raw or "")
    if vis_m:
        metric["visitors"] = int(vis_m.group(1).replace(",", ""))
    return metric


def metric_due(now):
    """노출점수는 주 1회(목요일) 갱신. 목요일 아침 회차와 강제 실행에서만 전송."""
    if os.environ.get("REVIEWNOTE_FORCE_RUN", "").strip() == "1":
        return True
    return now.weekday() == 3 and now.hour < 12


def fetch_profile_active_ids(session, profile_url):
    if not profile_url or STOP_REQUESTS:
        return set()
    if not _same_site_url(profile_url, "https://www.reviewnote.co.kr"):
        print("프로필 주소가 reviewnote.co.kr이 아니어서 조회하지 않습니다.",
              flush=True)
        return set()
    time.sleep(DETAIL_REQUEST_DELAY)
    res = None
    try:
        res = session.get(profile_url, timeout=(15, 90),
                          allow_redirects=False)
    except requests.Timeout as exc:
        mark_stop("timeout", f"프로필 조회 타임아웃({type(exc).__name__}) 재시도 없이 중단")
        print("프로필 조회 타임아웃 재시도 없이 중단 -> 중단", flush=True)
        return set()
    except Exception as exc:
        mark_stop("error", f"프로필 조회 실패({type(exc).__name__})")
        print(f"프로필 조회 실패({type(exc).__name__}) -> 이번 회차 추가 요청 중단", flush=True)
        return set()
    if res.status_code != 200:
        mark_stop("restricted" if res.status_code in (403, 429) else "auth_expired" if res.status_code == 401 else "error",
                  f"프로필 조회 HTTP {res.status_code}")
        print(f"프로필 조회 HTTP {res.status_code} -> 이번 회차 추가 요청 중단", flush=True)
        return set()
    _fix_encoding(res)
    global PROFILE_METRIC
    PROFILE_METRIC = extract_profile_metric(res.text)
    if PROFILE_METRIC:
        print(f"프로필 지표 추출: {PROFILE_METRIC}", flush=True)
    else:
        print("프로필 지표 문구 미발견(노출점수·등급·방문자 확인 불가)", flush=True)
    ids = set(re.findall(r"/campaigns/(\d+)", res.text))
    if ids:
        print(f"프로필 진행중 캠페인 ID {len(ids)}건 확인", flush=True)
    return ids

def update_query_params(url, updates):
    """중복 쿼리 파라미터(region=서울&region=경기 등)를 버리지 않는다."""
    parts = urlsplit(url)
    params = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
              if k not in updates]
    params += [(k, str(v)) for k, v in updates.items()]
    return urlunsplit((parts.scheme, parts.netloc, parts.path,
                       urlencode(params), parts.fragment))


def fetch_campaigns_paginated(session, base_url, target_count=TARGET_COUNT,
                              stats=None):
    """선정/신청 목록을 최대 2페이지까지만 읽고 스캔 범위를 기록한다.

    size 계열 파라미터가 없으면 limit=target_count를 명시한다. 기존에는
    파라미터가 이미 있을 때만 크기를 넣어 서버 기본 페이지 크기에 맡겼고,
    수집 상한 50건에 닿아도 정상 완료처럼 보였다. 요청 횟수는 그대로다.
    """
    parts = urlsplit(base_url)
    params = dict(parse_qsl(parts.query, keep_blank_values=True))

    size_key = next(
        (k for k in ("limit", "size", "perPage", "per_page", "count")
         if k in params), None)
    # 후보 API와 같은 v2 목록 규약인 limit을 기본값으로 명시한다.
    first_url = update_query_params(
        base_url, {(size_key or "limit"): target_count})

    collected = []
    seen_ids = set()
    page_sizes = []
    scanned_raw = 0
    duplicate_scanned = 0

    def add_unique(raw_list):
        nonlocal duplicate_scanned
        added = 0
        for raw in raw_list:
            c = normalize_campaign_record(raw)
            if not c:
                continue
            cid = c.get("id") or c.get("title")
            if cid in seen_ids:
                duplicate_scanned += 1
                continue
            seen_ids.add(cid)
            collected.append(c)
            added += 1
        return added

    first_data = fetch_json(session, first_url)
    first_batch = extract_campaigns(first_data)
    page_sizes.append(len(first_batch))
    scanned_raw += len(first_batch)
    add_unique(first_batch)

    if len(collected) < target_count and first_batch:
        page_key = next((k for k in ("page", "pageNum", "pageNumber")
                         if k in params), None)
        offset_key = next((k for k in ("offset", "skip")
                           if k in params), None)
        batch_size = len(first_batch)
        start_page = (int(params[page_key])
                      if page_key and params[page_key].isdigit() else 1)
        start_offset = (int(params[offset_key])
                        if offset_key and params[offset_key].isdigit() else 0)

        for step in range(1, MAX_PAGES):
            if len(collected) >= target_count:
                break
            if page_key:
                next_url = update_query_params(
                    first_url, {page_key: start_page + step})
            elif offset_key:
                next_url = update_query_params(
                    first_url,
                    {offset_key: start_offset + step * batch_size})
            else:
                next_url = update_query_params(
                    first_url, {"page": start_page + step})
            try:
                time.sleep(LIST_PAGE_DELAY)
                data = fetch_json(session, next_url)
                batch = extract_campaigns(data)
            except Exception:
                break
            page_sizes.append(len(batch))
            scanned_raw += len(batch)
            if not batch:
                break
            if add_unique(batch) == 0:
                break

    result = collected[:target_count]
    # 상한과 정확히 같거나 마지막 페이지가 가득 찼으면 뒤 페이지에
    # 선정 건이 더 있을 가능성을 배제할 수 없다. 정상 ok로 숨기지 않는다.
    truncated = bool(
        len(collected) >= target_count
        or (len(page_sizes) >= MAX_PAGES and page_sizes
            and page_sizes[0] > 0 and page_sizes[-1] >= page_sizes[0])
        or (len(page_sizes) > 1 and page_sizes[-1] > 0
            and duplicate_scanned >= page_sizes[-1]))
    # 최신순 목록이라 마지막 쪽이 모두 끝난 건이면 뒤쪽도 지난 건이다.
    if truncated and len(page_sizes) > 1 and page_sizes[-1]:
        tail = collected[-page_sizes[-1]:]
        if all(map_status_label(c) in EXCLUDED_APPLIED_STATUSES
               for c in tail):
            truncated = False
    if stats is not None:
        stats.update({
            "scanned": scanned_raw,
            "unique": len(result),
            "pageSizes": page_sizes,
            "duplicateScanned": duplicate_scanned,
            "truncated": 1 if truncated else 0,
            "target": target_count,
        })
    return result



_MY_CAMPAIGN_MARKERS = {
    "campaign", "리뷰 등록", "등록 완료", "수정하기", "취소",
    "블로그", "인스타그램", "유튜브", "클립", "방문형", "포장", "배송형",
    "오늘 선정 마감",
}


def _my_campaign_status(lines):
    """my_campaign 카드 표식으로 상태를 판정한다.

    - 리뷰 등록(+D-day): 선정되어 리뷰 등록 대기 = 선정(체험중)
    - 신청 N/M: 신청중. 이때의 '취소'는 취소 버튼이라 상태가 아니다.
    - 수정하기/등록 완료: 리뷰 등록 완료 계열
    - 취소만 있음: 취소
    표식이 없으면 빈 값(상태 확인불가)으로 둔다.
    """
    text = "\n".join(lines)
    if "리뷰 등록" in lines:
        return "APPROVED"
    if re.search(r"신청\s*\n?\s*[\d,]+\s*\n?\s*/\s*[\d,]+", text):
        return "APPLIED"
    if "등록 완료" in lines or "수정하기" in lines:
        return "COMPLETE"
    if "취소" in lines:
        return "CANCELED"
    return ""


def parse_my_campaign_cards(raw, today=None):
    """my_campaign HTML/텍스트에서 신청/선정 카드 레코드를 추출한다.

    카드 순서(사용자 확인 화면): #ID, campaign, D-n/신청 N/M/취소 등,
    업체명, 제공, 블로그, 방문형/포장, 0 P. 이미 파싱한 건은 ID 기준
    중복 제거하고, 웹훅 upsert가 기존 행을 갱신만 하게 한다.
    """
    if today is None:
        today = get_kst_now().date()
    text = clean_text(raw or "")
    if "#" not in text:
        # 서버 렌더링이 없고 RSC 스크립트에만 데이터가 있는 경우 대비
        text = clean_text(html.unescape(raw or "").replace("\\u0023", "#"))
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    starts = [i for i, l in enumerate(lines)
              if re.fullmatch(r"#\d{5,}", l)]
    records = []
    seen = set()
    for pos, start in enumerate(starts):
        end = starts[pos + 1] if pos + 1 < len(starts) else len(lines)
        card = lines[start:end]
        cid = card[0][1:]
        if cid in seen:
            continue
        seen.add(cid)
        status = _my_campaign_status(card)
        # 업체명·제공: 표식/숫자 줄을 뺀 첫 두 줄
        content = []
        skip_next_numbers = False
        for line in card[1:]:
            if line in _MY_CAMPAIGN_MARKERS:
                continue
            if re.fullmatch(r"D-\d+|D-DAY|\d+\s*일 남음|오늘 선정 마감", line):
                continue
            if line == "신청":
                skip_next_numbers = True
                continue
            if skip_next_numbers and re.fullmatch(r"[\d,]+|/\s*[\d,]+", line):
                continue
            skip_next_numbers = False
            if re.fullmatch(r"[\d,]+\s*P", line):
                continue
            content.append(line)
        title = content[0] if content else ""
        if not title:
            continue
        offer = content[1] if len(content) > 1 else ""
        record = {
            "id": int(cid),
            "title": title,
            "offer": offer,
            "channel": "BLOG" if "블로그" in card else "",
            "_applyStatus": status,
            "_source": "my_campaign",
        }
        dday = next((re.fullmatch(r"D-(\d+)", l) for l in card
                     if re.fullmatch(r"D-\d+", l)), None)
        if dday and status == "APPROVED":
            record["reviewEndAt"] = (
                today + timedelta(days=int(dday.group(1)))).isoformat()
        apply_m = re.search(
            r"신청\s*\n\s*([\d,]+)\s*\n\s*/\s*([\d,]+)",
            "\n".join(card))
        if apply_m:
            record["applicantCount"] = int(apply_m.group(1).replace(",", ""))
            record["recruitCount"] = int(apply_m.group(2).replace(",", ""))
        records.append(record)
    return records


def fetch_my_campaign(session, stats=None):
    """my_campaign 페이지를 1회만 읽어 신청/선정 카드를 반환한다.

    기존 신청 API 최대 2페이지보다 요청이 적고, 페이지 중복으로 인한
    coverage_warning도 생기지 않는다. 카드가 0건이면 로그인/구조 문제로
    보고 중단 신호를 남긴다(신청 0건으로 단정하지 않음).
    """
    if STOP_REQUESTS:
        return []
    res = None
    try:
        res = session.get(MY_CAMPAIGN_URL, timeout=(15, 90),
                          allow_redirects=False)
    except requests.Timeout as exc:
        mark_stop("timeout", f"my_campaign 타임아웃({type(exc).__name__})")
        return []
    except Exception as exc:
        mark_stop("error", f"my_campaign 요청 실패({type(exc).__name__})")
        return []
    if res.status_code in (301, 302, 303, 307, 308, 401):
        mark_stop("auth_expired",
                  f"my_campaign 인증 만료 추정 (HTTP {res.status_code})")
        return []
    if res.status_code in (403, 429):
        mark_stop("restricted", f"my_campaign HTTP {res.status_code} 제한 감지")
        return []
    if res.status_code != 200:
        mark_stop("error", f"my_campaign HTTP {res.status_code}")
        return []
    _fix_encoding(res)
    records = parse_my_campaign_cards(res.text)
    if stats is not None:
        stats.update({"scanned": len(records), "unique": len(records),
                      "pageSizes": [len(records)], "duplicateScanned": 0,
                      "truncated": 0, "target": TARGET_COUNT})
    if not records:
        mark_stop("error", "my_campaign 카드 0건(로그인/페이지 구조 확인 필요)")
    return records

def fetch_campaign_detail_once(session, cid):
    if not cid:
        return {}, "no-id"

    from urllib.parse import quote as _quote
    url = ("https://www.reviewnote.co.kr/api/campaign?id="
           + _quote(str(cid), safe=""))
    time.sleep(DETAIL_REQUEST_DELAY)
    try:
        res = session.get(url, timeout=(15, 90),
                          allow_redirects=False)
    except requests.Timeout as exc:
        return {}, f"TIMEOUT({type(exc).__name__})"
    except Exception as exc:
        return {}, f"ERR({type(exc).__name__})"
    if res.status_code == 200:
        try:
            data = res.json()
        except Exception:
            return {}, "BADJSON"
        if isinstance(data, dict):
            inner = data.get("data") if isinstance(data.get("data"), dict) else data
            if isinstance(inner, dict) and inner:
                return inner, "200"
    if res.status_code in (301, 302, 303, 307, 308):
        return {}, "401"
    return {}, str(res.status_code)


def extract_contact(obj):
    if not isinstance(obj, dict):
        return ""
    for key in CONTACT_FIELD_KEYS:
        val = str(obj.get(key) or "").strip()
        if val:
            return val
    for key in ("reservationGuide", "visitGuide", "guide", "notice", "description", "mission"):
        val = str(obj.get(key) or "")
        if val:
            m = re.search(
                r"(?:010|011|016|017|018|019|02|031|032|033|041|042|043|044|051|052|053|054|055|061|062|063|064|070|050\d)[-\s.)]?\d{3,4}[-\s.]?\d{4}",
                val,
            )
            if m:
                return re.sub(r"\s+", "", m.group(0))
    return ""


_CLOCK_TIME_RE = re.compile(
    r"(?:오전|오후)\s*\d{1,2}(?:\s*시(?:\s*\d{1,2}\s*분)?|:\d{2})"
    r"|\d{1,2}:\d{2}|\d{1,2}\s*시(?:\s*\d{1,2}\s*분)?")
_GUIDE_LIKE_TIME_KEYS = {
    "scheduleInformation", "timeGuide", "visitGuide",
    "reservationGuide", "guide", "notice", "description",
}


def has_clock_time(text):
    return bool(_CLOCK_TIME_RE.search(str(text or "")))


def extract_available_time(obj):
    if not isinstance(obj, dict):
        return ""

    # 목록 응답이 schedule 등 중첩 객체에 시간을 담는 경우까지 본다
    # (추가 접속 없이 이미 받은 응답만 탐색, 시간 확보율 개선).
    _nested = [v for v in obj.values() if isinstance(v, dict)]
    if _nested:
        _merged = dict(obj)
        for _sub in _nested:
            for _k, _v in _sub.items():
                _merged.setdefault(_k, _v)
        obj = _merged
    days = str(obj.get("possibleDays") or "").strip()
    impossible = str(obj.get("impossibleDays") or "").strip()

    candidates = []  # (시계 표기 여부, 가이드성 필드 여부, 텍스트)
    for key in TIME_FIELD_KEYS:
        val = obj.get(key)
        if isinstance(val, list):
            val = ", ".join(str(x).strip() for x in val if str(x).strip())
        if not isinstance(val, str):
            continue
        text = re.sub(r"<[^>]+>", " ", val)
        text = re.sub(r"\s+", " ", text).strip()
        if not text:
            continue
        if key in _GUIDE_LIKE_TIME_KEYS:
            matches = re.findall(
                r"[^.。\n]*(?:오전|오후|\d{1,2}\s*시|\d{1,2}:\d{2})[^.。\n]*",
                text,
            )
            if not matches:
                # 시계 표기 없는 가이드 문장(예약 안내 등)은 시간이 아니다.
                continue
            text = " / ".join(m.strip() for m in matches[:2])
        candidates.append((has_clock_time(text),
                           key in _GUIDE_LIKE_TIME_KEYS, text))

    # 시계 표기가 있는 값을 최우선, 그다음 명시 시간 필드 순으로 고른다.
    candidates.sort(key=lambda item: (not item[0], item[1]))
    if candidates:
        combined = candidates[0][2]
        if days and days not in combined:
            combined = f"{days} {combined}".strip()
        if impossible:
            combined = f"{combined} (불가: {impossible})"
        return combined[:120]

    if days:
        return f"{days} (불가: {impossible})" if impossible else days
    return ""


# 캠페인 하단 체험 가이드 블록 표식(2026-12-23 삼정집 사례).
# 상세 응답의 어느 키·중첩 객체에 있든 이 표식이 있는 문자열에서
# 하단 블록을 원문 그대로 뽑는다. 포스팅 가이드 구간은 섞지 않는다.
_BOTTOM_GUIDE_MARKER_RE = re.compile(
    r"필수['‘’\"“”]?\s*가이드\s*라인|업체\s*특징|운영\s*정보")
_BOTTOM_GUIDE_HEADING_RE = re.compile(
    r"^(?:\d+\s*[.)]\s*)?['‘’\"“”]?\s*(?:필수['‘’\"“”]?\s*가이드\s*라인|"
    r"업체\s*특징|운영\s*정보|체험\s*가이드|방문\s*가이드)"
    r"\s*['‘’\"“”]?\s*[:：]?$")
_POSTING_HEADING_RE = re.compile(
    r"^<?\s*(?:포스팅\s*가이드|리뷰\s*작성\s*가이드|작성\s*가이드|"
    r"블로그\s*가이드)\s*>?\s*[:：]?$")


def has_bottom_guide(text):
    return bool(_BOTTOM_GUIDE_MARKER_RE.search(str(text or "")))


def _bottom_guide_section(raw):
    """하단 블록(필수 가이드 라인·업체 특징·운영 정보)만 원문으로.

    표식이 없으면 빈 문자열. 블록 앞의 방문 고지 줄(✓매장 방문 시
    리뷰노트 체험단임을 사전 고지...)은 함께 살리고, 포스팅 가이드
    제목 줄부터는 잘라 체험 가이드와 섞지 않는다.
    """
    cleaned = clean_text(raw)
    if not has_bottom_guide(cleaned):
        return ""
    lines = cleaned.splitlines()
    start = None
    for i, line in enumerate(lines):
        if _BOTTOM_GUIDE_HEADING_RE.match(line.strip()) or (
                _BOTTOM_GUIDE_MARKER_RE.search(line)
                and len(line) <= 40):
            start = i
            break
    if start is None:
        return ""
    # 바로 앞 고지 줄(체험단 사전 고지 등)까지 포함한다.
    while start > 0 and re.search(
            r"체험단임을|사전\s*고지|매장\s*방문\s*시", lines[start - 1]):
        start -= 1
    end = len(lines)
    for j in range(start + 1, len(lines)):
        if _POSTING_HEADING_RE.match(lines[j].strip()):
            end = j
            break
    section = "\n".join(lines[start:end]).strip()
    return section if has_bottom_guide(section) else ""


def _walk_guide_strings(obj):
    if isinstance(obj, dict):
        for v in obj.values():
            yield from _walk_guide_strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk_guide_strings(v)
    elif isinstance(obj, str) and obj.strip():
        yield obj


def merge_guide_text(old, new):
    """기존 가이드에 하단 블록이 없으면 새 블록을 앞에 붙인다."""
    old = str(old or "").strip()
    new = str(new or "").strip()
    if not new:
        return old
    if not old:
        return new
    norm_old = re.sub(r"\s+", "", old)
    if re.sub(r"\s+", "", new) in norm_old:
        return old
    if has_bottom_guide(new) and not has_bottom_guide(old):
        return (new + "\n\n" + old)[:2000]
    return old


def extract_business_guide(obj, detail=None):
    parts = []
    seen = set()

    for source in (obj, detail or {}):
        if not isinstance(source, dict):
            continue
        for key in GUIDE_FIELD_KEYS:
            cleaned = clean_text(source.get(key))
            if not cleaned:
                continue
            norm = re.sub(r"\s+", "", cleaned)
            if norm in seen:
                continue
            seen.add(norm)
            parts.append(cleaned)

    # 고정 키에 없거나 중첩 객체에 있는 하단 블록을 전 문자열에서
    # 찾아 원문 그대로 앞에 붙인다(요약·의역 금지).
    bottom = ""
    for source in (detail or {}, obj):
        if not isinstance(source, (dict, list)):
            continue
        for raw in _walk_guide_strings(source):
            section = _bottom_guide_section(raw)
            if section and len(section) > len(bottom):
                bottom = section
        if bottom:
            break
    if bottom:
        joined_norm = re.sub(r"\s+", "", "\n".join(parts))
        if re.sub(r"\s+", "", bottom) not in joined_norm:
            parts.insert(0, bottom)
    if not parts:
        return ""
    return "\n\n".join(parts)[:2000]


# 상세까지 열었는데 가이드가 원래 없는 경우의 사유 표기.
# '미확인(' 형태를 포함해 시트 자리표시 판정에 걸리게 한다
# (실제 가이드가 오면 덮어쓸 수 있어야 하므로).
GUIDE_ABSENT_REASON = "체험 가이드 미표시·미확인(상세에 없음)"


def extract_keywords(obj, detail=None, guide_text=""):
    tokens = []
    seen = set()

    def add_token(val):
        text = clean_text(val)
        if not text:
            return
        for part in re.split(r"[,/\n]+", text):
            item = part.strip().lstrip("#").strip()
            if item and len(item) <= 40 and item not in seen:
                seen.add(item)
                tokens.append(item)

    for source in (obj, detail or {}):
        if not isinstance(source, dict):
            continue
        for key in KEYWORD_FIELD_KEYS:
            val = source.get(key)
            if not val:
                continue
            if isinstance(val, list):
                for entry in val:
                    if isinstance(entry, dict):
                        add_token(entry.get("name") or entry.get("keyword") or entry.get("text") or "")
                    else:
                        add_token(str(entry))
            elif isinstance(val, dict):
                for v in val.values():
                    add_token(str(v))
            else:
                add_token(str(val))

    if not tokens and guide_text:
        hashtags = re.findall(r"#([가-힣a-zA-Z0-9_]+)", guide_text)
        for tag in hashtags:
            add_token(tag)

        for m in re.finditer(
            r"(?:필수\s*키워드|메인\s*키워드|제목\s*키워드|주\s*키워드|사용\s*키워드|키워드\s*정보)[^\n:：]*[:：]?\s*([^\n]+)",
            guide_text,
        ):
            cand = m.group(1).strip()
            if cand and not cand.startswith("("):
                add_token(cand)

        bracket_m = re.search(r"\[([가-힣a-zA-Z0-9\s,/]+맛집[^\]]*)\]", guide_text)
        if bracket_m:
            add_token(bracket_m.group(1))

    return ", ".join(tokens)[:300]


_SELECTED_APPLY_STATUSES = {
    "APPROVED", "SELECTED", "SELECT", "REVIEW", "WIN", "WON",
    # 2026-12-21 22:21 파싱 실측: 상태 확인불가 11건의 원본토큰이
    # PROGRESS였고, 사용자 my_campaign 목록의 리뷰 등록+D-day 건
    # (인라이크 #1590689 D-13 등)이 그 안에 있었다. 신청중 건
    # (곰달래·248그릴)은 별도 토큰이라 섞이지 않는다.
    "PROGRESS",
    "선정", "선정완료", "체험중", "당첨",
}
_PENDING_APPLY_STATUSES = {
    "APPLY", "APPLIED", "WAIT", "WAITING", "PENDING", "READY",
    "신청", "신청중", "선정대기", "대기",
}
_COMPLETE_APPLY_STATUSES = {
    "COMPLETE", "COMPLETED", "DONE", "등록완료", "리뷰등록완료", "완료",
}
_EXCLUDED_APPLY_STATUSES = {
    "REJECTED", "FAIL", "FAILED", "CANCELED", "CANCELLED", "CANCEL",
    "미선정", "취소", "취소완료",
}


def raw_apply_statuses(campaign):
    """신청 상태 후보를 전부 모은다(대소문자·applies 중첩 차이 흡수)."""
    values = []
    if not isinstance(campaign, dict):
        return values
    # 신청 레코드에 상태가 따로 있으면 캠페인 자체의 status는 보지 않는다.
    # 캠페인의 SELECT는 '선정 진행 단계'라 신청중 건이 선정으로 바뀐다.
    own_status = campaign.get("_applyStatus") or campaign.get("applyStatus")
    for key in (("_applyStatus", "applyStatus") if own_status
                else ("_applyStatus", "applyStatus", "status")):
        value = str(campaign.get(key) or "").strip().upper()
        if value and value not in values:
            values.append(value)
    for value in campaign.get("_applyStatuses") or []:
        value = str(value or "").strip().upper()
        if value and value not in values:
            values.append(value)
    applies = campaign.get("applies")
    if isinstance(applies, list):
        for apply_item in applies:
            if not isinstance(apply_item, dict):
                continue
            value = str(apply_item.get("status") or "").strip().upper()
            if value and value not in values:
                values.append(value)
    return values


def map_status_label(campaign, profile_active_ids=None):
    cid_str = str(campaign.get("id") or "").strip()
    statuses = set(raw_apply_statuses(campaign))
    # 같은 캠페인이 신청 목록과 선정 목록에 서로 다른 상태로 잡히면
    # 더 진행된 상태를 우선한다. 기존에는 applies[0] 또는 status 하나만
    # 봐서 선정 건이 신청중/미선정으로 남을 수 있었다.
    if statuses & _COMPLETE_APPLY_STATUSES:
        return "등록완료"
    if "PROGRESS" in statuses and not (
            statuses & (_SELECTED_APPLY_STATUSES - {"PROGRESS"})):
        # PROGRESS에는 리뷰 등록 대기(선정)뿐 아니라 등록 후 수정하기
        # 건도 섞일 수 있다. 리뷰 마감일이 이미 지났으면 등록완료로,
        # 마감일이 남아 있거나 없으면 선정(체험중)으로 본다.
        review_end = format_date(
            campaign.get("reviewEndAt")
            or campaign.get("extendedReviewEndAt"))
        if review_end and review_end < get_kst_now().strftime("%Y-%m-%d"):
            return "등록완료"
        return "선정(체험중)"
    if statuses & _SELECTED_APPLY_STATUSES:
        if "REVIEW" in statuses and not (
                statuses & (_SELECTED_APPLY_STATUSES - {"REVIEW"})):
            return "선정(리뷰등록)"
        return "선정(체험중)"
    if statuses & _PENDING_APPLY_STATUSES:
        return "신청중"
    if statuses & {"REJECTED", "FAIL", "FAILED", "미선정"}:
        return "미선정"
    if statuses & {"CANCELED", "CANCELLED", "CANCEL", "취소", "취소완료"}:
        return "취소"
    if cid_str and profile_active_ids and cid_str in profile_active_ids:
        return "선정(체험중)"
    return ""


def is_selected_campaign(campaign, profile_active_ids=None):
    """선정 목록 레코드를 블로그/릴스 선정 행으로 보낼지 판정한다.

    기존에는 applies 안에 정확히 대문자 APPROVED가 있을 때만 통과시켜
    selected/review/소문자 approved 같은 표기 차이를 전부 버렸다.
    명시 상태가 아예 없으면 선정 전용 목록에서 온 레코드라는 기존
    전제를 유지하고, 명시 상태가 있으면 선정 상태일 때만 통과시킨다.
    """
    label = map_status_label(campaign, profile_active_ids)
    if label.startswith("선정"):
        return True
    return not raw_apply_statuses(campaign)


def _status_rank(campaign):
    label = map_status_label(campaign)
    if label == "등록완료":
        return 5
    if label.startswith("선정"):
        return 4
    if label == "신청중":
        return 3
    if label in EXCLUDED_APPLIED_STATUSES:
        return 1
    return 0


def merge_campaign_records(base, extra):
    """같은 캠페인의 신청/선정 레코드를 합치되 진행된 상태를 보존한다."""
    merged = dict(base or {})
    for key, value in (extra or {}).items():
        if key == "applies":
            continue
        if value not in (None, "", [], {}):
            merged[key] = value
    applies = []
    seen = set()
    for source in (base or {}, extra or {}):
        raw_applies = source.get("applies")
        if not isinstance(raw_applies, list):
            continue
        for apply_item in raw_applies:
            if not isinstance(apply_item, dict):
                continue
            marker = (
                str(apply_item.get("id") or ""),
                str(apply_item.get("status") or "").upper(),
            )
            if marker in seen:
                continue
            seen.add(marker)
            applies.append(apply_item)
    if applies:
        merged["applies"] = applies
    # _applyStatus/status는 더 진행된 쪽을 남긴다. 선정 레코드가 뒤에
    # 와도 신청 목록의 옛 미선정 상태가 선정 상태를 덮지 못하게 한다.
    if _status_rank(extra or {}) >= _status_rank(base or {}):
        for key in ("_applyStatus", "applyStatus", "status"):
            if (extra or {}).get(key):
                merged[key] = extra[key]
    else:
        for key in ("_applyStatus", "applyStatus", "status"):
            if (base or {}).get(key):
                merged[key] = base[key]
    return merged


def merge_applied_and_selected(applied_raw, selected_campaigns):
    merged_by_id = {}
    order = []
    for campaign in list(applied_raw or []) + list(selected_campaigns or []):
        if not isinstance(campaign, dict):
            continue
        cid = campaign.get("id") or campaign.get("title")
        if not cid:
            continue
        key = str(cid)
        if key not in merged_by_id:
            merged_by_id[key] = dict(campaign)
            order.append(key)
        else:
            merged_by_id[key] = merge_campaign_records(
                merged_by_id[key], campaign)
    return [merged_by_id[key] for key in order]


def parse_region(c):
    city = _s(c.get("city"))
    sido_obj = c.get("sido")
    sido_name = _s(sido_obj.get("name")) if isinstance(sido_obj, dict) else ""
    return f"{city} {sido_name}".strip()


CANDIDATE_LIST_API = "https://www.reviewnote.co.kr/api/v2/campaigns"
CANDIDATE_MAX_PAGES = 4  # 지역 묶음 4개, 묶음당 1쪽
# 2026-12-29: 전국 목록 112건 중 우리 지역은 13건뿐이라 화면의 지역
# 선택과 같은 city·gugunSelected로 받는다(구 번호는 /api/v2/sidos 기준).
# 부평 184, 계양 174, 서해 307 / 강서 139, 영등포 149 /
# 부천 115, 김포 109, 고양 84. 회차마다 묶음을 바꿔 양이 많은 곳을 나눈다.
CANDIDATE_REGION_QUERIES = (
    (("인천", "184|174|307"), ("서울", "139"), ("서울", "149"),
     ("경기", "115|109|84")),
    (("인천", "184|174|307"), ("서울", "139|149"), ("경기", "115"),
     ("경기", "109|84")),
)
CANDIDATE_ORDER = "popular"
CANDIDATE_MAX_RATIO = 40
CANDIDATE_PAGE_SIZE = 96
CANDIDATE_MIN_PAGE_SIZE = 96
CANDIDATE_DEFAULT_PAGE_SIZE = 16
CANDIDATE_CHANNEL = "BLOG"
CANDIDATE_SORT = "VISIT"
CANDIDATE_PAGE_DELAY = 10.0

# 후보 수집 범위 진단. main()이 parseStatus counts에 그대로 실어
# 시트 '조회 기록'에 남긴다. 후보 0건/추가 0건만 보고 정상으로
# 오인하지 않도록, 실제로 몇 건을 어떤 기준으로 걸렀는지 남긴다.
CANDIDATE_COVERAGE = {}


def _reset_candidate_coverage():
    CANDIDATE_COVERAGE.clear()
    CANDIDATE_COVERAGE.update({
        "candidatePagesRequested": 0,
        "candidatePage0Size": 0,
        "candidatePage1Size": 0,
        "candidateNonFoodExcluded": 0,
        "candidatePassed": 0,
        "candidateScanned": 0,
        "candidateUniqueScanned": 0,
        "candidateDuplicateScanned": 0,
        "candidatePage1DuplicateScanned": 0,
        "candidateAppliedExcluded": 0,
        "candidateChannelExcluded": 0,
        "candidateSortExcluded": 0,
        "candidateDeadlinePassedExcluded": 0,
        "candidateIncludedRegionScanned": 0,
        "candidateCapitalRegionScanned": 0,
        "candidateExcludedRegionScanned": 0,
        "candidateOutsideRegionScanned": 0,
        "candidateApplicantMissing": 0,
        "candidateIncludedBelowThreshold": 0,
        "candidateCapitalBelowThreshold": 0,
        "candidateMain": 0,
        "candidateRecommendation": 0,
        "candidateApplicants400": 0,
        "candidateTotalAvailable": 0,
        "candidateCoverageComplete": 0,
        "candidateCoverageWarning": 0,
    })
    return CANDIDATE_COVERAGE


_reset_candidate_coverage()
CANDIDATE_COVERAGE_REASON = ""


def validate_candidate_list_url(url):
    """후보 목록 요청의 불변조건 검증.

    channel/sort/limit 중 하나라도 빠지거나 limit이 줄면 수집 범위가
    조용히 축소되므로, 요청 전에 실패시켜 정상 수집으로 기록되지
    않게 한다. 반환값은 (정상 여부, 사유).
    """
    parts = urlsplit(url or "")
    if (parts.scheme != "https" or parts.netloc != "www.reviewnote.co.kr"
            or parts.path != "/api/v2/campaigns"):
        return False, "후보 목록 API 주소 불일치"
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    params = {}
    for key, value in pairs:
        if key in params:
            return False, f"후보 목록 쿼리 중복({key})"
        params[key] = value
    if set(params) != {"page", "channel", "city", "gugunSelected", "s",
                       "sort", "coord", "limit"}:
        return False, "후보 목록 쿼리 누락/추가"
    if (params["city"], params["gugunSelected"]) not in {
            q for group in CANDIDATE_REGION_QUERIES for q in group}:
        return False, "후보 목록 지역 값 오류"
    if params["channel"] != CANDIDATE_CHANNEL:
        return False, "후보 목록 channel=BLOG 아님"
    if params["sort"] != CANDIDATE_SORT:
        return False, "후보 목록 sort=VISIT 아님"
    page = _to_int(params["page"])
    limit = _to_int(params["limit"])
    if page != 0:
        return False, "후보 목록 page 범위 오류"
    if limit is None or limit < CANDIDATE_MIN_PAGE_SIZE:
        return False, f"후보 목록 limit {limit} < {CANDIDATE_MIN_PAGE_SIZE}"
    return True, ""


def candidate_slot(kst_now=None):
    """이번 회차 번호(0~3). 실행 창 밖이면 0."""
    now = kst_now or get_kst_now()
    times = (REVIEWNOTE_SCHEDULE_WEEKEND_KST if now.weekday() >= 5
             else REVIEWNOTE_SCHEDULE_WEEKDAY_KST)
    now_minutes = now.hour * 60 + now.minute
    for slot, (hour, minute) in enumerate(times):
        start = hour * 60 + minute
        if start <= now_minutes < start + REVIEWNOTE_SCHEDULE_WINDOW_MINUTES:
            return slot
    return 0


def build_candidate_list_url(city, guguns):
    """검증된 후보 목록 URL만 만든다. 상수가 바뀌어도 여기서 걸린다."""
    url = CANDIDATE_LIST_API + "?" + urlencode([
        ("channel", CANDIDATE_CHANNEL),
        ("city", city),
        ("gugunSelected", guguns),
        ("s", CANDIDATE_ORDER),
        ("sort", CANDIDATE_SORT),
        ("coord", ""),
        ("limit", CANDIDATE_PAGE_SIZE),
        ("page", 0),
    ])
    ok, reason = validate_candidate_list_url(url)
    if not ok:
        raise ValueError(reason)
    return url


def _candidate_total_available(data):
    """응답 메타데이터에 전체 건수가 있으면 읽는다. 없으면 0."""
    if not isinstance(data, dict):
        return 0
    for key in ("totalCount", "totalElements", "total_count", "total"):
        value = _to_int(data.get(key))
        if value is not None and value >= 0:
            return value
    inner = data.get("data")
    if isinstance(inner, dict):
        return _candidate_total_available(inner)
    return 0


EXCLUDED_REGION_TOKENS = [
    "종로", "용산", "천호", "광진", "성북", "동작", "서초", "강남구",
    "은평", "연수", "송도", "강화", "미추홀", "남동", "영종", "검단",
    "원미",
]
EXCLUDED_REGION_TOKENS += ["주안", "용현", "학익", "구월", "간석", "만수",
                           "동춘", "옥련", "운서", "당하", "논현", "상동",
                           "중동", "춘의", "심곡", "강남"]


def candidate_region_kind(c):
    """(종류, 지역표기) 반환. 종류: 포함/추천/제외/지역밖.

    목록 카드의 city(서울/경기/인천)와 sido.name(강서구/부천시/계양구)
    만으로 판정한다. 상세 접속은 하지 않는다.
    """
    city = _s(c.get("city"))
    sido_obj = c.get("sido")
    sido = _s(sido_obj.get("name")) if isinstance(sido_obj, dict) else ""
    region = f"{city} {sido}".strip()
    if any(tok in sido for tok in EXCLUDED_REGION_TOKENS):
        return "제외", region
    if city == "서울" and any(tok in sido for tok in ("강서", "영등포")):
        return "포함", region
    if city == "경기" and any(tok in sido for tok in ("부천", "김포", "고양")):
        return "포함", region
    if city == "인천":
        return "포함", region
    if city in ("서울", "경기", "인천"):
        return "추천", region
    return "지역밖", region


def _candidate_status(kind, applicants, ratio):
    """수집 단계 상태. 보고 기준보다 좁게 걸러 후보를 잃지 않는다."""
    if kind == "포함":
        if ratio >= 5 or applicants >= 300:
            return "후보"
        if ratio >= 3:
            return "추천(포함지역 3:1~5:1)"
        return ""
    if kind == "추천":
        if applicants >= 400:
            return "추천(신청 400명 이상)"
        if ratio >= 20:
            return "추천(지역 밖 고경쟁률)"
        return ""
    return ""


def fetch_candidates(session, applied_ids, slot=None):
    """지역별 목록 API 최대 4회에서 후보를 뽑는다. 상세 접속 없음.

    이미 신청·선정한 캠페인(applied_ids)은 제외한다. 실패하면
    fetch_json이 중단 표시를 세우고 빈 목록을 돌려준다(재시도 없음).
    수집 범위와 탈락 사유는 CANDIDATE_COVERAGE에 남긴다.
    """
    global CANDIDATE_COVERAGE_REASON
    stats = _reset_candidate_coverage()
    if slot is None:
        slot = candidate_slot()
    queries = CANDIDATE_REGION_QUERIES[slot % len(CANDIDATE_REGION_QUERIES)]
    CANDIDATE_COVERAGE_REASON = ""
    candidates = []
    fallback = None
    fallback_key = None
    seen = set()
    page_sizes = []

    non_food = 0
    for page, (city, guguns) in enumerate(queries[:CANDIDATE_MAX_PAGES]):
        if STOP_REQUESTS:
            break
        if page:
            time.sleep(CANDIDATE_PAGE_DELAY)
        try:
            url = build_candidate_list_url(city, guguns)
        except ValueError as exc:
            stats["candidateCoverageWarning"] = 1
            CANDIDATE_COVERAGE_REASON = f"후보 수집 범위 경고: {exc}"
            mark_stop("error", CANDIDATE_COVERAGE_REASON)
            print(CANDIDATE_COVERAGE_REASON + " -> 후보 요청 중단", flush=True)
            break

        stats["candidatePagesRequested"] += 1
        data = fetch_json(session, url)
        if STOP_REQUESTS:
            break
        batch = extract_campaigns(data)
        page_sizes.append(len(batch))
        stats[f"candidatePage{page}Size"] = len(batch)
        stats["candidateScanned"] += len(batch)
        total_available = _candidate_total_available(data)
        if total_available:
            stats["candidateTotalAvailable"] = total_available
        if not batch:
            continue

        for raw in batch:
            c = normalize_campaign_record(raw)
            cid = c.get("id")
            if not cid:
                continue
            cid = str(cid)
            if cid in seen:
                stats["candidateDuplicateScanned"] += 1
                if page == 1:
                    stats["candidatePage1DuplicateScanned"] += 1
                continue
            seen.add(cid)
            stats["candidateUniqueScanned"] += 1
            if cid in applied_ids:
                stats["candidateAppliedExcluded"] += 1
                continue
            # 블로그 방문형만. 배송형·기자단·클립/릴스/인스타 제외.
            if str(c.get("channel") or "").upper() != CANDIDATE_CHANNEL:
                stats["candidateChannelExcluded"] += 1
                continue
            if str(c.get("sort") or "").upper() != CANDIDATE_SORT:
                stats["candidateSortExcluded"] += 1
                continue
            # 신청 마감 경과 제외: 종료 문구(_is_closed_text)와
            # apply_end 날짜 비교를 목록 단계에서 함께 본다.
            # 날짜 미확인 후보는 기존대로 포함한다(사유 표시).
            _apply_end0 = _end_date_from_obj(
                c, ("applyend", "applicationend", "recruitend"),
                exclude=("review",))
            if _is_closed_text(
                    _s(c.get("title")) + " "
                    + _s(c.get("offer") or c.get("benefit"))) \
                    or _apply_deadline_passed(_apply_end0):
                stats["candidateDeadlinePassedExcluded"] += 1
                continue

            kind, region = candidate_region_kind(c)
            if kind == "포함":
                stats["candidateIncludedRegionScanned"] += 1
            elif kind == "추천":
                stats["candidateCapitalRegionScanned"] += 1
            elif kind == "제외":
                stats["candidateExcludedRegionScanned"] += 1
                continue
            else:
                stats["candidateOutsideRegionScanned"] += 1
                continue

            if is_non_food(_s(c.get("title")),
                           _s(c.get("offer") or c.get("benefit"))):
                non_food += 1
                continue

            applicants = _to_int(c.get("applicantCount"))
            recruit = _to_int(c.get("infNum"))
            if applicants is None:
                stats["candidateApplicantMissing"] += 1
                # 플랫폼별 최소 1건 후보로만 보관한다. 본/추천 기준을
                # 충족한 후보가 있으면 이 fallback은 버린다.
                key = (-1, -1, len(_s(c.get("offer") or c.get("benefit"))))
                if fallback is None or key > fallback_key:
                    fallback = (c, cid, region, 0, recruit)
                    fallback_key = key
                continue

            ratio = applicants / recruit if recruit else (
                999.0 if applicants >= 300 else 0.0)
            status = _candidate_status(kind, applicants, ratio)
            if not status and kind == "포함" and is_easy_gem(
                    f"{region} {_s(c.get('title'))}",
                    _s(c.get("offer") or c.get("benefit")),
                    applicants, recruit):
                status = "추천(당첨 쉬움·제공 좋음)"
            if not status:
                if kind == "포함":
                    stats["candidateIncludedBelowThreshold"] += 1
                else:
                    stats["candidateCapitalBelowThreshold"] += 1
                key = (applicants, ratio,
                       len(_s(c.get("offer") or c.get("benefit"))))
                if fallback is None or key > fallback_key:
                    fallback = (c, cid, region, applicants, recruit)
                    fallback_key = key
                continue

            # 목록 응답에 이미 있는 리뷰 마감·시간·가이드·키워드·연락처를
            # 버리지 않는다(추가 요청 없음). 없으면 확인 불가로 둔다.
            guide_text = extract_business_guide(c)
            candidates.append(candidate_item(
                {
                    "campaignId": cid,
                    "link": f"https://www.reviewnote.co.kr/campaigns/{cid}",
                    "region": region,
                    "name": _s(c.get("title")),
                    "offer": _s(c.get("offer") or c.get("benefit")
                                or c.get("provide")),
                    "applicants": applicants,
                    "recruit": recruit,
                    "contact": extract_contact(c),
                    "businessGuide": guide_text,
                    "keywords": extract_keywords(c, guide_text=guide_text),
                    **sheet_fill_fields_from_obj(
                        c, _s(c.get("title"))),
                    "possibleDays": str(c.get("possibleDays") or "").strip(),
                    "announceAt": _announce_at_from_obj(c),
                },
                status=status,
                possible_time=extract_available_time(c) or "확인 불가",
                apply_end=_end_date_from_obj(
                    c, ("applyend", "applicationend", "recruitend"),
                    exclude=("review",)),
                review_end=_end_date_from_obj(
                    c, ("reviewend", "extendedreviewend"),
                    exclude=("apply",)),
                impossible_days=str(c.get("impossibleDays") or "").strip(),
                applied_checked=not PUBLIC_ONLY,
            ))

    # 기준 충족 후보가 하나도 없을 때만 플랫폼별 최소 1건을 남긴다.
    # 금액·경쟁률이 애매한 건을 본 리스트로 올리지는 않는다.
    if not candidates and fallback is not None and not STOP_REQUESTS:
        c, cid, region, applicants, recruit = fallback
        guide_text = extract_business_guide(c)
        candidates.append(candidate_item(
            {
                "campaignId": cid,
                "link": f"https://www.reviewnote.co.kr/campaigns/{cid}",
                "region": region,
                "name": _s(c.get("title")),
                "offer": _s(c.get("offer") or c.get("benefit")
                            or c.get("provide")),
                "applicants": applicants,
                "recruit": recruit,
                "contact": extract_contact(c),
                "businessGuide": guide_text,
                "keywords": extract_keywords(c, guide_text=guide_text),
                **sheet_fill_fields_from_obj(
                    c, _s(c.get("title"))),
                "possibleDays": str(c.get("possibleDays") or "").strip(),
            },
            status="추천(플랫폼별 최소 1건)",
            possible_time=extract_available_time(c) or "확인 불가",
            apply_end=_end_date_from_obj(
                c, ("applyend", "applicationend", "recruitend"),
                exclude=("review",)),
            review_end=_end_date_from_obj(
                c, ("reviewend", "extendedreviewend"),
                exclude=("apply",)),
            impossible_days=str(c.get("impossibleDays") or "").strip(),
            applied_checked=not PUBLIC_ONLY,
        ))

    candidates.sort(
        key=lambda it: (it["status"] != "후보",
                        bool(it.get("possibleTime"))
                        and it.get("possibleTime") != "확인 불가",
                        -(it["competitionRatio"] or 0),
                        -(_to_int(it.get("applicants")) or 0)))
    passed_total = len(candidates)
    candidates = cap_candidates(candidates, max_ratio=CANDIDATE_MAX_RATIO)
    stats["candidateNonFoodExcluded"] = non_food
    stats["candidatePassed"] = passed_total
    stats["candidateMain"] = sum(
        1 for it in candidates if it.get("status") == "후보")
    stats["candidateRecommendation"] = len(candidates) - stats["candidateMain"]
    stats["candidateApplicants400"] = sum(
        1 for it in candidates
        if (_to_int(it.get("applicants")) or 0) >= 400)

    warnings = []
    if not STOP_REQUESTS:
        if stats["candidatePagesRequested"] == 0:
            warnings.append("후보 목록 요청 0회")
        elif page_sizes and page_sizes[0] == 0:
            warnings.append("후보 목록 첫 페이지 0건")
        elif page_sizes and page_sizes[0] <= CANDIDATE_DEFAULT_PAGE_SIZE:
            warnings.append(
                f"후보 목록 페이지당 {page_sizes[0]}건만 반환"
                f"(limit 미적용 기본값 {CANDIDATE_DEFAULT_PAGE_SIZE}건 의심)")
        if (stats["candidateScanned"] <=
                CANDIDATE_DEFAULT_PAGE_SIZE * CANDIDATE_MAX_PAGES
                and stats["candidatePagesRequested"] >= CANDIDATE_MAX_PAGES):
            warnings.append(
                f"후보 스캔 {stats['candidateScanned']}건으로 수집 범위 축소 의심")
        if (stats["candidateTotalAvailable"] >
                CANDIDATE_PAGE_SIZE * CANDIDATE_MAX_PAGES
                and stats["candidateScanned"] >=
                CANDIDATE_PAGE_SIZE * CANDIDATE_MAX_PAGES):
            # 요청 상한 때문에 전체를 못 본 사실 자체를 숨기지 않는다.
            warnings.append(
                f"전체 {stats['candidateTotalAvailable']}건 중 "
                f"{stats['candidateScanned']}건만 스캔(요청 상한)")
        if (stats["candidateScanned"] >= CANDIDATE_PAGE_SIZE
                and stats["candidateUniqueScanned"] <=
                CANDIDATE_DEFAULT_PAGE_SIZE * CANDIDATE_MAX_PAGES):
            warnings.append(
                f"고유 스캔 {stats['candidateUniqueScanned']}건으로 "
                "페이지 중복 의심")
        if (len(page_sizes) > 1 and page_sizes[1] > 0
                and stats["candidatePage1DuplicateScanned"] >= page_sizes[1]):
            warnings.append("후보 목록 두 번째 지역이 전부 중복")
        wrong_kind = (stats["candidateChannelExcluded"]
                      + stats["candidateSortExcluded"])
        if stats["candidateScanned"] and wrong_kind * 2 > stats["candidateScanned"]:
            warnings.append(
                f"블로그 방문형 아닌 카드 {wrong_kind}건으로 "
                "channel/sort 필터 미적용 의심")
        if (stats["candidateScanned"] >= CANDIDATE_PAGE_SIZE
                and stats["candidateIncludedRegionScanned"] == 0):
            warnings.append("포함 지역 카드 0건으로 지역 필드/수집 범위 확인 필요")
        region_scanned = (stats["candidateIncludedRegionScanned"]
                          + stats["candidateCapitalRegionScanned"])
        if region_scanned and stats["candidateApplicantMissing"] >= region_scanned:
            warnings.append("포함·수도권 카드 신청자수 전부 미표시")
    if warnings:
        stats["candidateCoverageWarning"] = 1
        CANDIDATE_COVERAGE_REASON = (
            "후보 수집 범위 경고: " + "; ".join(dict.fromkeys(warnings)))
    stats["candidateCoverageComplete"] = (
        1 if not STOP_REQUESTS and not stats["candidateCoverageWarning"]
        else 0)

    print(
        f"후보 수집: 목록 {stats['candidateScanned']}건 스캔"
        f"(지역 묶음 {page_sizes}), 비음식 제외 {non_food}건, 기준 통과 "
        f"{passed_total}건 중 {len(candidates)}건 전송, 포함지역 "
        f"{stats['candidateIncludedRegionScanned']}건, 본 후보 "
        f"{stats['candidateMain']}건, 추천 "
        f"{stats['candidateRecommendation']}건, 신청400+ "
        f"{stats['candidateApplicants400']}건"
        + (f", {CANDIDATE_COVERAGE_REASON}"
           if CANDIDATE_COVERAGE_REASON else ""),
        flush=True)
    return candidates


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
    main = c.get("cand_status", c.get("status")) in (None, "", "후보") and (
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
             + (2 if not c.get("businessGuide") else 0)
             + (2 if _missing(c.get("offer") or c.get("benefit")) else 0)
             + (2 if _missing(c.get("apply_end") or c.get("applyEndAt")) else 0)
             + (1 if not a or not r else 0))
    urgent = 0 if dday <= 2 else 1
    return (0 if main else 1, urgent, -core, -blank, -ratio, -a,
            r or 9999, dday)


def main():
    if REVIEWNOTE_PAUSED:
        print("리뷰노트 동기화 일시중지 상태(REVIEWNOTE_PAUSED=True) -> 접속하지 않고 건너뜁니다.", flush=True)
        return

    global PARSE_STARTED_AT, PUBLIC_ONLY
    global STOP_REQUESTS, STOP_REASON
    kst_now = get_kst_now()
    PARSE_STARTED_AT = kst_now.strftime("%Y-%m-%dT%H:%M:%S+09:00")
    allowed, reason = is_reviewnote_schedule_allowed(kst_now)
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
    if not REVIEWNOTE_API_URL or not REVIEWNOTE_AUTH:
        print("REVIEWNOTE_API_URL 또는 REVIEWNOTE_AUTH가 설정되지 않아 건너뜁니다.", flush=True)
        send_webhook(requests.Session(), [], [], status="config_missing",
                     reason="REVIEWNOTE_API_URL/REVIEWNOTE_AUTH 미설정")
        return

    session = requests.Session()
    session.headers.update(build_headers(REVIEWNOTE_AUTH))

    print("1. 선정 캠페인 목록 조회 중...", flush=True)
    selected_stats = {}
    selected_campaigns = fetch_campaigns_paginated(
        session, REVIEWNOTE_API_URL, TARGET_COUNT, stats=selected_stats)
    profile_active_ids = fetch_profile_active_ids(session, REVIEWNOTE_PROFILE_URL)
    selected_ids = {
        str(c.get("id")) for c in selected_campaigns
        if isinstance(c, dict) and c.get("id")
        and is_selected_campaign(c, profile_active_ids)
    }

    items = []
    detail_cache = {}
    detail_calls = 0
    rate_limited = False
    # 선정·신청 3건 + 후보 예약 2건(총 5건 불변). 선정·신청이
    # 3건 미만이면 후보가 남은 슬롯을 전부 쓸 수 있다.
    detail_budget = DetailSlotBudget(DEFAULT_MAX_DETAIL_CALLS)
    # 시트에 상세가 이미 채워진 건은 다시 열지 않는다(2026-12-29).
    # 신청중으로 채워진 건도 선정되면 연락처 때문에 한 번 더 연다.
    known = known_details(WEBHOOK_URL, PLATFORM_NAME)

    def get_detail(cid, phase="applied", selected=False):
        nonlocal detail_calls, rate_limited
        if not cid or DEFAULT_MAX_DETAIL_CALLS <= 0:
            return {}
        if cid in detail_cache:
            return detail_cache[cid]
        if known and phase != "candidate" and str(cid) in known[
                "selected" if selected else "applied"]:
            return {}
        if rate_limited:
            return {}
        if not detail_budget.allow(phase, cid):
            # 후보 예약 슬롯을 선정·신청 보완이 가져가지 않는다.
            return {}

        detail_calls += 1
        detail_budget.record_use(phase)
        detail_obj, st = fetch_campaign_detail_once(session, cid)
        if st != "200":
            rate_limited = True
            kind = ("restricted" if st in ("403", "429")
                    else "timeout" if st.startswith("TIMEOUT")
                    else "auth_expired" if st == "401" else "error")
            mark_stop(kind, f"상세 API 실패(id={cid}, 상태={st})")
            print(f"상세 API 실패(id={cid}, 상태={st}) -> 이번 회차 추가 요청 중단", flush=True)
            return {}
        detail_cache[cid] = detail_obj
        return detail_obj

    for c in selected_campaigns:
        if not isinstance(c, dict):
            continue

        if not is_selected_campaign(c, profile_active_ids):
            continue

        store_name = _s(c.get("title"))
        if not store_name:
            continue

        cid = c.get("id")
        link = f"https://www.reviewnote.co.kr/campaigns/{cid}" if cid else ""
        channel = str(c.get("channel") or "").upper()
        target_sheet = "릴스 체험단" if channel in ("INSTAGRAM", "REELS", "CLIP", "SHORTS") else "블로그 체험단"

        avail_time = extract_available_time(c)
        contact = extract_contact(c)
        fill_fields = sheet_fill_fields_from_obj(c, store_name)
        guide0 = extract_business_guide(c)
        detail = {}
        # 하단 체험 가이드(필수 가이드 라인·업체 특징·운영 정보)가
        # 목록 응답에 없어도 상세에서 확인한다(2026-12-23 삼정집).
        if cid and not rate_limited and (not has_clock_time(avail_time) or not contact or not fill_fields["address"]
                or not fill_fields["postingGuide"] or not fill_fields["tmapUrl"]
                or not has_bottom_guide(guide0)):
            detail = get_detail(cid, selected=True)
            detail_time = extract_available_time(detail)
            if has_clock_time(detail_time) or not avail_time:
                avail_time = detail_time or avail_time
            contact = contact or extract_contact(detail)
            for _k, _v in sheet_fill_fields_from_obj(
                    detail, store_name).items():
                fill_fields[_k] = fill_fields.get(_k) or _v
        business_guide = extract_business_guide(c, detail)
        if not business_guide and detail:
            business_guide = GUIDE_ABSENT_REASON

        items.append({
            "targetSheet": target_sheet,
            "platform": "리뷰노트",
            "region": parse_region(c),
            "storeName": store_name,
            "deadline": format_date(c.get("reviewEndAt") or c.get("extendedReviewEndAt")),
            "availableTime": avail_time,
            "benefit": _s(c.get("offer") or detail.get("offer")),
            "note": "체험중",
            "link": link,
            "contact": contact,
            "businessGuide": business_guide,
            "keywords": extract_keywords(c, detail),
            **fill_fields,
            **_competition_fields(c, detail),
        })

    print("2. 신청내역 목록 조회 중...", flush=True)
    if not STOP_REQUESTS:
        time.sleep(LIST_PAGE_DELAY)  # 직전 요청과 간격 유지
    applied_stats = {}
    # my_campaign HTML은 JS 렌더링이라 카드 0건(2026-12-21 21:17 실측).
    # 알려진 신청 목록 API로 읽는다(최대 2페이지, 기존 상한 그대로).
    applied_raw = (fetch_campaigns_paginated(
        session, REVIEWNOTE_APPLIED_API_URL, TARGET_COUNT,
        stats=applied_stats) if not STOP_REQUESTS else [])
    # 신청 목록 API가 중단 없이 끝났을 때만 대조완료로 보고
    # removedAppliedIds를 보낸다(실패 회차 오삭제 방지).
    applied_checked = not STOP_REQUESTS

    # 신청 목록을 먼저 넣고 같은 ID를 버리던 기존 방식은 선정 레코드의
    # APPROVED 상태를 잃었다. 두 레코드를 합쳐 진행된 상태를 보존한다.
    merged_campaigns = merge_applied_and_selected(
        applied_raw, selected_campaigns)

    # my_campaign에서 선정으로 확인됐지만 선정 API 목록에 없던 건
    # (인라이크 등)도 블로그 체험단 행으로 보낸다. 이미 보낸 ID는
    # 제외해 중복 행을 만들지 않고 기존 행 갱신만 하게 한다.
    _sent_item_ids = {
        str(it.get("link", "")).rstrip("/").rsplit("/", 1)[-1]
        for it in items}
    for c in merged_campaigns:
        cid = c.get("id")
        if not cid or str(cid) in _sent_item_ids:
            continue
        if map_status_label(c, profile_active_ids) != "선정(체험중)":
            continue
        store_name = _s(c.get("title"))
        if not store_name:
            continue
        channel = str(c.get("channel") or "").upper()
        # 선정 API에 없던 건(인라이크 등)도 N~U 빈칸 보완 대상이다.
        # 상세 상한(DEFAULT_MAX_DETAIL_CALLS)은 그대로 지킨다.
        fill_fields = sheet_fill_fields_from_obj(c, store_name)
        guide0 = extract_business_guide(c)
        detail = {}
        if not rate_limited and (not fill_fields["address"]
                or not fill_fields["postingGuide"]
                or not fill_fields["tmapUrl"]
                or not has_bottom_guide(guide0)):
            detail = get_detail(cid, selected=True)
            for _k, _v in sheet_fill_fields_from_obj(
                    detail, store_name).items():
                fill_fields[_k] = fill_fields.get(_k) or _v
        business_guide = extract_business_guide(c, detail)
        if not business_guide and detail:
            business_guide = GUIDE_ABSENT_REASON
        items.append({
            "targetSheet": ("릴스 체험단" if channel in
                            ("INSTAGRAM", "REELS", "CLIP", "SHORTS")
                            else "블로그 체험단"),
            "platform": "리뷰노트",
            "region": parse_region(c),
            "storeName": store_name,
            "deadline": format_date(
                c.get("reviewEndAt") or c.get("extendedReviewEndAt")),
            "availableTime": extract_available_time(c),
            "benefit": _s(c.get("offer") or detail.get("offer")),
            "note": "체험중",
            "link": f"https://www.reviewnote.co.kr/campaigns/{cid}",
            "contact": extract_contact(c) or extract_contact(detail),
            "businessGuide": business_guide,
            "keywords": extract_keywords(c, detail),
            **fill_fields,
            **_competition_fields(c, detail),
        })
        selected_ids.add(str(cid))

    applied_items = []
    removed_applied_ids = []
    status_counts = _new_applied_status_counts()

    for c in merged_campaigns:
        store_name = _s(c.get("title"))
        if not store_name:
            continue

        cid = c.get("id")
        status_label = map_status_label(c, profile_active_ids)
        if cid and str(cid) in selected_ids and status_label not in (
                "등록완료",):
            status_label = "선정(체험중)"
        _count_applied_status(
            status_counts, status_label or APPLIED_STATUS_UNKNOWN)
        if status_label in EXCLUDED_APPLIED_STATUSES:
            if cid:
                removed_applied_ids.append(str(cid))
            continue
        if not status_label:
            # 명시 상태가 없으면 신청중으로 단정하지 않는다.
            # 대신 원본 토큰 이름만 모아 조회 기록에 남긴다.
            for token in raw_apply_statuses(c):
                if token not in UNKNOWN_STATUS_TOKENS:
                    UNKNOWN_STATUS_TOKENS.append(token)
            if not raw_apply_statuses(c):
                UNKNOWN_STATUS_TOKENS.append("(토큰없음)")
            continue

        possible_days = _s(c.get("possibleDays"))
        possible_time = extract_available_time(c)
        impossible_days = _s(c.get("impossibleDays"))
        contact = extract_contact(c)
        offer = _s(c.get("offer"))
        apply_end = c.get("applyEndAt")
        review_end = c.get("reviewEndAt") or c.get("extendedReviewEndAt")
        business_guide = extract_business_guide(c)
        keywords = extract_keywords(c, None, business_guide)
        fill_fields = sheet_fill_fields_from_obj(c, store_name)

        detail = {}
        if cid and not rate_limited and (not has_clock_time(possible_time) or not contact or not business_guide or not fill_fields["address"]
                or not fill_fields["postingGuide"] or not fill_fields["tmapUrl"]
                or (status_label == "선정(체험중)"
                    and not has_bottom_guide(business_guide))):
            detail = get_detail(
                cid, selected=status_label == "선정(체험중)")
            possible_days = possible_days or _s(detail.get("possibleDays"))
            detail_time = extract_available_time(detail)
            if has_clock_time(detail_time) or not possible_time:
                possible_time = detail_time or possible_time
            impossible_days = impossible_days or _s(detail.get("impossibleDays"))
            contact = contact or extract_contact(detail)
            offer = offer or _s(detail.get("offer"))
            apply_end = apply_end or detail.get("applyEndAt")
            review_end = review_end or detail.get("reviewEndAt") or detail.get("extendedReviewEndAt")
            business_guide = extract_business_guide(c, detail)
            if not business_guide and detail:
                business_guide = GUIDE_ABSENT_REASON
            if not keywords:
                keywords = extract_keywords(c, detail, business_guide)
            for _k, _v in sheet_fill_fields_from_obj(
                    detail, store_name).items():
                fill_fields[_k] = fill_fields.get(_k) or _v

        applied_items.append({
            "platform": "리뷰노트",
            "status": status_label,
            "region": parse_region(c),
            "storeName": store_name,
            "benefit": offer,
            "possibleDays": possible_days,
            "possibleTime": possible_time,
            "impossibleDays": impossible_days,
            "applyEndAt": format_date(apply_end),
            "reviewEndAt": format_date(review_end),
            "announceAt": (_announce_at_from_obj(c)
                           or _announce_at_from_obj(detail)),
            "contact": contact,
            "link": f"https://www.reviewnote.co.kr/campaigns/{cid}" if cid else "",
            "campaignId": str(cid) if cid else "",
            "businessGuide": business_guide,
            "keywords": keywords,
            **fill_fields,
            **_competition_fields(c, detail),
        })

    # 선정으로 확인된 ID는 옛 미선정 레코드 때문에 삭제 목록에 넣지 않는다.
    removed_applied_ids = [
        cid for cid in dict.fromkeys(removed_applied_ids)
        if cid not in selected_ids
    ]

    # 후보 수집: 신청·선정 동기화가 끝난 뒤 지역별 목록 최대 4회.
    # 이미 신청한 캠페인은 제외한다. 중단 신호가 있으면 접속하지 않는다.
    candidate_items = []
    candidate_detail_calls = 0
    # 로그인 만료(401 등)면 인증 헤더를 떼고 누구나 보는 공개 목록만
    # 읽고 상세는 열지 않는다. 접속 횟수 상한은 같다.
    # 403·429·타임아웃은 제한 신호라 기존대로 전부 멈춘다.
    if STOP_REQUESTS and STOP_KIND == "auth_expired":
        PUBLIC_ONLY = True
        STOP_REQUESTS = False
        rate_limited = False
        STOP_REASON += " -> 공개 목록만 수집(상세·신청 대조 못 함)"
        for _h in ("Cookie", "Authorization"):
            session.headers.pop(_h, None)
        session.cookies.clear()
        print("로그인 만료 -> 공개 후보 목록만 수집합니다.", flush=True)
    if not STOP_REQUESTS and not rate_limited:
        time.sleep(CANDIDATE_PAGE_DELAY)
        applied_id_set = {str(c.get("id")) for c in merged_campaigns if c.get("id")}
        if PUBLIC_ONLY and known:
            # 신청 목록을 못 읽었으니 시트 신청내역으로 뺀다.
            applied_id_set |= known["all"] | known["applied"]
        candidate_items = fetch_candidates(session, applied_id_set)

    # 후보 예약 슬롯 2건(선정·신청 보완이 3건 미만이면 그만큼
    # 더, 총 상한 DEFAULT_MAX_DETAIL_CALLS 그대로)으로 후보 빈칸을
    # 보완한다. _main_detail_priority의 핵심 빈칸 티어(리뷰마감·
    # 체험시간) 순이라 그 빈칸이 있는 본 후보부터 연다.
    # 공개로 열리는 것은 목록뿐이고 상세는 401이다(2026-12-29 실행 확인).
    if candidate_items and not STOP_REQUESTS and not rate_limited \
            and not PUBLIC_ONLY:
        # 알짜(제공·경쟁률 기준)를 먼저, 회차마다 다른 후보를 연다.
        _ordered = sorted(candidate_items, key=_main_detail_priority)
        _turn = get_kst_now().date().toordinal() * 4 + candidate_slot()
        _gems = [x for x in _ordered if x.get("_gem")]
        _rest = [x for x in _ordered if not x.get("_gem")]
        if known:
            _ordered = order_unknown(
                _gems, _rest, known,
                lambda x: offer_amount(x.get("benefit")),
                lambda x: x.get("campaignId"))
        else:
            _ordered = rotate(
                _gems, CANDIDATE_DETAIL_RESERVED, _turn) + _rest
        for it in _ordered:
            if detail_calls >= DEFAULT_MAX_DETAIL_CALLS or rate_limited:
                break
            if (it.get("reviewEndAt") and it.get("applyEndAt")
                    and it.get("benefit")
                    and it.get("possibleTime")
                    and it.get("possibleTime") != "확인 불가"
                    and it.get("businessGuide")):
                continue
            _before = detail_calls
            detail = get_detail(it.get("campaignId"), phase="candidate")
            if detail_calls > _before:
                candidate_detail_calls += 1
            if not detail:
                if detail_calls > _before:
                    _mark_detail_result(it, "")  # 상세 빈 응답
                break
            it["reviewEndAt"] = it.get("reviewEndAt") or _end_date_from_obj(
                detail, ("reviewend", "extendedreviewend"),
                exclude=("apply",))
            it["applyEndAt"] = it.get("applyEndAt") or _end_date_from_obj(
                detail, ("applyend", "applicationend", "recruitend"),
                exclude=("review",))
            _dt = extract_available_time(detail)
            if _dt and (not it.get("possibleTime")
                        or it.get("possibleTime") == "확인 불가"):
                it["possibleTime"] = _dt
                it["timeConfirmed"] = True
            _mark_detail_result(it, "\n".join(
                v for _k, v in _walk_str_values(detail)))
            it["benefit"] = it.get("benefit") or _s(detail.get("offer"))
            if not it["benefit"]:
                it["benefit"] = _offer_from_text("\n".join(
                    v for _k, v in _walk_str_values(detail)))
            it["announceAt"] = (it.get("announceAt")
                                or _announce_at_from_obj(detail))
            it["contact"] = it.get("contact") or extract_contact(detail)
            it["businessGuide"] = merge_guide_text(
                it.get("businessGuide"), extract_business_guide(detail))
            if not it.get("businessGuide"):
                it["businessGuide"] = GUIDE_ABSENT_REASON
            if not it.get("keywords"):
                it["keywords"] = extract_keywords(
                    detail, None, it.get("businessGuide", ""))
            for _k, _v in sheet_fill_fields_from_obj(
                    detail, it.get("storeName", "")).items():
                it[_k] = it.get(_k) or _v
    # 상세 enrich 뒤 신청 마감 경과 재검사 + 빈칸 사유 확정
    candidate_items = [
        it for it in candidate_items
        if not _apply_deadline_passed(it.get("applyEndAt"))]
    for it in candidate_items:
        it["detailChecked"] = bool(it.get("_detail_checked"))
        it["benefitMissingReason"] = _missing_reason(
            it, it.get("benefit"), "_detail_offer_hint")
        it["applyEndMissingReason"] = _missing_reason(
            it, it.get("applyEndAt"), "_detail_apply_hint")
        it["reviewEndMissingReason"] = _missing_reason(
            it, it.get("reviewEndAt"), "_detail_review_hint")
        for _k in ("_detail_checked", "_detail_empty",
                   "_detail_offer_hint", "_detail_apply_hint",
                   "_detail_review_hint"):
            it.pop(_k, None)
    candidate_review_missing = sum(
        1 for it in candidate_items if not it.get("reviewEndAt"))

    metric_items = []
    if PROFILE_METRIC and metric_due(kst_now):
        metric_items = [{
            "platform": PLATFORM_NAME,
            "date": kst_now.strftime("%Y-%m-%d"),
            "grade": PROFILE_METRIC.get("grade", ""),
            "exposureScore": PROFILE_METRIC.get("exposureScore", ""),
            "visitors": PROFILE_METRIC.get("visitors", ""),
            "note": "노출점수 주 1회(목요일) 갱신",
            "checkedAt": kst_now.strftime("%Y-%m-%dT%H:%M:%S+09:00"),
            "sourceUrl": "https://www.reviewnote.co.kr/users/my_campaign",
        }]
    elif not REVIEWNOTE_PROFILE_URL:
        print("REVIEWNOTE_PROFILE_URL 미설정 -> 지표 확인 불가", flush=True)

    print(
        f"리뷰노트 선정 {len(items)}건 / 신청내역 {len(applied_items)}건 / 후보 {len(candidate_items)}건 / 제외대상 {len(removed_applied_ids)}건 (상세조회 {detail_calls}회). 시트 웹훅 전송 중...",
        flush=True,
    )
    # 추출 0건·중단 회차도 parseStatus를 보내 조회 기록에 남긴다.
    # 후보 수집 범위가 줄었으면 신청 대조가 됐더라도 ok로 기록하지 않는다.
    candidate_warning = bool(
        CANDIDATE_COVERAGE.get("candidateCoverageWarning"))
    selected_truncated = bool(selected_stats.get("truncated"))
    applied_truncated = bool(applied_stats.get("truncated"))
    coverage_warning = bool(
        candidate_warning or selected_truncated or applied_truncated)
    warning_reasons = []
    if candidate_warning and CANDIDATE_COVERAGE_REASON:
        warning_reasons.append(CANDIDATE_COVERAGE_REASON)
    if selected_truncated:
        warning_reasons.append(
            "선정 목록 수집 상한 도달"
            f"(스캔 {selected_stats.get('scanned', 0)}건·"
            f"고유 {selected_stats.get('unique', 0)}건·"
            f"페이지 {selected_stats.get('pageSizes', [])})")
    if applied_truncated:
        warning_reasons.append(
            "신청 목록 수집 상한 도달"
            f"(스캔 {applied_stats.get('scanned', 0)}건·"
            f"고유 {applied_stats.get('unique', 0)}건·"
            f"페이지 {applied_stats.get('pageSizes', [])})")
    send_webhook(
        session, applied_items, candidate_items, items=items,
        metric_items=metric_items,
        status=("coverage_warning"
                if coverage_warning and not STOP_REQUESTS
                and not PUBLIC_ONLY else None),
        reason="; ".join(warning_reasons + [
            f"후보 리뷰마감 빈칸 {candidate_review_missing}/"
            f"{len(candidate_items)}건"
            f"(후보 상세 보완 {candidate_detail_calls}건, "
            f"상세 배분 선정·신청 {detail_budget.applied_used}/"
            f"{detail_budget.applied_budget}·후보 "
            f"{detail_budget.candidate_used}건"
            f"(예약 {detail_budget.candidate_reserved}건)·"
            f"선정·신청 보완 연기 {len(detail_budget.deferred_applied)}건)",
            "후보 지역별 목록 "
            f"{CANDIDATE_COVERAGE.get('candidatePagesRequested', 0)}회·"
            f"기준 통과 {CANDIDATE_COVERAGE.get('candidatePassed', 0)}건·"
            f"비음식 제외 "
            f"{CANDIDATE_COVERAGE.get('candidateNonFoodExcluded', 0)}건",
            _applied_status_reason(status_counts, applied_items)]),
        removed_applied_ids=removed_applied_ids,
        applied_checked=applied_checked,
        counts={"detailCalls": detail_calls,
                "candidateDetailCalls": candidate_detail_calls,
                "appliedDetailCalls": detail_budget.applied_used,
                "appliedDetailBudget": detail_budget.applied_budget,
                "candidateDetailReserved":
                    detail_budget.candidate_reserved,
                "appliedDetailDeferred":
                    len(detail_budget.deferred_applied),
                "candidateReviewEndMissing": candidate_review_missing,
                "selected": len(items),
                "removed": len(removed_applied_ids),
                **_applied_status_count_fields(status_counts),
                "appliedChecked": 1 if applied_checked else 0,
                "selectedScanned": selected_stats.get("scanned", 0),
                "selectedUnique": selected_stats.get("unique", 0),
                "selectedPage0Size": (
                    selected_stats.get("pageSizes", [0])[0]
                    if selected_stats.get("pageSizes") else 0),
                "selectedPage1Size": (
                    selected_stats.get("pageSizes", [0, 0])[1]
                    if len(selected_stats.get("pageSizes", [])) > 1 else 0),
                "selectedTruncated": 1 if selected_truncated else 0,
                "appliedScanned": applied_stats.get("scanned", 0),
                "appliedUnique": applied_stats.get("unique", 0),
                "appliedPage0Size": (
                    applied_stats.get("pageSizes", [0])[0]
                    if applied_stats.get("pageSizes") else 0),
                "appliedPage1Size": (
                    applied_stats.get("pageSizes", [0, 0])[1]
                    if len(applied_stats.get("pageSizes", [])) > 1 else 0),
                "appliedTruncated": 1 if applied_truncated else 0,
                **CANDIDATE_COVERAGE})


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
