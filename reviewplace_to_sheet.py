"""리뷰플레이스 인증 파싱 -> 체험단 시트 웹훅 전송.

사용자가 로그인 후 복사한 Cookie 값을 저장소 비밀값 REVIEWPLACE_AUTH로
받아 Cookie 헤더로만 사용한다. 값은 코드·로그에 남기지 않고
쿠키 이름만 로그에 남긴다. 비밀값이 없으면 config_missing으로
parseStatus만 전송하고 중단한다.

- 비고: 신청 목록 주소 미확인, 메인 링크 발견 우선
- 후보 기준: 블로그 방문형만, 포함 지역(서울 강서/영등포·부천
  원미 제외·김포·고양·인천 제외구 제외) 경쟁률 5:1 이상 또는
  신청 300명 이상 = 후보, 지역 밖 서울·경기·인천 20:1 이상 =
  추천, 기준 통과 없으면 플랫폼별 최소 1건 추천.
- 실행 창: 평일 02:30·11:30 / 주말 05:30·12:30 KST부터 45분. 수동 검증은 REVIEWPLACE_FORCE_RUN=1.
- 검색 최대 4회, 상세 최대 8건, 간격 8초. 타임아웃 연결 15초·
  응답 90초, 30초 대기 후 1회 재시도. 429·403·제한·캡차는
  즉시 중단·재시도 없음.
- 블로그 지표: 주 1회 월요일 아침 회차(02:30)와 강제 실행 때만
  /my/membership.php를 1회 조회해 멤버십 등급(F·B·S·G·V)·점수를
  metricItems로 전송한다('블로그 지표' 시트 변동 기록용). 점수를
  못 찾으면 등급만, 둘 다 못 찾으면 확인 불가 로그만 남기고
  후보 수집은 계속한다(403·429·제한·캡차 중단 규칙은 유지).
"""
import html
import os
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urljoin

import requests

BASE_URL = "https://www.reviewplace.co.kr"
WEBHOOK_URL = os.environ.get("APPS_SCRIPT_WEBHOOK_URL", "").strip()
AUTH_RAW = os.environ.get("REVIEWPLACE_AUTH", "").strip()
AUTH_ENV_NAME = "REVIEWPLACE_AUTH"
FORCE_ENV_NAME = "REVIEWPLACE_FORCE_RUN"
PLATFORM_NAME = "리뷰플레이스"

SCHEDULE_WEEKDAY_KST = ((2, 30), (11, 30))
SCHEDULE_WEEKEND_KST = ((5, 30), (12, 30))
SCHEDULE_WINDOW_MINUTES = 45
MAX_SEARCH_CALLS = 4
MAX_DETAIL_CALLS = 8
REQUEST_DELAY = 8.0

APPLIED_PATH_CANDIDATES = ['/my/', '/mypage', '/my/campaigns']
SEARCH_URLS = [('지역 블로그', '/pr/?ct1=%EC%A7%80%EC%97%AD&s_ch=blog'), ('맛집', '/pr/?ct1=%EC%A7%80%EC%97%AD&s_ch=blog&ct2=%EB%A7%9B%EC%A7%91'), ('카페', '/pr/?ct1=%EC%A7%80%EC%97%AD&s_ch=blog&ct2=%EC%B9%B4%ED%8E%98/%EB%B2%A0%EC%9D%B4%EC%BB%A4%EB%A6%AC'), ('뷰티', '/pr/?ct1=%EC%A7%80%EC%97%AD&s_ch=blog&ct2=%EB%B7%B0%ED%8B%B0/%EA%B1%B4%EA%B0%95')]
CARD_LINK_RE = re.compile(r'href="((?:https://www\.reviewplace\.co\.kr)?/pr/\?id=(\d+)[^"]*)"')
CARD_CLASS_MARKER = ""

INCLUDE_TOKENS = ["인천", "부천", "김포", "고양", "일산", "강서", "마곡",
                  "화곡", "발산", "영등포", "여의도", "문래"]
EXCLUDE_TOKENS = ["연수", "송도", "강화", "미추홀", "남동", "영종", "검단",
                  "원미", "종로", "용산", "천호", "광진", "성북", "동작",
                  "서초", "강남", "은평"]
EXCLUDE_TYPES = ["배송", "재택", "기자단", "릴스", "클립", "인스타",
                 "유튜브", "구매평", "제품", "페이백"]
RESTRICTION_PHRASES = ["비정상적인 접근", "자동입력 방지", "보안문자",
                       "captcha", "Too Many Requests"]
LOGIN_MARKERS = ["/login"]

STOP = False
LAST_REQUEST_AT = 0.0
PARSE_STARTED_AT = ""
STOP_KIND = ""
STOP_REASON = ""


def kst_now():
    return datetime.now(timezone(timedelta(hours=9)))


def mark_stop(kind, reason):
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
        "forced": os.environ.get(FORCE_ENV_NAME, "").strip() == "1",
        "counts": counts or {},
    }


def send_webhook(session, applied_items, candidate_items, status=None,
                 metric_items=None, reason="", counts=None, removed_applied_ids=None, applied_checked=False):
    merged = {"applied": len(applied_items),
              "candidates": len(candidate_items)}
    merged.update(counts or {})
    session.headers.pop("Cookie", None)
    session.headers.pop("Authorization", None)
    hook = session.post(WEBHOOK_URL, json={
        "items": [],
        "appliedItems": applied_items,
        "candidateItems": candidate_items,
        "metricItems": metric_items or [],
        "removedAppliedIds": ((removed_applied_ids or [])
                              if applied_checked else []),
        "parseStatus": parse_status_payload(status, reason, merged),
    }, timeout=30)
    hook.raise_for_status()
    print("시트 반영 결과:", hook.text[:500], flush=True)


def candidate_item(c, possible_time="", apply_end="", review_end="",
                   applied_checked=True, status="후보"):
    a, r = c.get("applicants"), c.get("recruit")
    return {
        "platform": PLATFORM_NAME,
        "status": status,
        "region": c.get("region", ""),
        "storeName": c.get("name", ""),
        "benefit": c.get("offer", ""),
        "possibleDays": "",
        "possibleTime": possible_time,
        "impossibleDays": "",
        "applyEndAt": apply_end,
        "reviewEndAt": review_end,
        "contact": c.get("contact", ""),
        "link": c.get("link", ""),
        "campaignId": str(c.get("campaignId", "")),
        "businessGuide": c.get("guide", ""),
        "keywords": c.get("keywords", ""),
        "applicants": a,
        "recruit": r,
        "competitionRatio": round(a / r, 1) if a and r else "",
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
        if h * 60 + m <= mins < h * 60 + m + SCHEDULE_WINDOW_MINUTES:
            return True, f"KST {now:%Y-%m-%d %H:%M} 허용 ({label} {h:02d}:{m:02d} 실행)"
    allowed = ", ".join(f"{h:02d}:{m:02d}" for h, m in times)
    return False, f"KST {now:%H:%M} ({label} 허용: {allowed} 창)"


def clean(raw):
    txt = re.sub(r"<script.*?</script>", " ", raw or "", flags=re.I | re.S)
    txt = re.sub(r"<style.*?</style>", " ", txt, flags=re.I | re.S)
    txt = re.sub(r"<img[^>]*>", " ", txt, flags=re.I)
    txt = re.sub(r"<br\s*/?>", "\n", txt, flags=re.I)
    txt = re.sub(r"</p>|</div>|</li>|</tr>|</a>|</span>", "\n", txt, flags=re.I)
    txt = re.sub(r"<[^>]+>", " ", txt)
    lines = [re.sub(r"[ \t]+", " ", l).strip()
             for l in html.unescape(txt).splitlines()]
    return "\n".join(l for l in lines if l).strip()


def fetch(session, url, label, allow_404=False):
    """실패·인증 만료 시 STOP. 타임아웃만 30초 대기 후 1회 재시도."""
    global LAST_REQUEST_AT
    if STOP:
        print("이전 실패로 이번 회차 요청을 중단합니다.", flush=True)
        return ""
    wait = REQUEST_DELAY - (time.time() - LAST_REQUEST_AT)
    if LAST_REQUEST_AT and wait > 0:
        time.sleep(wait)
    res = None
    for attempt in (1, 2):
        try:
            res = session.get(url, timeout=(15, 90), allow_redirects=True)
            break
        except requests.Timeout as exc:
            if attempt == 1:
                print(f"{label} 타임아웃({type(exc).__name__}) -> 30초 "
                      "기다린 뒤 1회만 재시도", flush=True)
                time.sleep(30)
                continue
            mark_stop("timeout", f"{label} 타임아웃 재시도 후에도 실패")
            print(f"{label} 타임아웃 재시도 후에도 실패 -> 중단", flush=True)
            return ""
        except Exception as exc:
            mark_stop("error", f"{label} 요청 실패({type(exc).__name__})")
            print(f"{label} 요청 실패({type(exc).__name__}) -> 중단", flush=True)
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
    if any(m in final for m in LOGIN_MARKERS):
        mark_stop("auth_expired", f"{label} 로그인 페이지로 이동 -> 인증 만료 추정")
        print(f"{label} 로그인 페이지로 이동 -> 인증 만료 추정, 중단. "
              f"{AUTH_ENV_NAME} 값을 갱신해 주세요.", flush=True)
        return ""
    for phrase in RESTRICTION_PHRASES:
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
    res.encoding = res.apparent_encoding or "utf-8"
    return res.text



def parse_json_cards(page):
    """json=list 응답(리뷰어스 등)을 카드로 변환. 아니면 빈 목록."""
    txt = (page or "").lstrip()
    if not txt.startswith("{"):
        return []
    try:
        import json as _json
        data = _json.loads(txt)
    except Exception:
        return []
    rows = data.get("list") or data.get("data") or []
    cards = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        cid = str(row.get("cp_id") or row.get("id") or "")
        if not cid:
            continue
        if str(row.get("cp_type") or "") not in ("", "2"):
            continue
        title = clean(str(row.get("cp_subject") or row.get("title") or ""))
        desc = clean(str(row.get("cp_description")
                         or row.get("description") or ""))
        text = f"블로그 방문형\n{title}\n{desc}"
        card = card_dict(urljoin(BASE_URL, "/pr/?id={cid}".format(cid=cid)),
                         cid, text)
        card["text"] = text
        a = row.get("cp_order_cut") or row.get("applicants")
        r = row.get("cp_recruit_cut") or row.get("recruit")
        if a is not None:
            card["applicants"] = int(a)
        if r is not None:
            card["recruit"] = int(r)
        cards.append(card)
    return cards

def parse_cards(page):
    """캠페인 상세 링크 주변 텍스트로 카드 구성(링크 앞 600자 포함)."""
    matches = list(CARD_LINK_RE.finditer(page))
    if CARD_CLASS_MARKER:
        marked = [m for m in matches
                  if CARD_CLASS_MARKER in page[max(0, m.start() - 80):m.start()]]
        if marked:
            matches = marked
    by_id = {}
    for i, m in enumerate(matches):
        cid = m.group(2)
        end = matches[i + 1].start() if i + 1 < len(matches) else m.start() + 12000
        inner = page[m.start():min(end, m.start() + 12000)]
        card = card_dict(urljoin(BASE_URL, m.group(1)), cid, inner)
        # 같은 캠페인이 캐러셀·목록에 중복되면 신청자수가 있는 쪽을 쓴다.
        if cid not in by_id or (by_id[cid]["applicants"] is None
                                and card["applicants"] is not None):
            by_id[cid] = card
    return list(by_id.values())


def card_dict(link, cid, inner):
    inner = re.sub(r'^href="[^"]*">', "", inner)
    text = clean(inner)
    # title 속성(디너의여왕·링블 h3)이 있으면 제목으로 우선 쓴다.
    attr = re.search(r'title="([^"]{2,120})"', inner)
    if attr:
        text = html.unescape(attr.group(1)) + "\n" + text
    title_m = re.search(r"\[\s*([^\]]{1,30})\]\s*([^\n]{1,80})", text)
    region = title_m.group(1).strip() if title_m else ""
    name = title_m.group(2).strip() if title_m else ""
    name = re.sub(r"\s*신청하기\s*$", "", name)
    name = re.sub(r'^href="[^"]*">\s*', "", name).strip()
    name = re.split(r"\s+D-?Day\b|\s+\d+명\s*신청|\s+신청\s*\d|\s+\[\d[\d,]*원", name)[0].strip()
    if not name:
        skip = ("블로그", "방문형", "배송형", "기자단", "인스타", "릴스",
                "클립", "유튜브", "NEW", "주말", "추첨", "채널", "신청",
                "모집", "마감", "남음", "Only", "프리미엄", "MD추천")
        for line in text.splitlines():
            if len(line) < 2 or re.fullmatch(r"[\d,./:~\- ]+", line):
                continue
            if re.fullmatch(r"D\s*-\s*\d+|D-?day|오늘마감", line, re.I):
                continue
            if any(line.startswith(s) or line == s for s in skip):
                continue
            if "·" in line and len(line) <= 20:
                region = region or line
                continue
            name = line[:60]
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
    # 제공 내역: 제목 다음 줄들 중 신청/마감 표기가 아닌 첫 줄
    offer = ""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if name and name[:20] in line:
            for nxt in lines[i + 1:i + 4]:
                if not re.search(r"신청|마감|남음|Only", nxt) and len(nxt) >= 4:
                    offer = nxt[:120]
                    break
            break
    return {"campaignId": cid, "link": link, "region": region,
            "name": name, "offer": offer, "applicants": applicants,
            "recruit": recruit, "text": text}


CAPITAL_TOKENS = ["서울", "경기", "인천", "수원", "성남", "용인", "화성",
                  "안양", "안산", "평택", "의정부", "파주", "시흥", "광명",
                  "군포", "하남", "오산", "양주", "구리", "안성", "포천",
                  "의왕", "양평", "여주", "동두천", "과천", "가평", "연천",
                  "마포", "홍대", "관악", "송파", "강동", "노원", "도봉",
                  "강북", "중랑", "동대문", "성동", "구로", "양천", "금천",
                  "동작", "서대문", "중구", "시청", "신림", "건대", "잠실"]


def region_kind(text):
    """포함/추천/제외/지역밖. 제외 지역은 추천에도 넣지 않는다."""
    if any(t in text for t in EXCLUDE_TOKENS):
        return "제외"
    if any(t in text for t in INCLUDE_TOKENS):
        return "포함"
    if any(t in text for t in CAPITAL_TOKENS):
        return "추천"
    return "지역밖"


def region_ok(text):
    return region_kind(text) == "포함"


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

TIME_RANGE_RE = re.compile(
    r"(?:(월|화|수|목|금|토|일|매일|평일|주말)(?:\s*[~\-·,/]\s*"
    r"(?:월|화|수|목|금|토|일))?\s*)?"
    r"(오전|오후)?\s*(\d{1,2})[:시]\s*(\d{2})?\s*분?\s*[~\-–—]\s*"
    r"(오전|오후)?\s*(\d{1,2})[:시]\s*(\d{2})?\s*분?")


def extract_experience_time(text):
    for line in text.splitlines():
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
    """'라벨 기간 A ~ B'에서 B 날짜 추출 (연도 보존, 12월->1월이면 +1년)."""
    for label in labels:
        idx = (text or "").find(label)
        if idx < 0:
            continue
        seg = text[idx:idx + 140].split("\n")[0]
        dates = [(y, int(m), int(d)) for y, m, d in re.findall(
            r"(?:(\d{2,4})[-./년]\s*)?(\d{1,2})[-./월]\s*(\d{1,2})일?", seg)
            if 1 <= int(m) <= 12 and 1 <= int(d) <= 31]
        if len(dates) >= 2:
            (y1, m1, _), (y2, m2, d2) = dates[0], dates[-1]
            y = y2 or y1
            if y:
                y = int(y) + (2000 if int(y) < 100 else 0)
                if not y2 and m2 < m1:
                    y += 1
            return _fmt_deadline_date(y, m2, d2)
        if len(dates) == 1 and "마감" in label:
            y, m, d = dates[0]
            return _fmt_deadline_date(y, m, d)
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


def candidate_status(c, applied_ids, seen_ids):
    """후보/추천 상태 반환, 탈락이면 빈 문자열.

    포함 지역 경쟁률 5:1 이상 또는 신청 300명 이상 = 후보.
    지역 밖 서울·경기·인천 경쟁률 20:1 이상 = 추천(지역 밖 고경쟁률).
    """
    if c["campaignId"] in applied_ids or c["campaignId"] in seen_ids:
        return ""
    if not c["link"] or not c["name"]:
        return ""
    head = c["text"][:600]
    if any(t in head for t in EXCLUDE_TYPES):
        return ""
    if "모집마감" in head or "종료되었습니다" in head:
        return ""
    a, r = c["applicants"], c["recruit"]
    if not a or not r:
        return ""
    kind = region_kind(f"{c['region']} {c['name']} {head[:200]}")
    if kind == "포함" and (a / r >= 5 or a >= 300):
        return "후보"
    if kind == "추천" and a / r >= 20:
        return "추천(지역 밖 고경쟁률)"
    return ""


def fallback_candidate(cards, applied_ids, seen_ids):
    """플랫폼별 최소 1건: 기준 통과가 없을 때 가장 괜찮은 1건 추천."""
    pool = []
    for c in cards:
        if c["campaignId"] in applied_ids or c["campaignId"] in seen_ids:
            continue
        if not c["link"] or not c["name"]:
            continue
        head = c["text"][:600]
        if any(t in head for t in EXCLUDE_TYPES):
            continue
        if "모집마감" in head or "종료되었습니다" in head:
            continue
        kind = region_kind(f"{c['region']} {c['name']} {head[:200]}")
        if kind not in ("포함", "추천"):
            continue
        a, r = c["applicants"] or 0, c["recruit"] or 0
        ratio = a / r if a and r else 0
        pool.append((0 if kind == "포함" else 1, -ratio, -a, c))
    if not pool:
        return None
    pool.sort(key=lambda x: x[:3])
    return pool[0][3]


def discover_applied_path(session, page):
    """마이페이지/신청 목록 링크를 페이지에서 찾아 후보 앞에 둔다."""
    found = []
    for href in re.findall(r'href="([^"]+)"', page or ""):
        low = href.lower()
        if any(k in low for k in ("mypage", "/my/", "/my?", "apply",
                                  "application", "campaigns")) \
                and "login" not in low and "logout" not in low \
                and "sess_destroy" not in low:
            path = href if href.startswith("/") else "/" + href.split("/", 3)[-1] \
                if href.startswith("http") else href
            if path not in found:
                found.append(path)
    return found[:4]


def metric_due(now):
    """멤버십 지표는 주 1회. 월요일 아침 회차와 강제 실행에서만 1회 조회."""
    if os.environ.get(FORCE_ENV_NAME, "").strip() == "1":
        return True
    # 월요일 회차는 02:30·11:30 두 번이라 아침(02:30) 회차만 고른다.
    return now.weekday() == 0 and now.hour < 6


def extract_membership_metric(page, now):
    """멤버십 페이지 HTML에서 등급(F·B·S·G·V)·멤버십점수 추출.

    등급 표(전 등급 나열)를 현재 등급으로 오인하지 않도록 '현재/내/
    멤버십 등급' 문맥을 우선하고, 점수는 '멤버십 점수' 문맥을
    우선한다('다음 등급까지 N점' 같은 안내 문구는 제외).
    둘 다 못 찾으면 None, 점수만 못 찾으면 등급만 담아 돌려준다.
    """
    text = clean(page)
    grade = ""
    for pat in (r"(?:현재|내|회원|멤버십)\s*등급[^A-Za-z0-9]{0,20}?"
                r"([FBSGV])(?![A-Za-z])",
                r"등급\s*[:：]\s*([FBSGV])(?![A-Za-z])",
                r"([FBSGV])\s*등급"):
        m = re.search(pat, text)
        if m:
            grade = m.group(1)
            break
    score = ""
    for pat in (r"멤버십\s*(?:점수|스코어)\s*[:：]?\s*([\d,]+(?:\.\d+)?)\s*점?",
                r"(?:현재|내|보유|누적)\s*점수\s*[:：]?\s*([\d,]+(?:\.\d+)?)\s*점",
                r"점수\s*[:：]\s*([\d,]+(?:\.\d+)?)\s*점?"):
        m = re.search(pat, text)
        if m:
            raw = m.group(1).replace(",", "")
            score = float(raw) if "." in raw else int(raw)
            break
    if not grade and score == "":
        return None
    return {
        "platform": PLATFORM_NAME,
        "date": now.strftime("%Y-%m-%d"),
        "grade": grade,
        "membershipScore": score,
        "note": "멤버십 등급·점수 주 1회 확인",
        "checkedAt": now.strftime("%Y-%m-%dT%H:%M:%S+09:00"),
        "sourceUrl": BASE_URL + "/my/membership.php",
    }


def fetch_membership_metric(session, now):
    """멤버십 페이지 1회 조회로 등급·점수 추출. 추출 실패 시 확인 불가
    로그만 남기고 후보 수집을 계속하되, 제한 신호면 fetch가 STOP을 세운다."""
    if STOP or not metric_due(now):
        return []
    page = fetch(session, BASE_URL + "/my/membership.php",
                 "멤버십 등급", allow_404=True)
    if not page:
        print("멤버십 등급 확인 불가(페이지 없음/중단) -> 후보 수집 계속",
              flush=True)
        return []
    item = extract_membership_metric(page, now)
    if item is None:
        print("멤버십 등급·점수 문구 미발견(확인 불가) -> 후보 수집 계속",
              flush=True)
        return []
    print(f"멤버십 지표: 등급 {item['grade'] or '미확인'} "
          f"점수 {item['membershipScore'] if item['membershipScore'] != '' else '미확인'}",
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
        print(f"{AUTH_ENV_NAME}가 설정되지 않아 건너뜁니다.", flush=True)
        send_webhook(requests.Session(), [], [], status="config_missing",
                     reason=f"{AUTH_ENV_NAME} 미설정/빈값")
        return
    cookie = AUTH_RAW
    for prefix in ("cookie:", "Cookie:"):
        if cookie.startswith(prefix):
            cookie = cookie[len(prefix):].strip()
            break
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

    # 1단계: 내 신청 목록 (메인에서 마이페이지 링크 발견 후 후보 순차 시도)
    home = fetch(session, BASE_URL + "/", "메인", allow_404=True) or ""
    if STOP:
        send_webhook(session, [], [], counts={"detailCalls": 0})
        return
    paths = discover_applied_path(session, home)
    for p in APPLIED_PATH_CANDIDATES:
        if p not in paths:
            paths.append(p)
    print(f"신청 목록 후보 경로: {paths}", flush=True)
    page = None
    applied_cards = []
    applied_checked = False
    for path in paths[:6]:
        page = fetch(session, urljoin(BASE_URL, path),
                     f"신청 목록({path})", allow_404=True)
        if STOP:
            break
        if page is None:
            continue
        cards = parse_cards(page) if page else []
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
        print(f"{PLATFORM_NAME} 인증/접속 실패로 중단합니다. 재시도하지 않습니다.",
              flush=True)
        send_webhook(session, [], [], counts={"detailCalls": 0})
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
    for c in applied_cards:
        if status_of(c["text"]) in EXCLUDED_APPLIED_STATUSES:
            if c["campaignId"]:
                removed_applied_ids.append(str(c["campaignId"]))
            continue
        if not c["name"]:
            continue
        a, r = c["applicants"], c["recruit"]
        applied_items.append({
            "platform": PLATFORM_NAME,
            "status": status_of(c["text"]),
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
            "contact": extract_contact_detail(c["text"]),
            "link": c["link"],
            "campaignId": c["campaignId"],
            "businessGuide": extract_guide_detail(c["text"]),
            "keywords": extract_keywords_detail(c["text"]),
            "applicants": a,
            "recruit": r,
            "competitionRatio": round(a / r, 1) if a and r else "",
        })

    metric_items = fetch_membership_metric(session, now)

    # 2단계: 후보 수집 (검색 최대 4회)
    candidates = {}
    all_cards = []
    search_calls = 0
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
        cards = parse_json_cards(page) or parse_cards(page)
        all_cards.extend(cards)
        kept = 0
        for c in cards:
            st = candidate_status(c, applied_ids, candidates)
            if st:
                c["cand_status"] = st
                candidates[c["campaignId"]] = c
                kept += 1
        print(f"지역 검색 {label}: 카드 {len(cards)}건, "
              f"기준 통과 신규 {kept}건", flush=True)

    # 3단계: 신규 후보 상세 최대 8건 (체험 시간·마감 확인)
    if not candidates and not STOP:
        fb = fallback_candidate(all_cards, applied_ids, candidates)
        if fb:
            fb["cand_status"] = "추천(플랫폼별 최소 1건)"
            candidates[fb["campaignId"]] = fb
            print(f"기준 통과 후보 없음 -> 최소 1건 추천: {fb['name'][:40]}",
                  flush=True)
    ordered = sorted(
        candidates.values(),
        key=lambda c: (c.get("cand_status") != "후보",
                       -((c["applicants"] or 0) / (c["recruit"] or 1))))
    detail_calls = 0
    candidate_detail_cap = (MAX_DETAIL_CALLS - 2
                            if applied_has_blanks(applied_items)
                            else MAX_DETAIL_CALLS)
    for c in ordered:
        if detail_calls >= candidate_detail_cap or STOP:
            break
        detail_calls += 1
        detail = fetch(session, c["link"], "상세", allow_404=True) or ""
        if STOP:
            break
        text = clean(detail)
        c["offer"] = extract_offer(text, c.get("offer", ""))
        c["experience_time"] = extract_experience_time(text)
        c["apply_end"] = (
            extract_period_end(text, ["신청기간", "모집 및 선정 기간",
                                      "모집기간", "신청 기간",
                                      "리뷰어 신청기간", "캠페인 신청기간"])
            or extract_deadline(text, ["신청 마감", "모집 마감", "마감"]))
        c["review_end"] = (
            extract_period_end(text, ["리뷰 등록기간", "리뷰등록 기간",
                                      "콘텐츠 등록기간", "리뷰 기간",
                                      "리뷰 등록", "리뷰 마감"])
            or extract_deadline(text, ["리뷰 마감", "후기 마감"]))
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
            session, applied_items, detail_calls, fetch, clean,
            MAX_DETAIL_CALLS)
    candidate_items = [
        candidate_item(c, possible_time=c.get("experience_time", ""),
                       apply_end=c.get("apply_end", ""),
                       review_end=c.get("review_end", ""),
                       applied_checked=applied_checked,
                       status=c.get("cand_status", "후보"))
        for c in ordered]
    send_webhook(session, applied_items, candidate_items,
                 removed_applied_ids=removed_applied_ids,
                 applied_checked=applied_checked,
                 metric_items=metric_items,
                 status=None if applied_checked else "not_found",
                 reason="" if applied_checked else "신청 목록 경로 확인 불가",
                 counts={"detailCalls": detail_calls,
                         "appliedChecked": 1 if applied_checked else 0,
                         "removed": len(removed_applied_ids),
                         "searchCalls": search_calls,
                         "metrics": len(metric_items)})


if __name__ == "__main__":
    main()
