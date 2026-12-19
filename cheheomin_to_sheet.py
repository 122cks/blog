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
- 실행 창: 11:00·20:00 KST부터 10분. 수동 검증은 CHEHEOMIN_FORCE_RUN=1.
- 실패·제한 신호 시 그 회차 중단, 재시도 없음.
"""
import html
import os
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urljoin

import requests

BASE_URL = "https://cheheomin.com"
WEBHOOK_URL = os.environ.get("APPS_SCRIPT_WEBHOOK_URL", "").strip()
AUTH_RAW = os.environ.get("CHEHEOMIN_AUTH", "").strip()

SCHEDULE_TIMES_KST = {(11, 0), (20, 0)}
SCHEDULE_WINDOW_MINUTES = 10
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
                       "captcha", "Too Many Requests"]

STOP = False
LAST_REQUEST_AT = 0.0


def kst_now():
    return datetime.now(timezone(timedelta(hours=9)))


def schedule_allowed(now):
    if os.environ.get("CHEHEOMIN_FORCE_RUN", "").strip() == "1":
        return True, f"KST {now:%Y-%m-%d %H:%M} 강제 실행(수동 검증)"
    mins = now.hour * 60 + now.minute
    for h, m in SCHEDULE_TIMES_KST:
        if h * 60 + m <= mins < h * 60 + m + SCHEDULE_WINDOW_MINUTES:
            return True, f"KST {now:%Y-%m-%d %H:%M} 허용 ({h:02d}:{m:02d} 실행)"
    return False, f"KST {now:%H:%M} (허용: 11:00, 20:00 창)"


def clean(raw):
    txt = re.sub(r"<br\s*/?>", "\n", raw or "", flags=re.I)
    txt = re.sub(r"</p>|</div>|</li>|</tr>|</a>", "\n", txt, flags=re.I)
    txt = re.sub(r"<[^>]+>", " ", txt)
    lines = [re.sub(r"[ \t]+", " ", l).strip()
             for l in html.unescape(txt).splitlines()]
    return "\n".join(l for l in lines if l).strip()


def stop_timeout(label, exc):
    global STOP
    STOP = True
    print(f"{label} 요청 타임아웃({type(exc).__name__}) 재시도 후에도 실패 "
          "-> 서버 지연으로 이번 회차 중단", flush=True)


def stop_fail(label, exc):
    global STOP
    STOP = True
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
        STOP = True
        print(f"{label} HTTP {res.status_code} -> 중단, 재시도 없음", flush=True)
        return ""
    if "/login" in final or "/signin" in final or "auth/login" in final:
        STOP = True
        print(f"{label} 로그인 페이지로 이동 -> 인증 만료 추정, 중단. "
              "CHEHEOMIN_AUTH 값을 갱신해 주세요.", flush=True)
        return ""
    for phrase in RESTRICTION_PHRASES:
        if phrase.lower() in res.text.lower():
            STOP = True
            print(f"{label} 제한/캡차 문구('{phrase}') -> 중단, 재시도 없음", flush=True)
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


def card_dict(link, ctype, cid, inner):
    text = clean(inner)
    # 제목: [지역] 업체명 형태 우선
    title_m = re.search(r"\[([^\]]{1,30})\]\s*([^\n]{1,60})", text)
    region = title_m.group(1).strip() if title_m else ""
    name = title_m.group(2).strip() if title_m else ""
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


def extract_deadline(text, keywords):
    for kw in keywords:
        m = re.search(kw + r"[^\d]{0,12}(\d{4})[-./](\d{1,2})[-./](\d{1,2})", text)
        if m:
            return f"{int(m.group(2))}/{int(m.group(3))}"
        m = re.search(kw + r"[^\d]{0,12}(\d{1,2})[-./](\d{1,2})", text)
        if m:
            return f"{int(m.group(1))}/{int(m.group(2))}"
    return ""


def status_of(text):
    for label in ["선정", "신청중", "신청", "확인", "사용", "종료", "미선정"]:
        if label in text:
            return "선정(체험중)" if label == "선정" else (
                "신청중" if label in ("신청중", "신청") else label)
    return "신청중"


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


def main():
    now = kst_now()
    allowed, reason = schedule_allowed(now)
    if not allowed:
        print(f"체험인 스케줄 실행 건너뜀 ({reason})", flush=True)
        return
    if not AUTH_RAW:
        print("CHEHEOMIN_AUTH가 설정되지 않아 건너뜁니다.", flush=True)
        return
    if not WEBHOOK_URL:
        print("APPS_SCRIPT_WEBHOOK_URL이 설정되지 않아 건너뜁니다.", flush=True)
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

    # 1단계: 내 신청 목록 (경로 후보 순차 시도, 404만 다음 후보)
    page = None
    for path in APPLIED_PATH_CANDIDATES:
        page = fetch(session, BASE_URL + path, f"신청 목록({path})", allow_404=True)
        if STOP:
            break
        if page is not None:
            print(f"신청 목록 경로 확정: {path}", flush=True)
            break
    if STOP:
        print("체험인 인증/접속 실패로 이번 회차 중단합니다. 재시도하지 않습니다.", flush=True)
        return
    if page is None:
        print("신청 목록 경로 후보가 모두 404 -> 중단, 재시도 없음. "
              "실제 마이페이지 경로 확인이 필요합니다.", flush=True)
        return
    applied_cards = parse_cards(page)
    applied_ids = {c["campaignId"] for c in applied_cards if c["campaignId"]}
    print(f"신청 목록 카드 {len(applied_cards)}건 추출", flush=True)
    if not applied_cards:
        print("신청 목록 카드 0건: 실제 신청 0건으로 확인된 상태와 일치 "
              "(2026-12-19 확인). 인증은 통과한 것으로 봅니다.", flush=True)

    applied_items = []
    for c in applied_cards:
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
    for c in ordered:
        if detail_calls >= MAX_DETAIL_CALLS or STOP:
            break
        detail_calls += 1
        detail = fetch(session, BASE_URL + f"/api/v1/campaigns/visit/{c['campaignId']}",
                       "상세 API", allow_404=True) or ""
        if STOP:
            break
        text = clean(detail)
        c["experience_time"] = ""
        m = re.search(r"((?:월|화|수|목|금|토|일|매일|평일|주말)[^\n]{0,30}?\d{1,2}:\d{2}\s*[~\-]\s*\d{1,2}:\d{2})", text)
        if m:
            c["experience_time"] = m.group(1).strip()
        c["review_deadline"] = extract_deadline(text, ["리뷰 마감", "후기 마감", "리뷰 등록"])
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

    if STOP and not applied_items:
        print("요청 실패로 시트 전송 없이 중단합니다.", flush=True)
        return
    session.headers.pop("Cookie", None)  # 인증 쿠키는 웹훅으로 보내지 않는다
    hook = session.post(WEBHOOK_URL, json={
        "items": [],
        "appliedItems": applied_items,
        "removedAppliedIds": [],
    }, timeout=30)
    hook.raise_for_status()
    print("시트 반영 결과:", hook.text[:500], flush=True)


if __name__ == "__main__":
    main()
