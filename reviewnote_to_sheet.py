import os
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit, urlunsplit
import requests

REVIEWNOTE_API_URL = os.environ.get("REVIEWNOTE_API_URL", "").strip()
REVIEWNOTE_APPLIED_API_URL = os.environ.get("REVIEWNOTE_APPLIED_API_URL", "").strip()
REVIEWNOTE_AUTH = os.environ.get("REVIEWNOTE_AUTH", "").strip()
WEBHOOK_URL = os.environ["APPS_SCRIPT_WEBHOOK_URL"]

MY_CAMPAIGN_REFERER = "https://www.reviewnote.co.kr/users/my_campaign?menuLayout=true"
TARGET_COUNT = 50
MAX_PAGES = 6

TIME_FIELD_KEYS = [
    "scheduleInformation",
    "possibleTime",
    "visitTime",
    "availableTime",
    "businessHours",
    "openTime",
    "useTime",
    "reservationTime",
    "timeGuide",
    "visitGuide",
    "reservationGuide",
    "guide",
    "notice",
    "description",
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
        "Referer": MY_CAMPAIGN_REFERER,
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


def update_query_params(url, updates):
    parts = urlsplit(url)
    params = dict(parse_qsl(parts.query, keep_blank_values=True))
    for k, v in updates.items():
        params[k] = str(v)
    new_query = urlencode(params, doseq=True)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, new_query, parts.fragment))


def fetch_campaigns_paginated(base_url, headers, target_count=TARGET_COUNT):
    parts = urlsplit(base_url)
    params = dict(parse_qsl(parts.query, keep_blank_values=True))

    size_key = None
    for k in ("limit", "size", "perPage", "per_page", "count"):
        if k in params:
            size_key = k
            break

    first_url = update_query_params(base_url, {size_key: target_count}) if size_key else base_url

    collected = []
    seen_ids = set()

    def add_unique(campaigns):
        added = 0
        for c in campaigns:
            if not isinstance(c, dict):
                continue
            cid = c.get("id") or c.get("title")
            if cid in seen_ids:
                continue
            seen_ids.add(cid)
            collected.append(c)
            added += 1
        return added

    first_data = fetch_json(first_url, headers)
    first_batch = extract_campaigns(first_data)
    add_unique(first_batch)

    if len(collected) >= target_count or not first_batch:
        return collected[:target_count]

    page_key = next((k for k in ("page", "pageNum", "pageNumber") if k in params), None)
    offset_key = next((k for k in ("offset", "skip") if k in params), None)

    batch_size = len(first_batch)
    start_page = int(params[page_key]) if (page_key and params[page_key].isdigit()) else 0
    start_offset = int(params[offset_key]) if (offset_key and params[offset_key].isdigit()) else 0

    for step in range(1, MAX_PAGES):
        if len(collected) >= target_count:
            break

        if page_key:
            next_url = update_query_params(first_url, {page_key: start_page + step})
        elif offset_key:
            next_url = update_query_params(first_url, {offset_key: start_offset + step * batch_size})
        else:
            next_url = update_query_params(first_url, {"page": step})

        try:
            data = fetch_json(next_url, headers)
            batch = extract_campaigns(data)
        except Exception:
            break

        if not batch:
            break

        if add_unique(batch) == 0:
            break

    return collected[:target_count]


def fetch_campaign_detail(cid, headers):
    if not cid:
        return {}
    for url in (
        f"https://www.reviewnote.co.kr/api/campaign?id={cid}",
        f"https://www.reviewnote.co.kr/api/campaigns/{cid}",
    ):
        try:
            res = requests.get(url, headers=headers, timeout=15)
            if res.status_code == 200:
                data = res.json()
                if isinstance(data, dict):
                    inner = data.get("data") if isinstance(data.get("data"), dict) else data
                    if isinstance(inner, dict):
                        return inner
        except Exception:
            continue
    return {}


def extract_contact(obj):
    if not isinstance(obj, dict):
        return ""
    for key in CONTACT_FIELD_KEYS:
        val = str(obj.get(key) or "").strip()
        if val:
            return val
    # 안내문 안에 전화번호가 적혀 있는 경우 추출
    for key in ("reservationGuide", "visitGuide", "guide", "notice", "description"):
        val = str(obj.get(key) or "")
        if val:
            m = re.search(
                r"(?:010|011|016|017|018|019|02|031|032|033|041|042|043|044|051|052|053|054|055|061|062|063|064|070|050\d)[-\s.)]?\d{3,4}[-\s.]?\d{4}",
                val,
            )
            if m:
                return re.sub(r"\s+", "", m.group(0))
    return ""


def extract_available_time(obj):
    if not isinstance(obj, dict):
        return ""

    days = str(obj.get("possibleDays") or "").strip()
    impossible = str(obj.get("impossibleDays") or "").strip()

    for key in TIME_FIELD_KEYS:
        val = obj.get(key)
        if isinstance(val, list):
            val = ", ".join(str(x).strip() for x in val if str(x).strip())
        if isinstance(val, str):
            text = re.sub(r"<[^>]+>", " ", val)
            text = re.sub(r"\s+", " ", text).strip()
            if not text:
                continue
            if key in ("guide", "visitGuide", "reservationGuide", "notice", "description"):
                matches = re.findall(
                    r"[^.。\n]*(?:오전|오후|\d{1,2}\s*시|\d{1,2}:\d{2}|월~|평일|주말|방문\s*가능|예약\s*가능)[^.。\n]*",
                    text,
                )
                if matches:
                    text = " / ".join(m.strip() for m in matches[:2])
                else:
                    continue
            combined = text
            if days and days not in combined:
                combined = f"{days} {combined}".strip()
            if impossible:
                combined = f"{combined} (불가: {impossible})"
            return combined[:120]

    if days:
        return f"{days} (불가: {impossible})" if impossible else days
    return ""


def build_applied_candidate_urls(base_url):
    if REVIEWNOTE_APPLIED_API_URL:
        return [REVIEWNOTE_APPLIED_API_URL]

    decoded = unquote(base_url)
    candidates = []

    status_pattern = re.compile(r"SELECTED|SELECT|APPROVED|ALL", re.IGNORECASE)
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
            campaigns = fetch_campaigns_paginated(url, headers, TARGET_COUNT)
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

    # 1. 선정된 캠페인 수집 (최대 50건)
    selected_campaigns = fetch_campaigns_paginated(REVIEWNOTE_API_URL, headers, TARGET_COUNT)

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

        avail_time = extract_available_time(c)
        contact = extract_contact(c)
        detail = {}
        if cid and (not avail_time or not contact):
            detail = fetch_campaign_detail(cid, headers)
            avail_time = avail_time or extract_available_time(detail)
            contact = contact or extract_contact(detail)

        items.append({
            "targetSheet": target_sheet,
            "platform": "리뷰노트",
            "region": parse_region(c),
            "storeName": store_name,
            "deadline": format_date(c.get("reviewEndAt") or c.get("extendedReviewEndAt")),
            "availableTime": avail_time,
            "benefit": (c.get("offer") or detail.get("offer") or "").strip(),
            "note": "체험중",
            "link": link,
            "contact": contact,
        })

    # 2. 신청한 캠페인 수집 -> 신청내역 시트용 (최대 50건)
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
        possible_time = extract_available_time(c)
        impossible_days = (c.get("impossibleDays") or "").strip()
        contact = extract_contact(c)
        offer = (c.get("offer") or "").strip()
        apply_end = c.get("applyEndAt")
        review_end = c.get("reviewEndAt") or c.get("extendedReviewEndAt")

        if cid and (not possible_time or not contact):
            detail = fetch_campaign_detail(cid, headers)
            possible_days = possible_days or (detail.get("possibleDays") or "").strip()
            possible_time = possible_time or extract_available_time(detail)
            impossible_days = impossible_days or (detail.get("impossibleDays") or "").strip()
            contact = contact or extract_contact(detail)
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
