"""강남맛집 캠페인 목록 파싱 -> 체험단 시트 웹훅 전송.

로그인 없이 볼 수 있는 캠페인 목록만 가져온다.
신청 목록 대조는 자동 로그인 실패 문제로 하지 않으며,
모든 항목에 status="신청목록 확인불가"를 붙인다.

접속 제한 예방(리뷰노트 방식):
- 하루 2번, 10:30/19:30 KST 정각 실행만 허용(10분 창).
  리뷰노트(10:00/19:00)와 겹치지 않는다.
- 지역 검색(목록 페이지) 최대 3회, 상세 조회 최대 5회, 간격 10초.
- 목록/상세 중 하나라도 실패(429 포함)하면 그 회차 요청을 전부 멈추고
  재시도하지 않는다.
자격증명은 코드에 넣지 않는다. 웹훅 URL은 환경변수로만 받는다.
"""

import html
import os
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin

import requests

BASE_URL = "https://xn--939au0g4vj8sq.net"
WEBHOOK_URL = os.environ.get("APPS_SCRIPT_WEBHOOK_URL", "").strip()

# 목록 URL은 환경변수로 교체 가능(쉼표 구분, 최대 3개만 사용)
DEFAULT_LIST_URLS = [BASE_URL + "/", BASE_URL + "/cp/"]
_env_urls = [u.strip() for u in os.environ.get("GANGNAM_LIST_URLS", "").split(",") if u.strip()]
LIST_URLS = (_env_urls or DEFAULT_LIST_URLS)[:3]

SCHEDULE_TIMES_KST = {(10, 30), (19, 30)}
SCHEDULE_WINDOW_MINUTES = 25  # GitHub 스케줄 지연(최대 20분 관측) 흡수
MAX_DETAIL_CALLS = min(int(os.environ.get("GANGNAM_DETAIL_LIMIT", "5").strip() or "5"), 5)
DETAIL_REQUEST_DELAY = 10.0
LIST_PAGE_DELAY = 10.0

STOP_REQUESTS = False

INCLUDE_REGIONS = ["부천", "인천", "강서", "영등포", "김포"]
EXCLUDE_REGIONS = [
    "종로", "용산", "천호", "광진", "성북", "동작", "서초", "강남구",
    "은평", "고양", "연수", "송도", "강화", "미추홀", "남동", "영종",
    "검단", "원미",
]


def get_kst_now():
    return datetime.now(timezone(timedelta(hours=9)))


def is_schedule_allowed(kst_now):
    # 2026-12-18 사용자 지시: 주말까지 접속 중단, 2026-12-21(월)부터 재개
    if kst_now.strftime("%Y-%m-%d") < "2026-12-21":
        return False, f"KST {kst_now.strftime('%Y-%m-%d %H:%M')} 강남맛집 접속 중단 기간 (2026-12-21 월요일부터 재개)"
    if os.environ.get("GANGNAM_FORCE_RUN", "").strip() == "1":
        return True, f"KST {kst_now.strftime('%Y-%m-%d %H:%M')} 사용자 강제 실행"
    for hour, minute in SCHEDULE_TIMES_KST:
        start = hour * 60 + minute
        now_minutes = kst_now.hour * 60 + kst_now.minute
        if start <= now_minutes < start + SCHEDULE_WINDOW_MINUTES:
            return True, f"KST {kst_now.strftime('%Y-%m-%d %H:%M')} 허용 ({hour:02d}:{minute:02d} 실행)"
    return False, f"KST {kst_now.strftime('%H:%M')} (허용 시각: 10:30, 19:30 정각 실행만)"


def clean_text(raw):
    text = re.sub(r"<br\s*/?>", "\n", raw or "", flags=re.I)
    text = re.sub(r"</p>|</div>|</li>|</tr>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line).strip()


def fetch_html(session, url, label):
    """실패하면 STOP_REQUESTS를 세우고 빈 문자열 반환. 재시도 없음."""
    global STOP_REQUESTS
    if STOP_REQUESTS:
        print("이전 요청 실패로 이번 회차 강남맛집 요청을 중단합니다.", flush=True)
        return ""
    try:
        res = session.get(url, timeout=45)
    except Exception as exc:
        STOP_REQUESTS = True
        print(f"{label} 요청 실패({type(exc).__name__}) -> 이번 회차 추가 요청 중단", flush=True)
        return ""
    if res.status_code != 200:
        STOP_REQUESTS = True
        print(f"{label} HTTP {res.status_code} -> 이번 회차 추가 요청 중단", flush=True)
        return ""
    if "비정상적인 접근" in res.text or "서비스 제한" in res.text:
        STOP_REQUESTS = True
        print(f"{label} 제한 문구 감지 -> 이번 회차 추가 요청 중단", flush=True)
        return ""
    res.encoding = res.apparent_encoding or "utf-8"
    return res.text


def parse_campaign_links(page_html, page_url):
    """상세 링크(/cp/?id=숫자) 기준으로 캠페인 후보 추출."""
    found = {}
    for m in re.finditer(r'href=["\']([^"\']*?/cp/\?[^"\']*?id=(\d+)[^"\']*)["\']', page_html, re.I):
        href, cid = m.group(1), m.group(2)
        if cid in found:
            continue
        # 링크 주변 텍스트를 카드 내용으로 사용
        start = max(0, m.start() - 300)
        end = min(len(page_html), m.end() + 800)
        card_text = clean_text(page_html[start:end])
        found[cid] = {
            "campaignId": cid,
            "link": urljoin(page_url, html.unescape(href)),
            "cardText": card_text,
        }
    return list(found.values())


def extract_counts(text):
    applicants = recruit = None
    m = re.search(r"신청\s*[:：]?\s*(\d+)\s*명?\s*[/·]\s*모집\s*[:：]?\s*(\d+)", text)
    if not m:
        m = re.search(r"(\d+)\s*/\s*(\d+)\s*명", text)
    if m:
        applicants, recruit = int(m.group(1)), int(m.group(2))
    return applicants, recruit


def extract_deadline(text, keywords):
    for kw in keywords:
        m = re.search(kw + r"[^\d]{0,10}(\d{4})[-./](\d{1,2})[-./](\d{1,2})", text)
        if m:
            return f"{int(m.group(2))}/{int(m.group(3))}"
        m = re.search(kw + r"[^\d]{0,10}(\d{1,2})[-./](\d{1,2})", text)
        if m:
            return f"{int(m.group(1))}/{int(m.group(2))}"
    return ""


def region_of(text):
    for region in INCLUDE_REGIONS:
        if region in text:
            return region
    return ""


def is_excluded(text):
    return any(region in text for region in EXCLUDE_REGIONS)


def title_of(card_text):
    lines = [line for line in card_text.splitlines() if len(line) >= 2]
    return lines[0][:80] if lines else ""


def main():
    kst_now = get_kst_now()
    allowed, reason = is_schedule_allowed(kst_now)
    if not allowed:
        print(f"강남맛집 스케줄 실행 건너뜀 ({reason})", flush=True)
        return
    if not WEBHOOK_URL:
        print("APPS_SCRIPT_WEBHOOK_URL이 설정되지 않아 건너뜁니다.", flush=True)
        return

    session = requests.Session()
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Accept": "text/html,application/xhtml+xml",
        "Referer": BASE_URL + "/",
    })

    candidates = {}
    for idx, url in enumerate(LIST_URLS):
        if idx:
            time.sleep(LIST_PAGE_DELAY)
        print(f"목록 조회 {idx + 1}/{len(LIST_URLS)}: {url}", flush=True)
        page = fetch_html(session, url, "목록")
        if STOP_REQUESTS:
            break
        for item in parse_campaign_links(page, url):
            candidates.setdefault(item["campaignId"], item)

    print(f"목록에서 캠페인 링크 {len(candidates)}건 추출", flush=True)
    items = []
    detail_calls = 0
    for item in candidates.values():
        text = item["cardText"]
        region = region_of(text)
        if not region or is_excluded(text):
            continue
        applicants, recruit = extract_counts(text)
        ratio = round(applicants / recruit, 1) if applicants and recruit else None
        if ratio is not None and ratio < 5 and not (applicants and applicants >= 300):
            continue

        detail_text = ""
        if detail_calls < MAX_DETAIL_CALLS and not STOP_REQUESTS:
            detail_calls += 1
            time.sleep(DETAIL_REQUEST_DELAY)
            detail_html = fetch_html(session, item["link"], "상세")
            if detail_html:
                detail_text = clean_text(detail_html)
        full_text = text + "\n" + detail_text

        items.append({
            "platform": "강남맛집",
            "status": "신청목록 확인불가",
            "region": region,
            "storeName": title_of(text),
            "benefit": "",
            "possibleDays": "",
            "possibleTime": "",
            "impossibleDays": "",
            "applyEndAt": extract_deadline(full_text, ["신청 마감", "모집 마감", "마감"]),
            "reviewEndAt": extract_deadline(full_text, ["리뷰 마감", "후기 마감"]),
            "contact": "",
            "link": item["link"],
            "campaignId": item["campaignId"],
            "businessGuide": "",
            "keywords": "",
            "applicants": applicants,
            "recruit": recruit,
            "competitionRatio": ratio,
        })

    if STOP_REQUESTS and not items:
        print("요청 실패로 이번 회차 강남맛집 파싱을 중단합니다. 재시도하지 않습니다.", flush=True)
        return
    if not items:
        print("강남맛집 조건 맞는 캠페인 없음", flush=True)
        return

    print(f"강남맛집 캠페인 {len(items)}건 (상세조회 {detail_calls}회). 시트 웹훅 전송 중...", flush=True)
    hook_res = session.post(
        WEBHOOK_URL,
        json={
            "items": [],
            "appliedItems": items,  # 신청내역 upsert 키(리뷰노트와 동일). gangnamItems는 웹훅 미처리였음
            "removedAppliedIds": [],
        },
        timeout=30,
    )
    hook_res.raise_for_status()
    print("시트 반영 결과:", hook_res.text, flush=True)


if __name__ == "__main__":
    main()
