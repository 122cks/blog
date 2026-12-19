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
- 실행 창: 10:45·19:45 KST부터 10분(리뷰노트 10:00·19:00, 미블 10:15·19:15,
  강남맛집 10:30·19:30과 겹치지 않음). 수동 검증은 FOURBLOG_FORCE_RUN=1.
- 인증 만료·실패·제한 신호 시 그 회차 중단, 재시도 없음.
"""
import html
import os
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin

import requests

BASE_URL = "https://4blog.net"
WEBHOOK_URL = os.environ.get("APPS_SCRIPT_WEBHOOK_URL", "").strip()
AUTH_RAW = os.environ.get("FOURBLOG_AUTH", "").strip()

SCHEDULE_TIMES_KST = {(10, 45), (19, 45)}
SCHEDULE_WINDOW_MINUTES = 10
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


def kst_now():
    return datetime.now(timezone(timedelta(hours=9)))


def schedule_allowed(now):
    if os.environ.get("FOURBLOG_FORCE_RUN", "").strip() == "1":
        return True, f"KST {now:%Y-%m-%d %H:%M} 강제 실행(수동 검증)"
    mins = now.hour * 60 + now.minute
    for h, m in SCHEDULE_TIMES_KST:
        if h * 60 + m <= mins < h * 60 + m + SCHEDULE_WINDOW_MINUTES:
            return True, f"KST {now:%Y-%m-%d %H:%M} 허용 ({h:02d}:{m:02d} 실행)"
    return False, f"KST {now:%H:%M} (허용: 10:45, 19:45 창)"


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
        STOP = True
        print(f"{label} HTTP {res.status_code} -> 중단, 재시도 없음", flush=True)
        return ""
    res.encoding = res.apparent_encoding or "utf-8"
    if is_login_page(res.url or "", res.text):
        STOP = True
        print(f"{label} 로그인 페이지로 이동 -> 인증 만료 추정, 중단. "
              "FOURBLOG_AUTH 값을 갱신해 주세요.", flush=True)
        return ""
    for phrase in RESTRICTION_PHRASES:
        if phrase.lower() in res.text.lower():
            STOP = True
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


def status_of(text):
    for label in ["미선정", "선정", "참여중", "진행중", "신청중", "종료", "완료"]:
        if label in text:
            return "선정(체험중)" if label in ("선정", "참여중", "진행중") else label
    return "신청중"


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
        "applyEndAt": (f"{int(recruit_dates.group(2))}/{int(recruit_dates.group(3))}"
                       if recruit_dates else ""),
        "reviewEndAt": (f"{int(review_dates.group(2))}/{int(review_dates.group(3))}"
                        if review_dates else ""),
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
        if cards or any(marker in page for marker in APPLIED_PAGE_MARKERS):
            print(f"신청 목록 경로 확정: {path} (카드 {len(cards)}건)", flush=True)
            return cards
        title = re.search(r"<title>(.*?)</title>", page, re.S)
        print(f"신청 목록 후보 {path}: 캠페인 카드·마이페이지 표식 없음"
              f"(제목: {clean(title.group(1))[:40] if title else '없음'}) -> 다음 후보",
              flush=True)
    print("신청 목록 경로 후보를 모두 확인했으나 찾지 못해 이번 회차 중단합니다. "
          "마이페이지 > 내 캠페인 주소 확인이 필요합니다.", flush=True)
    return None


def main():
    now = kst_now()
    allowed, reason = schedule_allowed(now)
    if not allowed:
        print(f"포블로그 스케줄 실행 건너뜀 ({reason})", flush=True)
        return
    if not AUTH_RAW:
        print("FOURBLOG_AUTH가 설정되지 않아 건너뜁니다.", flush=True)
        return
    if not WEBHOOK_URL:
        print("APPS_SCRIPT_WEBHOOK_URL이 설정되지 않아 건너뜁니다.", flush=True)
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
        return
    applied_ids = {c["campaignId"] for c in applied_cards}
    print(f"신청 목록 카드 {len(applied_cards)}건 추출", flush=True)

    applied_items = []
    skipped_history = 0
    for c in applied_cards:
        if not c["name"]:
            continue
        # 신청캠페인 목록에는 과거 이력(수십 건)이 섞여 있어 종료·완료·미선정은
        # 신청내역에 다시 넣지 않는다(후보 제외용 applied_ids에는 전부 포함).
        if status_of(c["text"]) in ("종료", "완료", "미선정"):
            skipped_history += 1
            continue
        a, r = c["applicants"], c["recruit"]
        applied_items.append({
            "platform": "포블로그",
            "status": status_of(c["text"]),
            "region": c["region"],
            "storeName": c["name"],
            "benefit": c["offer"],
            "possibleDays": "",
            "possibleTime": "",
            "impossibleDays": "",
            "applyEndAt": c["applyEndAt"],
            "reviewEndAt": c["reviewEndAt"],
            "contact": "",
            "link": c["link"],
            "campaignId": c["campaignId"],
            "businessGuide": "",
            "keywords": "",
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
    for c in ordered:
        if detail_calls >= MAX_DETAIL_CALLS or STOP:
            break
        detail_calls += 1
        detail = fetch(session, c["link"], "상세")
        if STOP:
            break
        info = parse_detail(detail)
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
