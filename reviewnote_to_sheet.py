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
                    r"[^.。\n]*(?:오전|오후|\d{1,2}\s*시|\d
