#!/usr/bin/env python3
"""체험인(cheheomin.com) 인증 파싱 -> 체험단 시트 웹훅 전송.

사용자가 로그인 후 복사한 Cookie 값을 저장소 비밀값 CHEHEOMIN_AUTH로
받아 Cookie 헤더로만 사용한다. 값은 코드·로그에 남기지 않는다.
(체험인은 소셜 가입 계정이라 저장 계정 로그인이 실패해 신청 여부
확인불가였으므로, 인증 쿠키로 신청 목록을 직접 대조한다.)

동작:
- 내 신청 목록 https://cheheomin.com/mypage/campaigns?tab=pending
  (2026-12-19 PC 크롬 확인: 신청 0건)을 가져온다. 로그인 페이지로
  이동하면 인증 만료로 보고 그 회차 중단·재시도 없음. 신청 목록은
  payload appliedItems로 신청내역 시트에 반영한다(기존 파서들과 동일).
- 지역 검색 최대 4회: /visit 페이지에서 지역 코드(districts=R11_01 등)
  체계를 추출해 포함 지역 코드로 한 번에 조회하고, 코드 추출에 실패하면
  키워드 검색 https://cheheomin.com/search?q=검색어 로 대체한다
  (코드 확인 요청도 검색 횟수 상한에 포함).
  상세는 신규 후보만 최대 8건, 요청 간격 최소 8초.
  이미 신청한 캠페인은 후보에서 제외한다.
- 후보 기준: 방문형만(배송형·재택·기자단 제외), 지역(서울 강서·영등포,
  부천 원미구 제외, 인천 연수·송도·강화·미추홀·남동·영종·검단 제외,
  김포, 고양), 경쟁률 5:1 이상 또는 신청 300명 이상.
- 실행 창: 평일 06:45·15:45 / 주말 09:45·16:45 KST부터 45분.
  수동 검증은 CHEHEOMIN_FORCE_RUN=1. 후보는 candidateItems, 실행 상태는
  parseStatus로 웹훅에 실어 보낸다(중단 회차 포함).
- 실패·제한 신호 시 그 회차 중단, 재시도 없음.
"""
import html
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urljoin

import requests

BASE_URL = "https://cheheomin.com"
WEBHOOK_URL = os.environ.get("APPS_SCRIPT_WEBHOOK_URL", "").strip()
AUTH_RAW = os.environ.get("CHEHEOMIN_AUTH", "").strip()

# 실행 창(2026-12-20 재설계): 평일 06:45, 15:45 / 주말 09:45, 16:45 KST부터 45분
SCHEDULE_WEEKDAY_KST = ((6, 45), (15, 45))
SCHEDULE_WEEKEND_KST = ((9, 45), (16, 45))
SCHEDULE_WINDOW_MINUTES = 45
SEARCH_KEYWORDS = ["인천", "부천", "김포", "고양"]  # 최대 4회
MAX_SEARCH_CALLS = 4
MAX_DETAIL_CALLS = 8
REQUEST_DELAY = 8.0  # 서버 지연 배려: 요청 간격 여유 있게

# 신청 목록 실주소 (2026-12-19 PC 크롬 확인)
APPLIED_PATH_CANDIDATES = [
    "/mypage/campaigns?tab=pending",
    "/mypage/campaigns",
]
# 키워드 검색 실주소 (지역 코드 추출 실패 시 대체)
SEARCH_URL_TEMPLATE = "/search?q={kw}"
# districts 코드로 조회할 포함 지역 라벨 (제외 지역은 카드 필터에서 다시 거른다)
DISTRICT_LABELS = ["강서구", "영등포구", "부천시", "인천광역시",
                   "김포시", "고양시"]

INCLUDE_TOKENS = ["인천", "부천", "김포", "고양", "일산", "강서", "마곡",
                  "화곡", "발산", "영등포", "여의도", "문래"]
EXCLUDE_TOKENS = ["연수", "송도", "강화", "미추홀", "남동", "영종", "검단",
                  "원미", "종로", "용산", "천호", "광진", "성북", "동작",
                  "서초", "강남구", "은평"]
EXCLUDE_TYPES = ["배송", "재택", "기자단", "릴스", "클립"]
RESTRICTION_PHRASES = ["비정상적인 접근", "자동입력 방지", "보안문자",
                       "Too Many Requests"]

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

STOP = False
LAST_REQUEST_AT = 0.0

PLATFORM_NAME = "체험인"
PARSE_STARTED_AT = ""
STOP_KIND = ""
STOP_REASON = ""


def mark_stop(kind, reason):
    """첫 중단 사유만 parseStatus용으로 남긴다(비밀값 금지)."""
    global STOP, STOP_KIND, STOP_REASON
    STOP = True
    if not STOP_KIND:
        STOP_KIND, STOP_REASON = kind, reason


def parse_status_payload(status=None, reason="", counts=None):
    # 캡차·타임아웃·인증 만료 중단은 not_found로 덮지 않는다.
    if STOP_KIND in ("restricted", "timeout", "auth_expired", "error") \
            and status in (None, "not_found"):
        status = STOP_KIND
        reason = STOP_REASON or reason
    if status is None:
        status = STOP_KIND or ("stopped" if STOP else "ok")
    if CAPTCHA_SUSPECT_NOTES:
        _note = "; ".join(CAPTCHA_SUSPECT_NOTES)
        _base = reason or STOP_REASON
        reason = f"{_base} | {_note}" if _base else _note
        counts = {**(counts or {}),
                  "captchaSuspect": len(CAPTCHA_SUSPECT_NOTES)}
    return {
        "platform": PLATFORM_NAME,
        "status": status,
        "reason": (reason or STOP_REASON)[:300],
        "startedAt": PARSE_STARTED_AT,
        "finishedAt": kst_now().strftime("%Y-%m-%dT%H:%M:%S+09:00"),
        "forced": os.environ.get("CHEHEOMIN_FORCE_RUN", "").strip() == "1",
        "counts": counts or {},
    }


def send_webhook(session, applied_items, candidate_items, status=None,
                 metric_items=None,
                 reason="", counts=None, items=None, removed_applied_ids=None, applied_checked=False):
    """후보(candidateItems)·실행상태(parseStatus)까지 실어 웹훅 전송.

    중단(인증 만료·타임아웃·제한) 회차도 이 함수로 보내 조회 기록에
    남긴다. 인증 헤더는 웹훅으로 보내지 않는다.
    """
    merged_counts = {"applied": len(applied_items),
                      "candidates": len(candidate_items)}
    merged_counts.update(counts or {})
    session.headers.pop("Cookie", None)
    session.headers.pop("Authorization", None)
    hook = session.post(WEBHOOK_URL, json={
        "items": items or [],
        "appliedItems": applied_items,
        "candidateItems": candidate_items,
        "metricItems": metric_items or [],
        "removedAppliedIds": ((removed_applied_ids or [])
                              if applied_checked else []),
        "parseStatus": parse_status_payload(status, reason, merged_counts),
    }, timeout=30)
    hook.raise_for_status()
    print("시트 반영 결과:", hook.text[:500], flush=True)


def candidate_item(c, status="후보", possible_time="", apply_end="",
                   review_end="", impossible_days="", applied_checked=True):
    a, r = c.get("applicants"), c.get("recruit")
    return {
        "platform": PLATFORM_NAME,
        "status": status,
        "region": c.get("region", ""),
        "storeName": c.get("name") or c.get("storeName", ""),
        "benefit": c.get("offer") or c.get("benefit", ""),
        "possibleDays": c.get("possibleDays", ""),
        "possibleTime": possible_time,
        "impossibleDays": impossible_days,
        "applyEndAt": apply_end,
        "reviewEndAt": review_end,
        "contact": c.get("contact", ""),
        "link": c.get("link", ""),
        "campaignId": str(c.get("campaignId", "")),
        "businessGuide": c.get("businessGuide", ""),
        "keywords": c.get("keywords", ""),
        "applicants": a,
        "recruit": r,
        "competitionRatio": round(a / r, 1) if a and r else "",
        "timeConfirmed": bool(possible_time),
        "appliedChecked": applied_checked,
        "source": "parser",
        "checkedAt": kst_now().strftime("%Y-%m-%dT%H:%M:%S+09:00"),
    }



def kst_now():
    return datetime.now(timezone(timedelta(hours=9)))


def schedule_allowed(now):
    if os.environ.get("CHEHEOMIN_FORCE_RUN", "").strip() == "1":
        return True, f"KST {now:%Y-%m-%d %H:%M} 강제 실행(수동 검증)"
    weekend = now.weekday() >= 5
    times = SCHEDULE_WEEKEND_KST if weekend else SCHEDULE_WEEKDAY_KST
    label = "주말" if weekend else "평일"
    mins = now.hour * 60 + now.minute
    for h, m in times:
        if h * 60 + m <= mins < h * 60 + m + SCHEDULE_WINDOW_MINUTES:
            return True, f"KST {now:%Y-%m-%d %H:%M} 허용 ({label} {h:02d}:{m:02d} 실행)"
    allowed = ", ".join(f"{h:02d}:{m:02d}" for h, m in times)
    return False, f"KST {now:%H:%M} ({label} 허용: {allowed} 창)"


def clean(raw):
    txt = re.sub(r"<br\s*/?>", "\n", raw or "", flags=re.I)
    txt = re.sub(r"</p>|</div>|</li>|</tr>|</a>", "\n", txt, flags=re.I)
    txt = re.sub(r"<[^>]+>", " ", txt)
    lines = [re.sub(r"[ \t]+", " ", l).strip()
             for l in html.unescape(txt).splitlines()]
    return "\n".join(l for l in lines if l).strip()


def stop_timeout(label, exc):
    mark_stop("timeout", f"{label} 요청 타임아웃({type(exc).__name__}) 재시도 후에도 실패")
    print(f"{label} 요청 타임아웃({type(exc).__name__}) 재시도 후에도 실패 "
          "-> 서버 지연으로 이번 회차 중단", flush=True)


def stop_fail(label, exc):
    mark_stop("error", f"{label} 요청 실패({type(exc).__name__})")
    print(f"{label} 요청 실패({type(exc).__name__}) -> 중단", flush=True)


def fetch(session, url, label, allow_404=False):
    """실패·인증 만료 시 STOP을 세우고 빈 문자열 반환. 재시도 없음.
    allow_404면 404에서 STOP 없이 None을 반환해 다음 후보를 시도하게 한다."""
    global STOP, LAST_REQUEST_AT
    if STOP:
        print("이전 실패로 이번 회차 체험인 요청을 중단합니다.", flush=True)
        return ""
    wait = REQUEST_DELAY - (time.time() - LAST_REQUEST_AT)
    if LAST_REQUEST_AT and wait > 0:
        time.sleep(wait)
    # 연결 15초·응답 90초로 넉넉히 기다린다. 타임아웃이면 충분히
    # 쉰 뒤 같은 회차에서 1회만 다시 시도하고, 그래도 안 되면 중단.
    # 429·제한·캡차는 아래 상태/문구 검사에서 즉시 중단(재시도 없음).
    res = None
    for attempt in (1, 2):
        try:
            res = session.get(url, timeout=(15, 90), allow_redirects=True)
            break
        except requests.Timeout as exc:
            if attempt == 1:
                print(f"{label} 요청 타임아웃({type(exc).__name__}) -> "
                      "서버 지연으로 보고 30초 기다린 뒤 1회만 재시도", flush=True)
                time.sleep(30)
                continue
            stop_timeout(label, exc)
            return ""
        except Exception as exc:
            stop_fail(label, exc)
            return ""
    LAST_REQUEST_AT = time.time()
    final = res.url or ""
    if res.status_code == 404 and allow_404:
        print(f"{label} 404 -> 다음 후보 시도", flush=True)
        return None
    if res.status_code != 200:
        mark_stop("restricted" if res.status_code in (403, 429) else "error",
                  f"{label} HTTP {res.status_code}")
        print(f"{label} HTTP {res.status_code} -> 중단, 재시도 없음", flush=True)
        return ""
    if "/login" in final or "/signin" in final or "auth/login" in final:
        mark_stop("auth_expired", f"{label} 로그인 페이지로 이동 -> 인증 만료 추정")
        print(f"{label} 로그인 페이지로 이동 -> 인증 만료 추정, 중단. "
              "CHEHEOMIN_AUTH 값을 갱신해 주세요.", flush=True)
        return ""
    for phrase in RESTRICTION_PHRASES:
        if phrase.lower() in res.text.lower():
            _visible = re.sub(r"<(script|style)\\b[^>]*>.*?</\\1>", " ",
                              res.text, flags=re.I | re.S)
            _suspect = (" (스크립트 내 문구만 매칭, 오탐 의심)"
                        if phrase.lower() not in _visible.lower() else "")
            mark_stop("restricted",
                      f"{label} 제한/캡차 문구('{phrase}'){_suspect}")
            print(f"{label} 제한/캡차 문구('{phrase}') -> 중단, 재시도 없음", flush=True)
            return ""
    if captcha_challenge_or_suspect(res.text, label) == "challenge":
        mark_stop("restricted", f"{label} 실제 캡차 챌린지 감지")
        print(f"{label} 실제 캡차 챌린지 감지 -> 중단, 재시도 없음",
              flush=True)
        return ""
    res.encoding = res.apparent_encoding or "utf-8"
    return res.text


CAMPAIGN_LINK_RE = re.compile(
    r'href="((?:https://cheheomin\.com)?/campaign/(visit|delivery|takeout|press|etc)/(\d+)[^"]*)"')


def parse_cards(page):
    """캠페인 상세 링크(/campaign/visit/16171 등) 주변 텍스트로 카드 구성."""
    matches = list(CAMPAIGN_LINK_RE.finditer(page))
    out, seen = [], set()
    for i, m in enumerate(matches):
        link = urljoin(BASE_URL, m.group(1))
        cid = m.group(3)
        if cid in seen:
            continue
        seen.add(cid)
        end = matches[i + 1].start() if i + 1 < len(matches) else m.start() + 2500
        inner = page[m.start():min(end, m.start() + 2500)]
        out.append(card_dict(link, m.group(2), cid, inner))
    return out


def parse_applied_fallback(page):
    """마이페이지가 Next.js 렌더링이라 href 카드가 없을 때의 보완 추출.

    __NEXT_DATA__ JSON과 RSC(self.__next_f) 이스케이프 문자열을 풀어
    캠페인 ID·제목을 찾는다. 추가 접속 없이 이미 받은 HTML만 쓴다.
    (2026-12-20: 신청 1건인데 카드 0건으로 잡힌 문제)
    """
    texts = [page or ""]
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>',
                  page or "", re.S)
    if m:
        texts.append(m.group(1))
    # RSC 페이로드는 \" 이스케이프된 JSON 문자열로 들어온다.
    try:
        texts.append(json.loads('"' + (page or "").replace('"', '\\"') + '"')
                     if False else (page or "").replace('\\"', '"')
                     .replace("\\/", "/"))
    except Exception:
        pass
    out, seen = [], set()
    for text in texts:
        for mm in re.finditer(r"/campaign/(visit|delivery|takeout|press|etc)/(\d+)", text):
            cid = mm.group(2)
            if cid in seen:
                continue
            seen.add(cid)
            inner = text[max(0, mm.start() - 1200):mm.start() + 2500]
            out.append(card_dict(f"{BASE_URL}/campaign/{mm.group(1)}/{cid}",
                                 mm.group(1), cid, inner))
        # JSON 객체 형태: "id":17722 ... "title":"[서울 강서구] ..."
        for mm in re.finditer(
                r'"(?:campaignId|id)"\s*:\s*(\d{3,})[^}]{0,600}?'
                r'"(?:title|name|storeName)"\s*:\s*"([^"]{2,80})"', text):
            cid, title = mm.group(1), mm.group(2)
            if cid in seen or "[" not in title:
                continue
            seen.add(cid)
            out.append(card_dict(f"{BASE_URL}/campaign/visit/{cid}",
                                 "visit", cid, title))
    return out


def card_dict(link, ctype, cid, inner):
    text = clean(inner)
    # 제목: [지역] 업체명 형태 우선
    title_m = re.search(r"\[([^\]]{1,30})\]\s*([^\n\"}]{1,60})", text)
    region = title_m.group(1).strip() if title_m else ""
    name = title_m.group(2).strip().rstrip("\\ ").strip() if title_m else ""
    if not name:
        for line in text.splitlines():
            if len(line) >= 2 and not re.fullmatch(r"[\d,./:~\- ]+", line):
                name = line[:60]
                break
    cnt = re.search(r"신청\s*(?:자)?\s*([\d,]+)\s*명?\s*/\s*모집\s*([\d,]+)\s*명?", text)
    if not cnt:
        cnt = re.search(r"([\d,]+)\s*/\s*([\d,]+)\s*명", text)
    applicants = int(cnt.group(1).replace(",", "")) if cnt else None
    recruit = int(cnt.group(2).replace(",", "")) if cnt else None
    if applicants is None:
        m = re.search(r"신청\s*(?:자)?\s*([\d,]+)\s*명", text)
        applicants = int(m.group(1).replace(",", "")) if m else None
    if recruit is None:
        m = re.search(r"모집\s*(?:인원)?\s*([\d,]+)\s*명", text)
        recruit = int(m.group(1).replace(",", "")) if m else None
    dday = re.search(r"D\s*-\s*\d+|오늘\s*마감|마감\s*임박", text)
    return {
        "campaignId": cid,
        "link": link,
        "type": ctype,  # visit / delivery / ...
        "region": region,
        "name": name,
        "offer": "",
        "dday": dday.group(0) if dday else "",
        "applicants": applicants,
        "recruit": recruit,
        "text": text,
    }


def region_ok(text):
    if any(t in text for t in EXCLUDE_TOKENS):
        return False
    return any(t in text for t in INCLUDE_TOKENS)


def _fmt_deadline_date(y, m, d):
    """연도가 있으면 ISO로 보존하고, 없으면 M/D로 둔다(앱스크립트가 연도 보정)."""
    m, d = int(m), int(d)
    if not (1 <= m <= 12 and 1 <= d <= 31):
        return ""
    if y:
        y = int(y)
        if y < 100:
            y += 2000
        return f"{y:04d}-{m:02d}-{d:02d}"
    return f"{m}/{d}"


def extract_deadline(text, keywords):
    """키워드 뒤 구간에서 마감 날짜 추출.

    - 기간 표기(신청기간 A ~ B)면 마지막 날짜 B가 마감이다.
    - 연도가 표기돼 있으면 버리지 않고 ISO로 반환한다(연도 오류 방지).
    - "12월 21일" 한글 표기도 지원한다.
    """
    text = text or ""
    for kw in keywords:
        for km in re.finditer(re.escape(kw), text):
            seg = text[km.end():km.end() + 90].split("\n")[0]
            # 다음 라벨(리뷰/신청 등)이 나오면 그 앞까지만 본다.
            seg = re.split(r"리뷰\s*(마감|등록|기간)|후기\s*마감|신청\s*(마감|기간)|"
                           r"모집\s*(마감|기간)", seg)[0] if "리뷰" not in kw \
                and "후기" not in kw else seg
            dates = list(re.finditer(
                r"(?:(\d{2,4})[-./년]\s*)?(\d{1,2})[-./월]\s*(\d{1,2})일?",
                seg))
            dates = [d for d in dates
                     if 1 <= int(d.group(2)) <= 12 and 1 <= int(d.group(3)) <= 31]
            if not dates:
                continue
            # 키워드와 첫 날짜 사이가 너무 멀면 다른 항목 날짜일 수 있다.
            if dates[0].start() > 25:
                continue
            last = dates[-1]
            y = last.group(1)
            if not y and len(dates) >= 2 and dates[0].group(1):
                # 기간 끝 날짜에 연도가 없으면 시작 연도를 쓰되,
                # 월이 거꾸로 가면(12월 -> 1월) 다음 해로 본다.
                y = int(dates[0].group(1))
                if y < 100:
                    y += 2000
                if int(last.group(2)) < int(dates[0].group(2)):
                    y += 1
            return _fmt_deadline_date(y, last.group(2), last.group(3))
    return ""

def status_of(text):
    # 미선정이 선정보다 먼저다(부분 문자열 오판 방지).
    for label in ["미선정", "취소", "등록완료", "선정", "신청중", "종료"]:
        if label in (text or ""):
            return "선정(체험중)" if label == "선정" else label
    return "신청중"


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
# 신청 목록에서 끝난 상태: appliedItems 대신 removedAppliedIds로 보내
# 후보 행을 '신청함'으로 표시한다(리뷰노트 EXCLUDED_APPLIED_STATUSES와 동일).
EXCLUDED_APPLIED_STATUSES = {"등록완료", "취소", "미선정"}


def applied_page_evidence(page, cards):
    """신청 목록 페이지라는 근거가 있으면 True."""
    text = clean(page or "")  # 스크립트·href 속 표식은 근거로 안 침
    if any(m in text for m in APPLIED_STRONG_MARKERS):
        return True
    if cards and any(m in (c.get("text") or "")
                     for c in cards for m in APPLIED_CARD_STATUS_MARKERS):
        return True
    if any(m in text for m in APPLIED_EMPTY_MARKERS) and any(
            m in text for m in ("마이페이지", "로그아웃", "내 정보")):
        return True
    return False


def applied_has_blanks(items):
    return any(it.get("link") and (
        not it.get("benefit") or not it.get("reviewEndAt")
        or not it.get("businessGuide") or not it.get("keywords")
        or not it.get("contact") or not it.get("possibleTime"))
        for it in items)


def _label_value(text, labels, max_len=200):
    lines = [l.strip() for l in (text or "").splitlines() if l.strip()]
    for i, line in enumerate(lines):
        if any(lab in line for lab in labels):
            cand = line
            for lab in labels:
                cand = cand.replace(lab, "", 1)
            cand = cand.strip(" :：-")
            if len(cand) < 3 and i + 1 < len(lines):
                cand = lines[i + 1]
            if 3 <= len(cand) <= max_len and not any(
                    lab in cand for lab in labels):
                return cand
    return ""


def _contact_value(text):
    for line in (text or "").splitlines():
        if re.search(r"예약|문의|연락처|전화", line):
            m = re.search(r"0\d{1,2}[- ]\d{3,4}[- ]\d{4}", line)
            if m:
                return m.group(0)
    return ""


def enrich_applied_items(session, applied_items, detail_calls, fetch_fn,
                         clean_fn, max_calls):
    """남은 상세 슬롯으로 신청내역 빈칸 보완(상한 내, 선정 우선·날짜 로테이션)."""
    import hashlib as _hl
    blanks = [it for it in applied_items if it.get("link") and (
        not it.get("benefit") or not it.get("reviewEndAt")
        or not it.get("businessGuide") or not it.get("keywords")
        or not it.get("contact") or not it.get("possibleTime"))]
    today = kst_now().strftime("%Y-%m-%d")
    blanks.sort(key=lambda it: (
        0 if "선정" in str(it.get("status", "")) else 1,
        _hl.md5(f"{it.get('campaignId')}|{today}".encode()).hexdigest()))
    for it in blanks:
        if detail_calls >= max_calls or STOP:
            break
        detail_calls += 1
        detail = fetch_fn(session, BASE_URL + f"/api/v1/campaigns/visit/{it['campaignId']}", "신청 상세 API", allow_404=True) or ""
        if STOP:
            break
        text = clean_fn(detail)
        detail_obj = {}
        try:
            import json as _json
            parsed = _json.loads(detail)
            if isinstance(parsed, dict):
                detail_obj = parsed.get("data") if isinstance(
                    parsed.get("data"), dict) else parsed
        except Exception:
            detail_obj = {}
        it["benefit"] = it.get("benefit") or str(
            detail_obj.get("benefits") or detail_obj.get("offer") or "")
        it["possibleTime"] = it.get("possibleTime") or extract_experience_time(detail_obj, detail)
        it["applyEndAt"] = it.get("applyEndAt") or extract_json_deadline(
            detail_obj, ("applyend", "recruitend", "applicationend", "enddate")) or extract_deadline(text, ["신청 마감", "모집 마감", "마감"])
        it["reviewEndAt"] = it.get("reviewEndAt") or extract_json_deadline(
            detail_obj, ("reviewend", "reviewdeadline")) or extract_deadline(text, ["리뷰 마감", "후기 마감", "리뷰 등록"])
        it["contact"] = it.get("contact") or _contact_value(text)
        it["businessGuide"] = it.get("businessGuide") or _label_value(text, ["체험 가이드", "방문 가이드", "이용 안내"], 300)
        it["keywords"] = it.get("keywords") or _label_value(text, ["키워드"])
        print(f"신청 상세 보완 id={it.get('campaignId')} "
              f"{str(it.get('storeName',''))[:30]} "
              f"제공={'있음' if it['benefit'] else '빈칸'} "
              f"리뷰마감={it['reviewEndAt'] or '빈칸'}", flush=True)
    return detail_calls



TIME_KEY_HINTS = ("visittime", "availabletime", "operationtime", "businesstime",
                  "businesshours", "scheduleinformation", "useTime".lower(),
                  "reservationtime", "possibletime", "experiencetime",
                  "visitguide", "reservationguide", "timeguide", "opentime",
                  "openinghours", "worktime", "availabledays", "possibledays")
TIME_RANGE_RE = re.compile(
    r"(?:(월|화|수|목|금|토|일|매일|평일|주말)(?:\s*[~\-·,/]\s*"
    r"(?:월|화|수|목|금|토|일))?\s*)?"
    r"(오전|오후)?\s*(\d{1,2})[:시]\s*(\d{2})?\s*분?\s*[~\-–—]\s*"
    r"(오전|오후)?\s*(\d{1,2})[:시]\s*(\d{2})?\s*분?")


def _time_range_text(text):
    """요일 유무·오전오후·'11시~21시' 표기까지 시간 범위를 찾는다."""
    if not text:
        return ""
    m = TIME_RANGE_RE.search(str(text))
    if not m:
        return ""
    day = m.group(1) or ""
    def hm(ampm, h, minute):
        h = int(h)
        if ampm == "오후" and h < 12:
            h += 12
        if ampm == "오전" and h == 12:
            h = 0
        return f"{h:02d}:{int(minute or 0):02d}"
    rng = f"{hm(m.group(2), m.group(3), m.group(4))}~{hm(m.group(5), m.group(6), m.group(7))}"
    return f"{day} {rng}".strip()


def _walk_values(obj, key_hint=""):
    """JSON을 재귀 순회해 (키, 문자열값) 쌍을 낸다."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from _walk_values(v, str(k))
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk_values(v, key_hint)
    elif isinstance(obj, (str, int, float)):
        yield key_hint, str(obj)


def extract_experience_time(obj, raw_text=""):
    """상세 API JSON에서 체험시간 추출.

    기존 정규식은 '요일+HH:MM~HH:MM'이 한 줄에 있을 때만 잡아 전부
    미확인였다. 이제 (1) 시간 계열 키 값, (2) 체험/방문/운영/예약
    문맥의 문자열, (3) 원문 전체 순으로 시간 범위를 찾고, 요일만
    있는 값은 범위와 합친다. 날짜(마감)만 있는 값은 제외한다.
    """
    pairs = list(_walk_values(obj)) if obj else []
    day_hint = ""
    for key, val in pairs:
        lk = key.lower().replace("_", "").replace("-", "")
        if any(h in lk for h in ("possibledays", "availabledays", "visitdays")):
            if val.strip() and not day_hint:
                day_hint = val.strip()[:30]
    # 1) 시간 계열 키
    for key, val in pairs:
        lk = key.lower().replace("_", "").replace("-", "")
        if any(h in lk for h in TIME_KEY_HINTS):
            found = _time_range_text(val)
            if found:
                if day_hint and not re.match(r"[월화수목금토일매평주]", found):
                    return f"{day_hint} {found}"
                return found
            # 키 자체가 시간 안내인데 범위가 없으면 원문(예: '평일만 가능') 보존
            if val.strip() and any(t in val for t in ("평일", "주말", "매일", "요일")) \
                    and len(val.strip()) <= 60:
                return val.strip()
    # 2) 문맥 문자열 (가이드·안내 계열 값 안의 시간 범위)
    for key, val in pairs:
        if any(t in val for t in ("체험", "방문", "운영", "예약", "이용")):
            for line in re.split(r"[\n.]", val):
                if any(t in line for t in ("체험", "방문", "운영", "예약", "이용")):
                    found = _time_range_text(line)
                    if found:
                        return found
    # 3) 원문 전체 (JSON 이스케이프·HTML 정리본)
    for text in (raw_text, clean(raw_text)):
        for line in str(text).splitlines():
            if any(t in line for t in ("체험", "방문", "운영", "예약", "이용",
                                       "time", "Time", "hour", "Hour")):
                found = _time_range_text(line)
                if found:
                    return found
    return day_hint


def extract_json_deadline(obj, key_hints):
    """상세/목록 JSON의 날짜 계열 키에서 M/D 추출."""
    for key, val in _walk_values(obj or {}):
        lk = key.lower().replace("_", "").replace("-", "")
        if any(h in lk for h in key_hints):
            m = re.search(r"(\d{4})[-./](\d{1,2})[-./](\d{1,2})", val)
            if m:
                return _fmt_deadline_date(m.group(1), m.group(2), m.group(3))
    return ""


def candidate_ok(c, applied_ids, seen_ids):
    if c["campaignId"] in applied_ids or c["campaignId"] in seen_ids:
        return False
    if c["type"] != "visit":  # 방문형만 (배송형 등 제외)
        return False
    if any(t in c["text"] for t in EXCLUDE_TYPES):
        return False
    if not region_ok(f"{c['region']} {c['name']}"):
        return False
    a, r = c["applicants"], c["recruit"]
    if not a or not r or (a / r < 5 and a < 300):
        return False
    return True


def metric_due(now):
    """블로그 등급·총점은 주 1회(월요일 아침)와 강제 실행에서만 1회 조회."""
    if os.environ.get("CHEHEOMIN_FORCE_RUN", "").strip() == "1":
        return True
    return now.weekday() == 0 and now.hour < 12


def fetch_profile_metric(session, now):
    """마이페이지 1회 조회로 블로그 등급·총점 추출 시도.
    등급 문구가 없으면 확인 불가로 로그만 남기고 후보 수집은 계속한다."""
    if STOP or not metric_due(now):
        return []
    page = fetch(session, BASE_URL + "/mypage", "마이페이지 등급",
                 allow_404=True)
    if not page:
        print("체험인 등급 확인 불가(마이페이지 없음/중단)", flush=True)
        return []
    text = clean(page)
    grade_m = (re.search(r"블로그\s*등급\s*[:：]?\s*([A-Za-z+]{1,4}|최적\d|준최적\d|일반)", text)
               or re.search(r"\b(SS|S|A|B|C)\s*등급", text))
    score_m = (re.search(r"총점\s*([\d.]+)\s*점", text)
               or re.search(r'"(?:totalScore|blogScore|gradeScore)"\s*:\s*([\d.]+)', page))
    if not (grade_m or score_m):
        print("체험인 등급·총점 문구 미발견(프로필 API/페이지 구조 확인 필요)",
              flush=True)
        return []
    item = {
        "platform": PLATFORM_NAME,
        "date": now.strftime("%Y-%m-%d"),
        "grade": grade_m.group(1) if grade_m else "",
        "totalScore": float(score_m.group(1)) if score_m else "",
        "note": "마이페이지 블로그 등급·총점",
        "checkedAt": now.strftime("%Y-%m-%dT%H:%M:%S+09:00"),
        "sourceUrl": BASE_URL + "/mypage",
    }
    print(f"체험인 지표: 등급 {item['grade']} 총점 {item['totalScore']}", flush=True)
    return [item]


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
        print("CHEHEOMIN_AUTH가 설정되지 않아 건너뜁니다.", flush=True)
        send_webhook(requests.Session(), [], [], status="config_missing",
                     reason="CHEHEOMIN_AUTH 미설정")
        return
    cookie = AUTH_RAW
    for prefix in ("cookie:", "Cookie:"):
        if cookie.startswith(prefix):
            cookie = cookie[len(prefix):].strip()
            break
    session = requests.Session()
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                      "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml",
        "Referer": BASE_URL + "/",
        "Cookie": cookie,
    })

    # 1단계: 내 신청 목록 (경로 후보 순차 시도, 근거 있을 때만 확정)
    page = None
    applied_cards = []
    applied_checked = False
    for path in APPLIED_PATH_CANDIDATES:
        page = fetch(session, BASE_URL + path, f"신청 목록({path})", allow_404=True)
        if STOP:
            break
        if page is None:
            continue
        cards = parse_cards(page)
        if not cards:
            cards = parse_applied_fallback(page)
        if applied_page_evidence(page, cards):
            print(f"신청 목록 경로 확정: {path} (카드 {len(cards)}건, "
                  "신청 목록 근거 확인)", flush=True)
            applied_cards = cards
            applied_checked = True
            break
        print(f"신청 목록 후보 {path}: 200이나 신청 목록 근거 없음"
              f"(카드 {len(cards)}건) -> 다음 후보, 대조완료로 기록하지 않음",
              flush=True)
        page = None
    if STOP:
        print("체험인 인증/접속 실패로 이번 회차 중단합니다. 재시도하지 않습니다.", flush=True)
        send_webhook(session, [], [], counts={"detailCalls": 0})
        return
    if not applied_checked:
        # 근거 없는 200을 신청 0건으로 기록하지 않는다. 후보 수집은
        # 신청목록 확인불가로 계속하고 removed는 보내지 않는다.
        print("신청 목록 근거 확인 불가 -> 신청목록 확인불가로 후보 수집만 "
              "계속합니다(신청 0건으로 기록하지 않음).", flush=True)
        applied_cards = []
    applied_ids = {c["campaignId"] for c in applied_cards if c["campaignId"]}
    print(f"신청 목록 카드 {len(applied_cards)}건 추출 "
          f"(대조 {'완료' if applied_checked else '불가'})", flush=True)

    applied_items = []
    removed_applied_ids = []
    for c in applied_cards:
        if status_of(c["text"]) in EXCLUDED_APPLIED_STATUSES:
            if c["campaignId"]:
                removed_applied_ids.append(str(c["campaignId"]))
            continue
        if not c["name"]:
            continue
        a, r = c["applicants"], c["recruit"]
        applied_items.append({
            "platform": "체험인",
            "status": status_of(c["text"]),
            "region": c["region"],
            "storeName": c["name"],
            "benefit": c["offer"],
            "possibleDays": "",
            "possibleTime": "",
            "impossibleDays": "",
            "applyEndAt": extract_deadline(c["text"], ["신청 마감", "모집 마감", "마감"]),
            "reviewEndAt": extract_deadline(c["text"], ["리뷰 마감", "후기 마감"]),
            "contact": "",
            "link": c["link"],
            "campaignId": c["campaignId"],
            "businessGuide": "",
            "keywords": "",
            "applicants": a,
            "recruit": r,
            "competitionRatio": round(a / r, 1) if a and r else "",
        })
    print(f"신청내역 반영 대상 {len(applied_items)}건", flush=True)

    # 2단계: 후보 수집은 JSON API로 한다.
    # /visit·/search 페이지는 Next.js 클라이언트 렌더링이라 HTML에
    # 카드가 없다(2026-12-20 확인). 실제 목록 API:
    # GET /api/v2/campaigns/visit/filter?sort=latest&size=50&channel=NB
    #   &regions=R11|R31|R23 (시도 코드, /api/v2/common/regions 확인)
    # channel=NB는 네이버 블로그. 지역·경쟁률 필터는 클라이언트에서 한다.
    candidates = {}
    search_calls = 0
    for sido, label in [("R11", "서울"), ("R31", "경기"), ("R23", "인천")]:
        if STOP or search_calls >= MAX_SEARCH_CALLS:
            break
        search_calls += 1
        url = (BASE_URL + "/api/v2/campaigns/visit/filter"
               f"?sort=latest&size=50&channel=NB&regions={sido}")
        page = fetch(session, url, f"지역 검색 API({label})", allow_404=True)
        if STOP:
            break
        if not page:
            print(f"지역 검색 API {label}: 응답 없음/404", flush=True)
            continue
        try:
            import json as _json
            results = _json.loads(page).get("results", [])
        except Exception:
            print(f"지역 검색 API {label}: JSON 파싱 실패 "
                  f"({len(page)}자)", flush=True)
            continue
        kept = 0
        for x in results:
            title = x.get("title", "")
            tm = re.search(r"\[([^\]]{1,30})\]\s*(.*)", title)
            region = tm.group(1).strip() if tm else ""
            name = tm.group(2).strip() if tm else title
            c = {
                "campaignId": str(x.get("campaignId", "")),
                "link": f"{BASE_URL}/campaign/visit/{x.get('campaignId')}",
                "type": "visit",
                "region": region,
                "name": name,
                "offer": x.get("benefits", ""),
                "dday": "",
                "applicants": x.get("appliedCount"),
                "recruit": x.get("participantCount"),
                "text": f"{title} {x.get('benefits', '')}",
                "experience_time": extract_experience_time(x),
                "apply_end": extract_json_deadline(
                    x, ("applyend", "recruitend", "applicationend", "enddate")),
                "review_end": extract_json_deadline(
                    x, ("reviewend", "reviewdeadline")),
            }
            if candidate_ok(c, applied_ids, candidates):
                candidates[c["campaignId"]] = c
                kept += 1
        print(f"지역 검색 API {label}: 카드 {len(results)}건, "
              f"기준 통과 신규 {kept}건", flush=True)

    # 3단계: 신규 후보 상세 최대 8건 (체험 시간 확인)
    ordered = sorted(candidates.values(),
                     key=lambda c: -(c["applicants"] / c["recruit"]))
    detail_calls = 0
    candidate_detail_cap = (MAX_DETAIL_CALLS - 2
                            if applied_has_blanks(applied_items)
                            else MAX_DETAIL_CALLS)
    for c in ordered:
        if detail_calls >= candidate_detail_cap or STOP:
            break
        detail_calls += 1
        detail = fetch(session, BASE_URL + f"/api/v1/campaigns/visit/{c['campaignId']}",
                       "상세 API", allow_404=True) or ""
        if STOP:
            break
        text = clean(detail)
        detail_obj = {}
        try:
            import json as _json
            parsed = _json.loads(detail)
            if isinstance(parsed, dict):
                detail_obj = parsed.get("data") if isinstance(
                    parsed.get("data"), dict) else parsed
        except Exception:
            detail_obj = {}
        c["experience_time"] = (
            extract_experience_time(detail_obj, detail)
            or c.get("experience_time", ""))
        if not c["experience_time"] and detail_obj:
            # 값은 남기지 않고 키 이름만 남겨 다음 개선 근거로 쓴다.
            print(f"상세 시간 미확인 id={c['campaignId']} "
                  f"상세키={','.join(sorted(detail_obj.keys())[:30])}",
                  flush=True)
        c["apply_end"] = c.get("apply_end") or extract_json_deadline(
            detail_obj, ("applyend", "recruitend", "applicationend", "enddate")) \
            or extract_deadline(text, ["신청 마감", "모집 마감", "마감"])
        c["review_deadline"] = (
            extract_json_deadline(detail_obj, ("reviewend", "reviewdeadline"))
            or c.get("review_end")
            or extract_deadline(text, ["리뷰 마감", "후기 마감", "리뷰 등록"]))
        print(f"상세 확인 id={c['campaignId']} {c['name'][:30]} "
              f"신청 {c['applicants']}명·모집 {c['recruit']}명 "
              f"{c['applicants'] / c['recruit']:.1f}대1 "
              f"체험시간={c.get('experience_time') or '미확인'}", flush=True)

    print(f"체험인 후보 {len(ordered)}건 (검색 {search_calls}회, 상세조회 {detail_calls}회), "
          f"신청내역 반영 {len(applied_items)}건", flush=True)
    for c in ordered:
        print(f"후보: {c['region']} {c['name']} 신청 {c['applicants']}명·"
              f"모집 {c['recruit']}명 {c['applicants'] / c['recruit']:.1f}대1 {c['link']}",
              flush=True)

    if not STOP:
        detail_calls = enrich_applied_items(
            session, applied_items, detail_calls, fetch, clean,
            MAX_DETAIL_CALLS)
    applied_verified = applied_checked
    candidate_items = [
        candidate_item(
            c, possible_time=c.get("experience_time", ""),
            apply_end=c.get("apply_end", ""),
            review_end=c.get("review_deadline", "") or c.get("review_end", ""),
            applied_checked=applied_verified)
        for c in ordered]
    metric_items = fetch_profile_metric(session, now) if not STOP else []
    send_webhook(session, applied_items, candidate_items,
                 status=None if applied_verified else "applied_unverified",
                 reason="" if applied_verified else
                 "신청 목록 근거 확인 불가: 실제 0건인지 렌더링 누락인지 "
                 "구분 불가, 신청목록 확인불가",
                 metric_items=metric_items,
                 removed_applied_ids=removed_applied_ids,
                 applied_checked=applied_checked,
                 counts={"detailCalls": detail_calls,
                         "removed": len(removed_applied_ids),
                         "searchCalls": search_calls,
                         "appliedChecked": 1 if applied_verified else 0})


if __name__ == "__main__":
    main()
