import os
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, unquote
import requests

REVIEWNOTE_API_URL = os.environ.get("REVIEWNOTE_API_URL", "").strip()
REVIEWNOTE_APPLIED_API_URL = os.environ.get("REVIEWNOTE_APPLIED_API_URL", "").strip()
REVIEWNOTE_AUTH = os.environ.get("REVIEWNOTE_AUTH", "").strip()
WEBHOOK_URL = os.environ["APPS_SCRIPT_WEBHOOK_URL"]


def format_date(iso_str):
    if not iso_str:
        return ""
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        kst = dt.astimezone(timezone(timedelta(hours=9)))
        return f"{kst.month}/{kst.day}"
    except Exception:
        return str(iso_str)[:10]


def build_headers(auth_raw):
    auth_val = auth_raw
    for prefix in ("cookie:", "Cookie:", "authorization:", "Authorization:"):
        if auth_val.startswith(prefix):
            auth_val = auth_val[len(prefix):].strip()

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Accept": "application/json, text/plain, */*",
        "Referer": "https://www.reviewnote.co.kr/",
    }

    if auth_val.lower().startswith("bearer "):
        headers["Authorization"] = auth_val
    elif "=" in auth_val:
        headers["Cookie"] = auth_val
    else:
        headers["Authorization"] = f"Bearer {auth_val}"

    return headers


def extract_campaigns(data):
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        return (
            data.get("objects")
            or data.get("items")
            or data.get("data")
            or data.get("campaigns")
            or data.get("list")
            or []
        )
    return []


def fetch_json(url, headers):
    res = requests.get(url, headers=headers, timeout=30)
    if res.status_code in (401, 403):
        raise RuntimeError(
            f"리뷰노트 인증 만료 또는 오류 (HTTP {res.status_code}): REVIEWNOTE_AUTH 값을 갱신해 주세요."
        )
    res.raise_for_status()
    try:
        return res.json()
    except Exception:
        preview = res.text[:200].replace("\n", " ")
        raise RuntimeError(
            f"JSON 응답이 아닙니다 (HTTP {res.status_code}, Content-Type: {res.headers.get('Content-Type')}). "
            f"응답 미리보기: {preview!r}"
        )


def fetch_campaign_detail(cid, headers):
    if not cid:
        return {}
    try:
        url = f"https://www.reviewnote.co.kr/api/campaign?id={cid}"
        res = requests.get(url, headers=headers, timeout=15)
        if res.status_code == 200:
            data = res.json()
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def build_applied_candidate_urls(base_url):
    if REVIEWNOTE_APPLIED_API_URL:
        return [REVIEWNOTE_APPLIED_API_URL]

    decoded = unquote(base_url)
    candidates = []

    # 기존 URL의 SELECT / SELECTED / APPROVED 상태값을 신청 상태값 후보로 자동 치환
    status_pattern = re.compile(r"SELECTED|SELECT|APPROVED")
    if status_pattern.search(decoded):
        for target_status in ("APPLY", "APPLIED", "WAIT", "PENDING", "READY"):
            replaced_raw = status_pattern.sub(target_status, base_url)
            if replaced_raw != base_url and replaced_raw not in candidates:
                candidates.append(replaced_raw)

            replaced_decoded = status_pattern.sub(target_status, decoded)
            re_encoded = quote(replaced_decoded, safe=":/?&=%[]{},\"'")
            if re_encoded != base_url and re_encoded not in candidates:
                candidates.append(re_encoded)

    return candidates


def map_status_label(campaign):
    applies = campaign.get("applies")
    raw_status = ""
    if isinstance(applies, list) and applies and isinstance(applies[0], dict):
        raw_status = str(applies[0].get("status") or "").upper()

    mapping = {
        "APPROVED": "선정",
        "SELECTED": "선정",
        "SELECT": "선정",
        "APPLY": "신청중",
        "APPLIED": "신청중",
        "WAIT": "신청중",
        "PENDING": "신청중",
        "READY": "신청중",
        "REJECTED": "미선정",
        "FAIL": "미선정",
        "CANCELED": "취소",
        "CANCEL": "취소",
    }
    return mapping.get(raw_status, raw_status or "신청중")


def parse_region(c):
    city = (c.get("city") or "").strip()
    sido_obj = c.get("sido")
    sido_name = (sido_obj.get("name") or "").strip() if isinstance(sido_obj, dict) else ""
    return f"{city} {sido_name}".strip()


def fetch_applied_campaigns(headers):
    candidate_urls = build_applied_candidate_urls(REVIEWNOTE_API_URL)
    for url in candidate_urls:
        try:
            data = fetch_json(url, headers)
            campaigns = extract_campaigns(data)
            if campaigns:
                print(f"신청내역 API 자동 매칭 성공 ({len(campaigns)}건)")
                return campaigns
        except Exception:
            continue
    return []


def main():
    if not REVIEWNOTE_API_URL or not REVIEWNOTE_AUTH:
        print("REVIEWNOTE_API_URL 또는 REVIEWNOTE_AUTH가 설정되지 않아 건너뜁니다.")
        return

    headers = build_headers(REVIEWNOTE_AUTH)

    # 1. 선정된 캠페인 수집 (기존 로직 유지)
    selected_data = fetch_json(REVIEWNOTE_API_URL, headers)
    selected_campaigns = extract_campaigns(selected_data)

    items = []
    for c in selected_campaigns:
        if not isinstance(c, dict):
            continue

        applies = c.get("applies")
        if isinstance(applies, list) and applies:
            if not any(isinstance(a, dict) and a.get("status") == "APPROVED" for a in applies):
                continue

        store_name = (c.get("title") or "").strip()
        if not store_name:
            continue

        cid = c.get("id")
        link = f"https://www.reviewnote.co.kr/campaigns/{cid}" if cid else ""
        channel = (c.get("channel") or "").upper()
        target_sheet = "릴스 체험단" if channel in ("INSTAGRAM", "REELS", "CLIP", "SHORTS") else "블로그 체험단"

        items.append({
            "targetSheet": target_sheet,
            "platform": "리뷰노트",
            "region": parse_region(c),
            "storeName": store_name,
            "deadline": format_date(c.get("reviewEndAt") or c.get("extendedReviewEndAt")),
            "availableTime": (c.get("scheduleInformation") or c.get("possibleTime") or "").strip(),
            "benefit": (c.get("offer") or "").strip(),
            "note": "체험중",
            "link": link,
        })

    # 2. 신청한 캠페인 수집 -> 신청내역 시트용
    applied_campaigns = fetch_applied_campaigns(headers)
    applied_items = []

    for c in applied_campaigns:
        if not isinstance(c, dict):
            continue

        store_name = (c.get("title") or "").strip()
        if not store_name:
            continue

        cid = c.get("id")
        possible_days = (c.get("possibleDays") or "").strip()
        possible_time = (c.get("possibleTime") or c.get("scheduleInformation") or "").strip()
        impossible_days = (c.get("impossibleDays") or "").strip()
        contact = (c.get("contact") or "").strip()
        offer = (c.get("offer") or "").strip()
        apply_end = c.get("applyEndAt")
        review_end = c.get("reviewEndAt") or c.get("extendedReviewEndAt")

        # 목록 응답에 시간/요일 정보가 없으면 상세 API로 보강
        if cid and not possible_days and not possible_time:
            detail = fetch_campaign_detail(cid, headers)
            possible_days = (detail.get("possibleDays") or "").strip()
            possible_time = (detail.get("possibleTime") or detail.get("scheduleInformation") or "").strip()
            impossible_days = (detail.get("impossibleDays") or "").strip()
            contact = contact or (detail.get("contact") or "").strip()
            offer = offer or (detail.get("offer") or "").strip()
            apply_end = apply_end or detail.get("applyEndAt")
            review_end = review_end or detail.get("reviewEndAt") or detail.get("extendedReviewEndAt")

        applied_items.append({
            "platform": "리뷰노트",
            "status": map_status_label(c),
            "region": parse_region(c),
            "storeName": store_name,
            "benefit": offer,
            "possibleDays": possible_days,
            "possibleTime": possible_time,
            "impossibleDays": impossible_days,
            "applyEndAt": format_date(apply_end),
            "reviewEndAt": format_date(review_end),
            "contact": contact,
            "link": f"https://www.reviewnote.co.kr/campaigns/{cid}" if cid else "",
            "campaignId": str(cid) if cid else "",
        })

    if not items and not applied_items:
        print("리뷰노트 추출 항목 없음")
        return

    print(f"리뷰노트 선정 {len(items)}건 / 신청내역 {len(applied_items)}건 추출됨. 시트 웹훅 전송 중...")
    hook_res = requests.post(
        WEBHOOK_URL,
        json={"items": items, "appliedItems": applied_items},
        timeout=30,
    )
    hook_res.raise_for_status()
    print("시트 반영 결과:", hook_res.text)


if __name__ == "__main__":
    main()
