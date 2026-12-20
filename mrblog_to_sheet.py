#!/usr/bin/env python3
"""미블(mrblog.net) 인증 파싱 -> 체험단 시트 웹훅 전송.

사용자가 네이버 로그인 후 복사한 Cookie 값을 저장소 비밀값
MRBLOG_AUTH로 받아 Cookie 헤더로만 사용한다. 값은 코드·로그에 남기지 않는다.

동작:
- 내 신청 목록(/mypage/campaigns)을 가져와 신청내역 시트에 반영한다
  (payload appliedItems, 기존 파서들과 동일).
- 지역 검색 최대 4회(인천·부천·김포·고양), 상세는 신규 후보만 최대 8건,
  요청 간격 최소 8초. 후보는 로그에 단계별 건수와 함께 남기고,
  이미 신청한 캠페인은 후보에서 제외한다.
- 실행 창: 평일 06:00·15:00 / 주말 09:00·16:00 KST부터 45분.
  수동 검증은 MRBLOG_FORCE_RUN=1. 후보는 candidateItems, 실행 상태는
  parseStatus로 웹훅에 실어 보낸다(중단 회차 포함).
- 인증 만료(로그인 페이지 이동)·실패 시 그 회차 중단, 재시도 없음.
"""
import html
import os
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urljoin

import requests

BASE_URL = "https://www.mrblog.net"
WEBHOOK_URL = os.environ.get("APPS_SCRIPT_WEBHOOK_URL", "").strip()
AUTH_RAW = os.environ.get("MRBLOG_AUTH", "").strip()

# 실행 창(2026-12-20 재설계): 평일 06:00, 15:00 / 주말 09:00, 16:00 KST부터 45분
SCHEDULE_WEEKDAY_KST = ((6, 0), (15, 0))
SCHEDULE_WEEKEND_KST = ((9, 0), (16, 0))
SCHEDULE_WINDOW_MINUTES = 75  # GitHub 스케줄 지연이 커서 45분 창을 넘겨 기록 없이 누락된 사례(2026-12-20) 대응
SEARCH_KEYWORDS = ["인천", "부천", "김포", "고양"]  # 최대 4회
MAX_DETAIL_CALLS = 8
REQUEST_DELAY = 8.0  # 서버 지연 배려: 요청 간격 여유 있게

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

PLATFORM_NAME = "미블"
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
        "forced": os.environ.get("MRBLOG_FORCE_RUN", "").strip() == "1",
        "counts": counts or {},
    }


def send_webhook(session, applied_items, candidate_items, status=None,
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
        "benefit": (c.get("offer") or c.get("benefit", "")).split("\n")[0].strip(),
        "possibleDays": c.get("possibleDays", ""),
        "possibleTime": possible_time,
        "impossibleDays": impossible_days,
        "applyEndAt": apply_end,
        "reviewEndAt": review_end,
        "contact": c.get("contact", ""),
        "link": c.get("link") or (f"{BASE_URL}/campaigns/{c['campaignId']}"
                                  if c.get("campaignId") else ""),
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
    if os.environ.get("MRBLOG_FORCE_RUN", "").strip() == "1":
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
    raw = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw or "",
                  flags=re.S | re.I)
    raw = re.sub(r"<!--.*?-->", " ", raw, flags=re.S)
    txt = re.sub(r"<br\s*/?>", "\n", raw, flags=re.I)
    txt = re.sub(r"</p>|</div>|</li>|</tr>", "\n", txt, flags=re.I)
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


def fetch(session, url, label):
    """실패·인증 만료 시 STOP을 세우고 빈 문자열 반환. 재시도 없음."""
    global STOP, LAST_REQUEST_AT
    if STOP:
        print("이전 실패로 이번 회차 미블 요청을 중단합니다.", flush=True)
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
    if res.status_code != 200:
        mark_stop("restricted" if res.status_code in (403, 429) else "error",
                  f"{label} HTTP {res.status_code}")
        print(f"{label} HTTP {res.status_code} -> 중단, 재시도 없음", flush=True)
        return ""
    if "/login" in final or ("네이버 로그인" in res.text[:5000]
                              and "마이페이지" not in res.text):
        mark_stop("auth_expired", f"{label} 로그인 페이지로 이동 -> 인증 만료 추정")
        from urllib.parse import urlparse as _up
        print(f"{label} 로그인 페이지로 이동(최종 경로 {_up(final).path}) "
              "-> 인증 실패. 위 쿠키 이름 목록에 세션 쿠키가 없으면 "
              "일부 복사, 있으면 만료 추정입니다. MRBLOG_AUTH 값을 "
              "갱신해 주세요. 중단, 재시도 없음", flush=True)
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


def parse_cards(page):
    cards = re.findall(
            r'<a href="(https://www\.mrblog\.net/campaigns/\d+)"[^>]*class="campaign_item"[^>]*>(.*?)</a>',
            page, re.S)
    if cards:
        return [card_dict(link, inner) for link, inner in cards]
    # 폴백: 상세 링크 주변 텍스트
    out, seen = [], set()
    for m in re.finditer(r'href="((?:https://www\.mrblog\.net)?/campaigns/(\d+))"', page):
        link = urljoin(BASE_URL, m.group(1))
        if link in seen:
            continue
        seen.add(link)
        out.append(card_dict(link, page[m.start():m.start() + 1500]))
    return out


def card_dict(link, inner):
    def grab(pat):
        m = re.search(pat, inner, re.S)
        return clean(m.group(1)) if m else ""
    icon = re.search(r'sns_icon (\w+)', inner)
    area_m = re.search(r'class="area">(.*?)</span>\s*<strong', inner, re.S)
    area = clean(area_m.group(1)) if area_m else grab(r'class="area">(.*?)</span>')
    type_token = ""
    for t in EXCLUDE_TYPES:
        if area.startswith(t):
            type_token, area = t, area[len(t):].strip()
            break
    cnt = re.search(r"신청\s*(?:<strong>)?([\d,]+)명.*?(?:</strong>)?\s*/\s*모집\s*([\d,]+)명",
                    inner, re.S)
    cid = re.search(r"/campaigns/(\d+)", link)
    return {
        "campaignId": cid.group(1) if cid else "",
        "link": link,
        "channel": icon.group(1) if icon else "",
        "type": type_token,
        "region": area,
        "name": grab(r'class="subject">(.*?)</strong>'),
        "offer": grab(r'class="desc">(.*?)</p>'),
        "dday": grab(r'class="d_day">\s*(.*?)\s*</span>'),
        "applicants": int(cnt.group(1).replace(",", "")) if cnt else None,
        "recruit": int(cnt.group(2).replace(",", "")) if cnt else None,
        "text": clean(inner),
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

DATE_PAT = r"(?:(\d{4})[-./년]\s*)?(\d{1,2})[-./월]\s*(\d{1,2})일?"


def _fmt_date(m):
    return _fmt_deadline_date(m.group(1), m.group(2), m.group(3))


def extract_period_end(text, keywords):
    """'신청기간 2026.12.15 ~ 12.21' 같은 기간 표기에서 끝 날짜를 뽑는다."""
    for kw in keywords:
        for m in re.finditer(re.escape(kw), text):
            seg = text[m.start():m.start() + 80].split("\n")[0]
            dates = list(re.finditer(DATE_PAT, seg))
            if dates:
                last = dates[-1]
                if not last.group(1) and len(dates) >= 2 and dates[0].group(1):
                    y = int(dates[0].group(1))
                    if int(last.group(2)) < int(dates[0].group(2)):
                        y += 1
                    return _fmt_deadline_date(y, last.group(2), last.group(3))
                return _fmt_date(last)
    return extract_deadline(text, keywords)


def dday_to_date(dday):
    """카드 D-Day 표기('D-Day', 'D-3', '3일 남음')를 신청 마감일로 바꾼다."""
    t = (dday or "").strip()
    days = None
    if re.search(r"D\s*-\s*Day", t, re.I) or "오늘 마감" in t:
        days = 0
    else:
        m = re.search(r"D\s*-\s*(\d+)", t, re.I) or re.search(r"(\d+)\s*일\s*남음", t)
        if m:
            days = int(m.group(1))
    if days is None:
        return ""
    d = kst_now() + timedelta(days=days)
    return f"{d.year:04d}-{d.month:02d}-{d.day:02d}"


def extract_offer_detail(text, fallback=""):
    """상세 '제공내역' 라벨 뒤 내용을 뽑고, 없으면 카드 제공을 쓴다."""
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    for i, line in enumerate(lines):
        if re.search(r"제공\s*(내역|내용|혜택)", line):
            rest = re.sub(r"^.*제공\s*(내역|내용|혜택)\s*[:：]?", "", line).strip()
            parts = [rest] if rest else []
            for nxt in lines[i + 1:i + 4]:
                if re.search(r"(체험\s*가능|방문\s*가능|신청\s*기간|리뷰|캠페인\s*미션|키워드|예약)", nxt):
                    break
                parts.append(nxt)
            offer = " ".join(parts).strip()
            if offer:
                return offer[:200]
    return (fallback or "").split("\n")[0].strip()


def extract_days(text, experience_time=""):
    """체험 가능/불가 요일을 뽑는다."""
    impossible = ""
    m = re.search(r"((?:월|화|수|목|금|토|일)요일|주말|평일|공휴일)\s*(?:체험|방문)?\s*불가", text)
    if m:
        impossible = m.group(0).strip()
    possible = ""
    src = experience_time or ""
    m = re.search(r"(매일|평일|주말|월\s*[~\-]\s*[일토금]|월,?\s*화[^\n]{0,15})", src)
    if m:
        possible = m.group(1).strip()
    if not possible:
        m = re.search(r"((?:월|화|수|목|금|토|일)(?:\s*[,·/]\s*(?:월|화|수|목|금|토|일))*\s*(?:요일)?\s*(?:체험|방문)\s*가능)", text)
        if m:
            possible = m.group(1).strip()
    return possible, impossible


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
        detail = fetch_fn(session, it["link"], "신청 상세") or ""
        if STOP:
            break
        text = clean_fn(detail)
        it["benefit"] = extract_offer_detail(text, it.get("benefit", ""))
        _m = re.search(r"(?:체험|방문)\s*가능\s*시간[^\n]*\n?\s*([^\n]{1,60})", text)
        it["possibleTime"] = it.get("possibleTime") or (_m.group(1).strip() if _m else "")
        it["applyEndAt"] = it.get("applyEndAt") or extract_period_end(text, ["신청기간", "신청 기간", "모집기간", "모집 기간", "신청 마감", "모집 마감"])
        it["reviewEndAt"] = it.get("reviewEndAt") or extract_period_end(text, ["리뷰등록기간", "리뷰 등록 기간", "콘텐츠 등록 기간", "리뷰기간", "리뷰 기간", "리뷰 마감", "후기 마감"])
        it["contact"] = it.get("contact") or _contact_value(text)
        it["businessGuide"] = it.get("businessGuide") or _label_value(text, ["체험 가이드", "방문 가이드", "이용 안내"], 300)
        it["keywords"] = it.get("keywords") or _label_value(text, ["키워드"])
        print(f"신청 상세 보완 id={it.get('campaignId')} "
              f"{str(it.get('storeName',''))[:30]} "
              f"제공={'있음' if it['benefit'] else '빈칸'} "
              f"리뷰마감={it['reviewEndAt'] or '빈칸'}", flush=True)
    return detail_calls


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
        print("MRBLOG_AUTH가 설정되지 않아 건너뜁니다.", flush=True)
        send_webhook(requests.Session(), [], [], status="config_missing",
                     reason="MRBLOG_AUTH 미설정")
        return
    cookie = AUTH_RAW
    for prefix in ("cookie:", "Cookie:"):
        if cookie.startswith(prefix):
            cookie = cookie[len(prefix):].strip()
            break
    if len(cookie) >= 2 and cookie[0] == cookie[-1] and cookie[0] in ("'", '"'):
        cookie = cookie[1:-1].strip()
    # 진단: 쿠키 이름만 로그에 남긴다(값은 절대 금지).
    # _ga 등 애널리틱스 쿠키만 있으면 Cookie 줄 일부만 복사한 것이다.
    cookie_names = [p.split("=", 1)[0].strip() for p in cookie.split(";")
                    if "=" in p]
    analytics_only = bool(cookie_names) and all(
        n.startswith(("_ga", "_gid", "_gat", "_gcl")) for n in cookie_names)
    print(f"MRBLOG_AUTH 쿠키 이름 {len(cookie_names)}개: "
          f"{', '.join(cookie_names[:12])}", flush=True)
    if analytics_only:
        print("경고: 애널리틱스 쿠키만 있어 로그인 세션 쿠키가 빠진 "
              "일부 복사로 보입니다. Cookie 줄 전체를 다시 복사해 "
              "MRBLOG_AUTH를 갱신해 주세요.", flush=True)
    session = requests.Session()
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                      "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml",
        "Referer": BASE_URL + "/",
        "Cookie": cookie,
    })

    # 1단계: 내 신청 목록
    page = fetch(session, BASE_URL + "/mypage/campaigns", "신청 목록")
    if STOP:
        print("미블 인증/접속 실패로 이번 회차 중단합니다. 재시도하지 않습니다.", flush=True)
        send_webhook(session, [], [], counts={"detailCalls": 0})
        return
    applied_cards = parse_cards(page)
    applied_checked = applied_page_evidence(page, applied_cards)
    if not applied_checked:
        print("신청 목록 200이나 신청 목록 근거 없음 -> 신청목록 확인불가, "
              "카드 폐기(신청 0건으로 기록하지 않음)", flush=True)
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
            "platform": "미블",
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

    # 2단계: 메인 목록 1회 + 지역 검색 최대 4회, 후보 수집.
    # 검색 페이지가 JS 렌더링/마크업 차이로 카드 0건일 수 있어
    # 공개 메인 목록(카드 추출 확인됨)을 함께 쓴다.
    candidates = {}
    main_page = fetch(session, BASE_URL + "/", "메인 목록")
    if not STOP:
        cards = parse_cards(main_page)
        kept = 0
        for c in cards:
            if c["campaignId"] in applied_ids or c["campaignId"] in candidates:
                continue
            if c["channel"] and c["channel"] != "blog":
                continue
            if c["type"] in EXCLUDE_TYPES:
                continue
            if not region_ok(f"{c['region']} {c['name']}"):
                continue
            a, r = c["applicants"], c["recruit"]
            if not a or not r or (a / r < 5 and a < 300):
                continue
            candidates[c["campaignId"]] = c
            kept += 1
        print(f"메인 목록: 카드 {len(cards)}건, 기준 통과 신규 {kept}건", flush=True)
    for kw in SEARCH_KEYWORDS:
        url = BASE_URL + "/campaigns/search?query=" + quote(kw)
        page = fetch(session, url, f"지역 검색({kw})")
        if STOP:
            break
        cards = parse_cards(page)
        if not cards:
            print(f"지역 검색 {kw} 진단: 페이지 {len(page)}자, "
                  f"campaign_item {page.count('campaign_item')}개, "
                  f"상세 링크 {len(re.findall(r'/campaigns/[0-9]+', page))}개 "
                  "(JS 렌더링/마크업 차이 가능)", flush=True)
        kept = 0
        for c in cards:
            if c["campaignId"] in applied_ids or c["campaignId"] in candidates:
                continue
            if c["channel"] and c["channel"] != "blog":
                continue
            if c["type"] in EXCLUDE_TYPES:
                continue
            if not region_ok(f"{c['region']} {c['name']}"):
                continue
            a, r = c["applicants"], c["recruit"]
            if not a or not r or (a / r < 5 and a < 300):
                continue
            candidates[c["campaignId"]] = c
            kept += 1
        print(f"지역 검색 {kw}: 카드 {len(cards)}건, 기준 통과 신규 {kept}건", flush=True)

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
        detail = fetch(session, c["link"], "상세")
        if STOP:
            break
        text = clean(detail)
        c["offer"] = extract_offer_detail(text, c.get("offer", ""))
        c["experience_time"] = ""
        # 체험/방문 가능시간 라벨이 있는 줄을 우선한다(운영시간 오인 방지)
        for line in text.splitlines():
            if re.search(r"(체험|방문)\s*가능\s*시간|체험\s*시간|방문\s*시간", line):
                seg = re.sub(r"^.*?(?:체험|방문)\s*(?:가능\s*)?시간\s*[:：]?", "", line).strip()
                if re.search(r"\d{1,2}:\d{2}", seg) or re.search(r"(매일|평일|주말|월|화|수|목|금|토|일)", seg):
                    c["experience_time"] = seg[:80]
                    break
        if not c["experience_time"]:
            m = re.search(r"((?:월|화|수|목|금|토|일|매일|평일|주말)[^\n]{0,30}?\d{1,2}:\d{2}\s*[~\-]\s*\d{1,2}:\d{2})", text)
            if m:
                c["experience_time"] = m.group(1).strip()
        c["possibleDays"], c["impossibleDays"] = extract_days(
            text, c["experience_time"])
        c["apply_deadline"] = extract_period_end(
            text, ["신청기간", "신청 기간", "모집기간", "모집 기간",
                   "신청 마감", "모집 마감", "캠페인 신청"])
        c["review_deadline"] = extract_period_end(
            text, ["리뷰등록기간", "리뷰 등록 기간", "콘텐츠 등록 기간",
                   "리뷰기간", "리뷰 기간", "리뷰 마감", "후기 마감"])
        print(f"상세 확인 id={c['campaignId']} {c['name'][:30]} "
              f"신청 {c['applicants']}명·모집 {c['recruit']}명 "
              f"{c['applicants'] / c['recruit']:.1f}대1 "
              f"체험시간={c.get('experience_time') or '미확인'}", flush=True)

    print(f"미블 후보 {len(ordered)}건 (상세조회 {detail_calls}회), "
          f"신청내역 반영 {len(applied_items)}건", flush=True)
    for c in ordered:
        print(f"후보: {c['region']} {c['name']} 신청 {c['applicants']}명·"
              f"모집 {c['recruit']}명 {c['applicants'] / c['recruit']:.1f}대1 {c['link']}",
              flush=True)

    if not STOP:
        detail_calls = enrich_applied_items(
            session, applied_items, detail_calls, fetch, clean,
            MAX_DETAIL_CALLS)
    candidate_items = [
        candidate_item(
            c, possible_time=c.get("experience_time", ""),
            apply_end=(c.get("apply_deadline")
                       or extract_deadline(c["text"], ["신청 마감", "모집 마감"])
                       or dday_to_date(c.get("dday", ""))),
            review_end=c.get("review_deadline", ""),
            impossible_days=c.get("impossibleDays", ""),
            applied_checked=applied_checked)
        for c in ordered]
    # 중단 회차도 후보·상태를 보내 조회 기록에 남긴다(플랫폼 재요청 없음).
    send_webhook(session, applied_items, candidate_items,
                 removed_applied_ids=removed_applied_ids,
                 applied_checked=applied_checked,
                 status=None if applied_checked else "applied_unverified",
                 reason="" if applied_checked else "신청 목록 근거 확인 불가",
                 counts={"detailCalls": detail_calls,
                         "appliedChecked": 1 if applied_checked else 0,
                         "removed": len(removed_applied_ids)})


if __name__ == "__main__":
    main()
