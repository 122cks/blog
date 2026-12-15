import html
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
import requests

REVIEWNOTE_API_URL = os.environ.get("REVIEWNOTE_API_URL", "").strip()
DEFAULT_APPLIED_API_URL = "https://www.reviewnote.co.kr/api/v2/applies/myCampaigns?tab=all&page=1"
REVIEWNOTE_APPLIED_API_URL = (
    os.environ.get("REVIEWNOTE_APPLIED_API_URL", "").strip() or DEFAULT_APPLIED_API_URL
)
REVIEWNOTE_AUTH = os.environ.get("REVIEWNOTE_AUTH", "").strip()
WEBHOOK_URL = os.environ["APPS_SCRIPT_WEBHOOK_URL"]

MY_CAMPAIGN_REFERER = "https://www.reviewnote.co.kr/users/my_campaign?menuLayout=true"
TARGET_COUNT = 50
MAX_PAGES = 6
EXCLUDED_APPLIED_STATUSES = {"등록완료", "취소", "미선정"}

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

GUIDE_FIELD_KEYS = [
    "scheduleInformation",
    "visitGuide",
    "reservationGuide",
    "businessHours",
    "openTime",
    "useTime",
    "timeGuide",
    "notice",
    "guide",
    "information",
    "mission",
    "description",
]

KEYWORD_FIELD_KEYS = [
    "keyword1",
    "keyword2",
    "keyword3",
    "keyword4",
    "keyword5",
    "keywords",
    "keyword",
    "searchKeywords",
    "searchKeyword",
    "hashTags",
    "hashtags",
    "tags",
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


def clean_text(raw):
    if isinstance(raw, list):
        raw = "\n".join(str(x).strip() for x in raw if str(x).strip())
    if not isinstance(raw, str):
        return ""
    text = re.sub(r"<br\s*/?>", "\n", raw, flags=re.I)
    text = re.sub(r"</p>|</div>|</li>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    lines = [line for line in lines if line]
    return "\n".join(lines).strip()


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
        for key in ("objects", "items", "campaigns", "list", "applies", "rows"):
            val = data.get(key)
            if isinstance(val, list):
                return val
        inner = data.get("data")
        if isinstance(inner, list):
            return inner
        if isinstance(inner, dict):
            return extract_campaigns(inner)
    return []


def normalize_campaign_record(raw):
    if not isinstance(raw, dict):
        return {}
    if isinstance(raw.get("campaign"), dict):
        merged = dict(raw["campaign"])
        if raw.get("status") and not merged.get("_applyStatus"):
            merged["_applyStatus"] = raw.get("status")
        if raw.get("createdAt") and not merged.get("_appliedAt"):
            merged["_appliedAt"] = raw.get("createdAt")
        return merged
    return raw


def fetch_json(url, headers):
    res = requests.get(url, headers=headers, timeout=15)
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

    def add_unique(raw_list):
        added = 0
        for raw in raw_list:
            c = normalize_campaign_record(raw)
            if not c:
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
    start_page = int(params[page_key]) if (page_key and params[page_key].isdigit()) else 1
    start_offset = int(params[offset_key]) if (offset_key and params[offset_key].isdigit()) else 0
