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
"""
import html
import json as _json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin

import requests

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
RESTRICTION_PHRASES = ["비정상적인 접근", "자동입력 방지", "보안문자",
                       "captcha", "Too Many Requests"]

STOP = False
LAST_REQUEST_AT = 0.0

PLATFORM_NAME = "포블로그"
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
    return {
        "platform": PLATFORM_NAME,
        "status": status,
        "reason": (reason or STOP_REASON)[:300],
        "startedAt": PARSE_STARTED_AT,
        "finishedAt": kst_now().strftime("%Y-%m-%dT%H:%M:%S+09:00"),
        "forced": os.environ.get("FOURBLOG_FORCE_RUN", "").strip() == "1",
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
    if os.environ.get("FOURBLOG_FORCE_RUN", "").strip() == "1":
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
    txt = re.sub(r"</p>|</div>|</li>|</tr>", "\n", txt, flags=re.I)
    txt = re.sub(r"<[^>]+>", " ", txt)
    lines = [re.sub(r"[ \t]+", " ", l).strip()
             for l in html.unescape(txt).splitlines()]
    return "\n".join(l for l in lines if l).strip()


def is_login_page(final_url, text):
    if re.search(r"/(login|signin|sign-in|auth)([/?#]|$)", final_url or ""):
        return True
    return 'type="password"' in text and "로그아웃" not in text


def stop_timeout(label, exc):
    mark_stop("timeout", f"{label} 요청 타임아웃({type(exc).__name__}) 재시도 후에도 실패")
    print(f"{label} 요청 타임아웃({type(exc).__name__}) 재시도 후에도 실패 "
          "-> 서버 지연으로 이번 회차 중단", flush=True)


def stop_fail(label, exc):
    mark_stop("error", f"{label} 요청 실패({type(exc).__name__})")
    print(f"{label} 요청 실패({type(exc).__name__}) -> 중단", flush=True)


def fetch(session, url, label, allow_404=False):
    """실패·인증 만료 시 STOP을 세우고 빈 문자열 반환. 재시도 없음.
    allow_404면 404에서 STOP 없이 None 반환(경로 후보 탐색용)."""
    global STOP, LAST_REQUEST_AT
    if STOP:
        print("이전 실패로 이번 회차 포블로그 요청을 중단합니다.", flush=True)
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
    if res.status_code == 404 and allow_404:
        print(f"{label} HTTP 404 -> 다음 경로 후보로", flush=True)
        return None
    if res.status_code != 200:
        mark_stop("restricted" if res.status_code in (403, 429) else "error",
                  f"{label} HTTP {res.status_code}")
        print(f"{label} HTTP {res.status_code} -> 중단, 재시도 없음", flush=True)
        return ""
    res.encoding = res.apparent_encoding or "utf-8"
    if is_login_page(res.url or "", res.text):
        mark_stop("auth_expired", f"{label} 로그인 페이지로 이동 -> 인증 만료 추정")
        print(f"{label} 로그인 페이지로 이동 -> 인증 만료 추정, 중단. "
              "FOURBLOG_AUTH 값을 갱신해 주세요.", flush=True)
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
    return res.text


def parse_cards(page):
    """캠페인 상세 링크(/campaign/<id>/) 기준 카드 추출. 같은 id는 첫 카드만."""
    out, seen = [], set()
    for m in re.finditer(r'href="((?:https?://4blog\.net)?/campaign/(\d+)/?)"[^>]*>(.*?)</a>',
                         page, re.S):
        cid = m.group(2)
        if cid in seen:
            continue
        seen.add(cid)
        out.append(card_dict(cid, urljoin(BASE_URL, m.group(1)), m.group(3)))
    return out


def card_dict(cid, link, inner):
    inner = re.sub(r'^href="[^"]*">', "", inner)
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
    }


def region_ok(text):
    if any(t in text for t in EXCLUDE_TOKENS):
        return False
    return any(t in text for t in INCLUDE_TOKENS)


def type_ok(text):
    if any(t in text for t in EXCLUDE_TYPES):
        return False
    return "방문" in text or "지역" in text


TIME_RANGE_RE = re.compile(
    r"(?:(월|화|수|목|금|토|일|매일|평일|주말)(?:\s*[~\-·,/]\s*"
    r"(?:월|화|수|목|금|토|일))?\s*)?"
    r"(오전|오후)?\s*(\d{1,2})[:시]\s*(\d{2})?\s*분?\s*[~\-–—]\s*"
    r"(오전|오후)?\s*(\d{1,2})[:시]\s*(\d{2})?\s*분?")


def extract_experience_time(text):
    for line in (text or "").splitlines():
        if any(t in line for t in ("체험", "방문", "운영", "예약", "이용",
                                   "영업시간", "가능 시간", "가능시간")):
            m = TIME_RANGE_RE.search(line)
            if m:
                def hm(ampm, h, minute):
                    h = int(h)
                    if ampm == "오후" and h < 12:
                        h += 12
                    if ampm == "오전" and h == 12:
                        h = 0
                    return f"{h:02d}:{int(minute or 0):02d}"
                day = m.group(1) or ""
                rng = (f"{hm(m.group(2), m.group(3), m.group(4))}~"
                       f"{hm(m.group(5), m.group(6), m.group(7))}")
                return f"{day} {rng}".strip()
    return ""


def extract_deadline(text, keywords):
    text = text or ""
    for kw in keywords:
        for km in re.finditer(re.escape(kw), text):
            seg = text[km.end():km.end() + 90].split("\n")[0]
            dates = [(y, int(m), int(d)) for y, m, d in re.findall(
                r"(?:(\d{2,4})[-./년]\s*)?(\d{1,2})[-./월]\s*(\d{1,2})일?", seg)
                if 1 <= int(m) <= 12 and 1 <= int(d) <= 31]
            if not dates:
                continue
            y, m, d = dates[-1]
            if y:
                y = int(y) + (2000 if int(y) < 100 else 0)
                return f"{y:04d}-{m:02d}-{d:02d}"
            return f"{m}/{d}"
    return ""


# --- 빈칸 보완 추출 (2026-12-20 개선3) ---
_OFFER_GARBAGE = ("확인하시어", "환불해야", "신청해주시기", "유의사항",
                  "키워드", "해시태그", "블로그 작성", "사진", "지도 삽입")
_OFFER_GOOD = re.compile(r"\d[\d,]*\s*(원|만원)|식사권|이용권|체험권|세트|"
                         r"인분|코스|무료|제공|상품권|금액권|자유이용")


def clean_offer_value(v):
    """제공으로 보기 어려운 문장(안내문·키워드 나열)은 버린다."""
    v = re.sub(r"\s+", " ", str(v or "")).strip(" :-/")
    if len(v) < 3 or len(v) > 200 or v.startswith("href="):
        return ""
    if any(g in v for g in _OFFER_GARBAGE) and not _OFFER_GOOD.search(v):
        return ""
    if v.count(",") >= 3 and not _OFFER_GOOD.search(v):
        return ""
    if re.search(r"(입니다|합니다|바랍니다|주세요)\.?$", v) and \
            not _OFFER_GOOD.search(v):
        return ""
    return v


def extract_offer_v2(text, fallback=""):
    """상세 텍스트에서 제공 내역 추출.

    라벨 같은 줄/다음 줄, '리뷰정보' 다음 줄(디너의여왕),
    '4만원 식사권 제공'처럼 제공으로 끝나는 줄을 모두 본다.
    """
    lines = [l.strip() for l in (text or "").splitlines() if l.strip()]
    for i, line in enumerate(lines):
        m = re.search(r"제공\s*(내역|내용|혜택|상품)|협찬\s*상품|진행옵션|"
                      r"리뷰정보|체험\s*상품", line)
        if m:
            rest = line[m.end():].strip(" :/-")
            cands = ([rest] if rest else []) + lines[i + 1:i + 4]
            for cand in cands:
                if re.search(r"신청|마감|키워드|가이드|필수 확인", cand):
                    continue
                val = clean_offer_value(cand)
                if val:
                    return val
    for line in lines:
        if re.search(r"제공\s*$", line) and _OFFER_GOOD.search(line):
            val = clean_offer_value(line)
            if val:
                return val
    return clean_offer_value(fallback)


def extract_dday_deadline(text):
    """'신청 마감까지 8일' 'D-3' '3일 남음' 상대 표기를 ISO 날짜로."""
    text = text or ""
    m = (re.search(r"(?:신청\s*)?마감까지\s*(\d{1,3})\s*일", text)
         or re.search(r"D\s*-\s*(\d{1,3})\b", text)
         or re.search(r"(\d{1,3})\s*일\s*(?:남음|남았)", text))
    if not m:
        return ""
    try:
        return (kst_now().date() + timedelta(days=int(m.group(1)))).isoformat()
    except Exception:
        return ""


def extract_keywords_detail(text):
    lines = [l.strip() for l in (text or "").splitlines() if l.strip()]
    for i, line in enumerate(lines):
        if "키워드" in line and ("필수" in line or "포함" in line
                                 or line.rstrip().endswith(":")):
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
                if re.search(r"키워드|리뷰\s*마감|신청\s*마감|체험\s*시간", nxt):
                    break
                parts.append(nxt)
            val = " ".join(parts).strip()
            if len(val) >= 5:
                return val[:300]
    return ""


def extract_contact_detail(text):
    """예약/문의/연락처 라벨 근처 전화번호만 채택한다."""
    for line in (text or "").splitlines():
        if re.search(r"예약|문의|연락처|전화", line):
            m = re.search(r"0\d{1,2}[- ]\d{3,4}[- ]\d{4}", line)
            if m:
                return m.group(0)
    return ""


def enrich_card_from_detail(c, text):
    """상세 텍스트로 카드 빈칸(제공·시간·마감·연락처·가이드·키워드) 채움."""
    c["offer"] = extract_offer_v2(text, c.get("offer", ""))
    if not c.get("experience_time"):
        c["experience_time"] = extract_experience_time(text)
    if not c.get("apply_end"):
        c["apply_end"] = (extract_deadline(
            text, ["신청기간", "신청 마감", "모집 마감", "마감"])
            or extract_dday_deadline(text))
    if not c.get("review_end"):
        c["review_end"] = extract_deadline(
            text, ["리뷰기간", "리뷰 등록기간", "리뷰 마감", "후기 마감",
                   "리뷰 등록"])
    c["contact"] = c.get("contact") or extract_contact_detail(text)
    c["guide"] = c.get("guide") or extract_guide_detail(text)
    c["keywords"] = c.get("keywords") or extract_keywords_detail(text)
    return c


def enrich_applied_items(session, applied_items, detail_calls, fetch_fn,
                         clean_fn, max_calls):
    """남은 상세 슬롯으로 신청내역 빈칸을 채운다(상한 내, 추가 요청 없음).

    선정 건 우선, 나머지는 날짜 로테이션으로 돌려가며 열어
    매 회차 같은 건만 확인하는 일을 막는다.
    """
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
        detail = fetch_fn(session, it["link"], "신청 상세", allow_404=True) or ""
        if STOP:
            break
        text = clean_fn(detail)
        card = {"offer": it.get("benefit", ""),
                "experience_time": it.get("possibleTime", ""),
                "apply_end": it.get("applyEndAt", ""),
                "review_end": it.get("reviewEndAt", ""),
                "contact": it.get("contact", ""),
                "guide": it.get("businessGuide", ""),
                "keywords": it.get("keywords", "")}
        enrich_card_from_detail(card, text)
        it["benefit"] = card["offer"] or it.get("benefit", "")
        it["possibleTime"] = card["experience_time"] or it.get("possibleTime", "")
        it["applyEndAt"] = card["apply_end"] or it.get("applyEndAt", "")
        it["reviewEndAt"] = card["review_end"] or it.get("reviewEndAt", "")
        it["contact"] = card["contact"] or it.get("contact", "")
        it["businessGuide"] = card["guide"] or it.get("businessGuide", "")
        it["keywords"] = card["keywords"] or it.get("keywords", "")
        print(f"신청 상세 보완 id={it.get('campaignId')} "
              f"{str(it.get('storeName',''))[:30]} "
              f"제공={'있음' if it['benefit'] else '빈칸'} "
              f"리뷰마감={it['reviewEndAt'] or '빈칸'}", flush=True)
    return detail_calls


def status_of(text):
    for label in ["미선정", "선정", "참여중", "진행중", "신청중", "종료", "완료"]:
        if label in text:
            return "선정(체험중)" if label in ("선정", "참여중", "진행중") else label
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
        "offer": extract_offer_v2(text),
        "contact": extract_contact_detail(text),
        "businessGuide": extract_guide_detail(text),
        "keywords": extract_keywords_detail(text),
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
        if applied_page_evidence(page, cards):
            print(f"신청 목록 경로 확정: {path} (카드 {len(cards)}건)", flush=True)
            return cards
        title = re.search(r"<title>(.*?)</title>", page, re.S)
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
    url = "https://bjs.4blog.net/bjs/check/stream?blogIds=" + BLOG_ID
    try:
        time.sleep(REQUEST_DELAY)
        with requests.get(url, timeout=(15, 90), stream=True, headers={
                "User-Agent": "Mozilla/5.0", "Accept": "text/event-stream"}) as res:
            if res.status_code != 200:
                print(f"블지수 조회 HTTP {res.status_code} -> 지표 확인 불가",
                      flush=True)
                return []
            blog = None
            for line in res.iter_lines(decode_unicode=True):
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
        res = requests.get(POPOMON_PROFILE_URL, timeout=(15, 90),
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

    # 1단계: 내 신청 목록
    applied_cards = fetch_applied(session)
    if applied_cards is None:
        print("포블로그 인증/신청 목록 확인 실패로 이번 회차 중단합니다. "
              "재시도하지 않습니다.", flush=True)
        send_webhook(session, [], [],
                     status=None if STOP else "not_found",
                     reason="" if STOP else "신청 목록 경로를 찾지 못함",
                     counts={"detailCalls": 0})
        return
    applied_ids = {c["campaignId"] for c in applied_cards}
    print(f"신청 목록 카드 {len(applied_cards)}건 추출", flush=True)

    applied_items = []
    removed_applied_ids = []
    skipped_history = 0
    for c in applied_cards:
        if not c["name"]:
            continue
        # 신청캠페인 목록에는 과거 이력(수십 건)이 섞여 있어 종료·완료·미선정은
        # 신청내역에 다시 넣지 않는다(후보 제외용 applied_ids에는 전부 포함).
        if status_of(c["text"]) in ("종료", "완료", "미선정"):
            skipped_history += 1
            if c["campaignId"]:
                removed_applied_ids.append(str(c["campaignId"]))
            continue
        a, r = c["applicants"], c["recruit"]
        applied_items.append({
            "platform": "포블로그",
            "status": status_of(c["text"]),
            "region": c["region"],
            "storeName": c["name"],
            "benefit": clean_offer_value(c["offer"]),
            "possibleDays": "",
            "possibleTime": extract_experience_time(c["text"]),
            "impossibleDays": "",
            "applyEndAt": c["applyEndAt"],
            "reviewEndAt": c["reviewEndAt"],
            "contact": extract_contact_detail(c["text"]),
            "link": c["link"],
            "campaignId": c["campaignId"],
            "businessGuide": extract_guide_detail(c["text"]),
            "keywords": extract_keywords_detail(c["text"]),
            "applicants": a,
            "recruit": r,
            "competitionRatio": round(a / r, 1) if a and r else "",
        })
    print(f"신청내역 반영 대상 {len(applied_items)}건 "
          f"(과거 이력 종료·완료·미선정 {skipped_history}건 제외)", flush=True)

    # 2단계: 지역 목록 최대 4회, 후보 수집 (신청자수는 상세에서 확인)
    pool = {}
    for label, path in REGION_LISTS:
        page = fetch(session, BASE_URL + path, f"지역 목록({label})")
        if STOP:
            break
        cards = parse_cards(page)
        kept = 0
        for c in cards:
            if c["campaignId"] in applied_ids or c["campaignId"] in pool:
                continue
            if not type_ok(c["text"]):
                continue
            if not region_ok(f"{c['region']} {c['name']}"):
                continue
            # 카드에 신청자수가 있으면 여기서 먼저 거른다
            a, r = c["applicants"], c["recruit"]
            if a and r and a / r < 5 and a < 300:
                continue
            pool[c["campaignId"]] = c
            kept += 1
        print(f"지역 목록 {label}: 카드 {len(cards)}건, 지역·유형 통과 신규 {kept}건",
              flush=True)

    # 3단계: 신규 후보 상세 최대 8건 (신청자수·체험 시간 확인)
    # 신청자수 미상 카드는 모집 인원이 적을수록 경쟁률이 높을 가능성이 커 먼저 본다.
    ordered = sorted(pool.values(),
                     key=lambda c: (c["recruit"] is None, c["recruit"] or 9999))
    candidates, detail_calls = [], 0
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
        info = parse_detail(detail)
        if info.get("businessGuide"):
            c["businessGuide"] = info.pop("businessGuide")
        c.update({k: v for k, v in info.items() if v not in (None, "")})
        a, r = c["applicants"], c["recruit"]
        ratio = a / r if a and r else None
        passed = bool(ratio and (ratio >= 5 or a >= 300))
        print(f"상세 확인 id={c['campaignId']} {c['name'][:30]} "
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
        print(f"후보: {c['region']} {c['name']} 신청 {c['applicants']}명·"
              f"모집 {c['recruit']}명 {c['applicants'] / c['recruit']:.1f}대1 "
              f"체험시간={c.get('possibleTime') or '미확인'} {c['link']}",
              flush=True)

    # 남은 상세 슬롯(상한 내)으로 신청내역 빈칸 보완: 선정 우선·날짜 로테이션.
    if not STOP:
        detail_calls = enrich_applied_items(
            session, applied_items, detail_calls, fetch, clean,
            MAX_DETAIL_CALLS)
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
                 counts={"detailCalls": detail_calls,
                         "appliedChecked": 1 if True else 0,
                         "removed": len(removed_applied_ids)})


if __name__ == "__main__":
    main()
