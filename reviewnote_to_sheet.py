import html
import os
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
import requests

# 리뷰노트 서버 접속 완전 차단 스위치 (제한 해제 후 False로 변경하면 재개)
REVIEWNOTE_PAUSED = False

REVIEWNOTE_API_URL = os.environ.get("REVIEWNOTE_API_URL", "").strip()
DEFAULT_APPLIED_API_URL = "https://www.reviewnote.co.kr/api/v2/applies/myCampaigns?tab=all&page=1"
REVIEWNOTE_APPLIED_API_URL = (
    os.environ.get("REVIEWNOTE_APPLIED_API_URL", "").strip() or DEFAULT_APPLIED_API_URL
)
REVIEWNOTE_PROFILE_URL = os.environ.get("REVIEWNOTE_PROFILE_URL", "").strip()
REVIEWNOTE_AUTH = os.environ.get("REVIEWNOTE_AUTH", "").strip()
WEBHOOK_URL = os.environ.get("APPS_SCRIPT_WEBHOOK_URL", "").strip()

MY_CAMPAIGN_REFERER = "https://www.reviewnote.co.kr/users/my_campaign?menuLayout=true"
TARGET_COUNT = 50
MAX_PAGES = 2  # 목록은 선정/신청내역 각각 최대 2페이지까지만 (429 방지)
EXCLUDED_APPLIED_STATUSES = {"등록완료", "취소", "미선정"}

# 429 방지: 하루 2번, 10:00과 19:00 정각 실행만 허용한다.
# GitHub Actions 시작 지연을 감안해 정각부터 10분 이내 시작분만 허용하고,
# 10:30/19:30 실행은 차단한다.
REVIEWNOTE_SCHEDULE_TIMES_KST = {(10, 0), (19, 0)}
REVIEWNOTE_SCHEDULE_WINDOW_MINUTES = 10
# 상세 조회는 최소한으로: 기본 5회, 환경변수로 올려도 5회를 넘지 않는다.
DEFAULT_MAX_DETAIL_CALLS = min(
    int(os.environ.get("REVIEWNOTE_DETAIL_LIMIT", "5").strip() or "5"), 5
)
DETAIL_REQUEST_DELAY = 10.0
# 실패하면 그 회차의 리뷰노트 요청을 전부 멈춘다. 실패한 요청을 반복하지 않는다.
STOP_REQUESTS = False
LIST_PAGE_DELAY = 2.0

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


def get_kst_now():
    return datetime.now(timezone(timedelta(hours=9)))


def is_reviewnote_schedule_allowed(kst_now):
    # 사용자가 명시적으로 강제 실행을 선택한 경우에만 시간 검사를 건너뛴다.
    if os.environ.get("REVIEWNOTE_FORCE_RUN", "").strip() == "1":
        return True, f"KST {kst_now.strftime('%Y-%m-%d %H:%M')} 사용자 강제 실행"
    # 그 외 수동 실행(workflow_dispatch) 포함 모든 실행에 시간 검사를 적용한다.
    for hour, minute in REVIEWNOTE_SCHEDULE_TIMES_KST:
        start = hour * 60 + minute
        now_minutes = kst_now.hour * 60 + kst_now.minute
        if start <= now_minutes < start + REVIEWNOTE_SCHEDULE_WINDOW_MINUTES:
            return True, (
                f"KST {kst_now.strftime('%Y-%m-%d %H:%M')} 허용 "
                f"({hour:02d}:{minute:02d} 실행)"
            )
    return False, (
        f"KST {kst_now.strftime('%H:%M')}"
        "(허용 시각: 10:00, 19:00 정각 실행만)"
    )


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


def fetch_json(session, url):
    global STOP_REQUESTS
    if STOP_REQUESTS:
        print("이전 요청 실패로 이번 회차 리뷰노트 요청을 중단합니다.", flush=True)
        return {}
    try:
        res = session.get(url, timeout=15)
    except Exception as exc:
        STOP_REQUESTS = True
        print(f"목록 API 요청 실패({type(exc).__name__}) -> 이번 회차 추가 요청 중단", flush=True)
        return {}
    if res.status_code in (401, 403):
        raise RuntimeError(
            f"리뷰노트 인증 만료 또는 오류 (HTTP {res.status_code}): REVIEWNOTE_AUTH 값을 갱신해 주세요."
        )
    if res.status_code == 429:
        STOP_REQUESTS = True
        print(f"목록 API 429 제한 감지({url}) -> 이번 회차 추가 요청 중단", flush=True)
        return {}
    if res.status_code != 200:
        STOP_REQUESTS = True
        print(f"목록 API HTTP {res.status_code} -> 이번 회차 추가 요청 중단", flush=True)
        return {}
    res.raise_for_status()
    try:
        return res.json()
    except Exception:
        preview = res.text[:200].replace("\n", " ")
        raise RuntimeError(
            f"JSON 응답이 아닙니다 (HTTP {res.status_code}, Content-Type: {res.headers.get('Content-Type')}). "
            f"응답 미리보기: {preview!r}"
        )


def fetch_profile_active_ids(session, profile_url):
    global STOP_REQUESTS
    if not profile_url or STOP_REQUESTS:
        return set()
    time.sleep(0.8)
    try:
        res = session.get(profile_url, timeout=15)
        if res.status_code != 200:
            STOP_REQUESTS = True
            print(f"프로필 조회 HTTP {res.status_code} -> 이번 회차 추가 요청 중단", flush=True)
            return set()
        ids = set(re.findall(r"/campaigns/(\d+)", res.text))
        if ids:
            print(f"프로필 진행중 캠페인 ID {len(ids)}건 확인", flush=True)
        return ids
    except Exception as exc:
        STOP_REQUESTS = True
        print(f"프로필 조회 실패({type(exc).__name__}) -> 이번 회차 추가 요청 중단", flush=True)
        return set()


def update_query_params(url, updates):
    parts = urlsplit(url)
    params = dict(parse_qsl(parts.query, keep_blank_values=True))
    for k, v in updates.items():
        params[k] = str(v)
    new_query = urlencode(params, doseq=True)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, new_query, parts.fragment))


def fetch_campaigns_paginated(session, base_url, target_count=TARGET_COUNT):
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

    first_data = fetch_json(session, first_url)
    first_batch = extract_campaigns(first_data)
    add_unique(first_batch)

    if len(collected) >= target_count or not first_batch:
        return collected[:target_count]

    page_key = next((k for k in ("page", "pageNum", "pageNumber") if k in params), None)
    offset_key = next((k for k in ("offset", "skip") if k in params), None)

    batch_size = len(first_batch)
    start_page = int(params[page_key]) if (page_key and params[page_key].isdigit()) else 1
    start_offset = int(params[offset_key]) if (offset_key and params[offset_key].isdigit()) else 0

    for step in range(1, MAX_PAGES):
        if len(collected) >= target_count:
            break

        if page_key:
            next_url = update_query_params(first_url, {page_key: start_page + step})
        elif offset_key:
            next_url = update_query_params(first_url, {offset_key: start_offset + step * batch_size})
        else:
            next_url = update_query_params(first_url, {"page": start_page + step})

        try:
            time.sleep(LIST_PAGE_DELAY)
            data = fetch_json(session, next_url)
            batch = extract_campaigns(data)
        except Exception:
            break

        if not batch:
            break

        if add_unique(batch) == 0:
            break

    return collected[:target_count]


def fetch_campaign_detail_once(session, cid):
    if not cid:
        return {}, "no-id"

    url = f"https://www.reviewnote.co.kr/api/campaign?id={cid}"
    time.sleep(DETAIL_REQUEST_DELAY)
    try:
        res = session.get(url, timeout=12)
        if res.status_code == 200:
            data = res.json()
            if isinstance(data, dict):
                inner = data.get("data") if isinstance(data.get("data"), dict) else data
                if isinstance(inner, dict) and inner:
                    return inner, "200"
        return {}, str(res.status_code)
    except Exception as exc:
        return {}, f"ERR({type(exc).__name__})"


def extract_contact(obj):
    if not isinstance(obj, dict):
        return ""
    for key in CONTACT_FIELD_KEYS:
        val = str(obj.get(key) or "").strip()
        if val:
            return val
    for key in ("reservationGuide", "visitGuide", "guide", "notice", "description", "mission"):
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


def extract_business_guide(obj, detail=None):
    parts = []
    seen = set()

    for source in (obj, detail or {}):
        if not isinstance(source, dict):
            continue
        for key in GUIDE_FIELD_KEYS:
            cleaned = clean_text(source.get(key))
            if not cleaned:
                continue
            norm = re.sub(r"\s+", "", cleaned)
            if norm in seen:
                continue
            seen.add(norm)
            parts.append(cleaned)

    if not parts:
        return ""
    return "\n\n".join(parts)[:1000]


def extract_keywords(obj, detail=None, guide_text=""):
    tokens = []
    seen = set()

    def add_token(val):
        text = clean_text(val)
        if not text:
            return
        for part in re.split(r"[,/\n]+", text):
            item = part.strip().lstrip("#").strip()
            if item and len(item) <= 40 and item not in seen:
                seen.add(item)
                tokens.append(item)

    for source in (obj, detail or {}):
        if not isinstance(source, dict):
            continue
        for key in KEYWORD_FIELD_KEYS:
            val = source.get(key)
            if not val:
                continue
            if isinstance(val, list):
                for entry in val:
                    if isinstance(entry, dict):
                        add_token(entry.get("name") or entry.get("keyword") or entry.get("text") or "")
                    else:
                        add_token(str(entry))
            elif isinstance(val, dict):
                for v in val.values():
                    add_token(str(v))
            else:
                add_token(str(val))

    if not tokens and guide_text:
        hashtags = re.findall(r"#([가-힣a-zA-Z0-9_]+)", guide_text)
        for tag in hashtags:
            add_token(tag)

        for m in re.finditer(
            r"(?:필수\s*키워드|메인\s*키워드|제목\s*키워드|주\s*키워드|사용\s*키워드|키워드\s*정보)[^\n:：]*[:：]?\s*([^\n]+)",
            guide_text,
        ):
            cand = m.group(1).strip()
            if cand and not cand.startswith("("):
                add_token(cand)

        bracket_m = re.search(r"\[([가-힣a-zA-Z0-9\s,/]+맛집[^\]]*)\]", guide_text)
        if bracket_m:
            add_token(bracket_m.group(1))

    return ", ".join(tokens)[:300]


def map_status_label(campaign, profile_active_ids=None):
    cid_str = str(campaign.get("id") or "").strip()
    raw_status = str(campaign.get("_applyStatus") or "").upper()
    applies = campaign.get("applies")
    if not raw_status and isinstance(applies, list) and applies and isinstance(applies[0], dict):
        raw_status = str(applies[0].get("status") or "").upper()
    if not raw_status:
        raw_status = str(campaign.get("status") or "").upper()

    mapping = {
        "APPROVED": "선정(체험중)",
        "SELECTED": "선정(체험중)",
        "SELECT": "선정(체험중)",
        "REVIEW": "선정(리뷰등록)",
        "COMPLETE": "등록완료",
        "COMPLETED": "등록완료",
        "APPLY": "신청중",
        "APPLIED": "신청중",
        "WAIT": "신청중",
        "PENDING": "신청중",
        "READY": "신청중",
        "REJECTED": "미선정",
        "FAIL": "미선정",
        "CANCELED": "취소",
        "CANCEL": "취소",
        "PROGRESS": "",
    }
    mapped = mapping.get(raw_status, "")
    if not mapped and cid_str and profile_active_ids and cid_str in profile_active_ids:
        return "선정(체험중)"
    return mapped


def parse_region(c):
    city = (c.get("city") or "").strip()
    sido_obj = c.get("sido")
    sido_name = (sido_obj.get("name") or "").strip() if isinstance(sido_obj, dict) else ""
    return f"{city} {sido_name}".strip()


def main():
    if REVIEWNOTE_PAUSED:
        print("리뷰노트 동기화 일시중지 상태(REVIEWNOTE_PAUSED=True) -> 접속하지 않고 건너뜁니다.", flush=True)
        return

    kst_now = get_kst_now()
    allowed, reason = is_reviewnote_schedule_allowed(kst_now)
    if not allowed:
        print(f"리뷰노트 스케줄 실행 건너뜀 ({reason})", flush=True)
        return

    if not REVIEWNOTE_API_URL or not REVIEWNOTE_AUTH or not WEBHOOK_URL:
        print("REVIEWNOTE_API_URL, REVIEWNOTE_AUTH 또는 APPS_SCRIPT_WEBHOOK_URL이 설정되지 않아 건너뜁니다.", flush=True)
        return

    session = requests.Session()
    session.headers.update(build_headers(REVIEWNOTE_AUTH))

    print("1. 선정 캠페인 목록 조회 중...", flush=True)
    selected_campaigns = fetch_campaigns_paginated(session, REVIEWNOTE_API_URL, TARGET_COUNT)
    profile_active_ids = fetch_profile_active_ids(session, REVIEWNOTE_PROFILE_URL)

    items = []
    detail_cache = {}
    detail_calls = 0
    rate_limited = False

    def get_detail(cid):
        nonlocal detail_calls, rate_limited
        if not cid or DEFAULT_MAX_DETAIL_CALLS <= 0:
            return {}
        if cid in detail_cache:
            return detail_cache[cid]
        if rate_limited or detail_calls >= DEFAULT_MAX_DETAIL_CALLS:
            return {}

        detail_calls += 1
        detail_obj, st = fetch_campaign_detail_once(session, cid)
        if st != "200":
            rate_limited = True
            globals()["STOP_REQUESTS"] = True
            print(f"상세 API 실패(id={cid}, 상태={st}) -> 이번 회차 추가 요청 중단", flush=True)
            return {}
        detail_cache[cid] = detail_obj
        return detail_obj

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
        if cid and not rate_limited and (not avail_time or not contact):
            detail = get_detail(cid)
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

    print("2. 신청내역 목록 조회 중...", flush=True)
    applied_raw = fetch_campaigns_paginated(session, REVIEWNOTE_APPLIED_API_URL, TARGET_COUNT)

    merged_campaigns = []
    seen_cids = set()

    for c in list(applied_raw) + list(selected_campaigns):
        if not isinstance(c, dict):
            continue
        cid = c.get("id") or c.get("title")
        if not cid or cid in seen_cids:
            continue
        seen_cids.add(cid)
        merged_campaigns.append(c)

    applied_items = []
    removed_applied_ids = []

    for c in merged_campaigns:
        store_name = (c.get("title") or "").strip()
        if not store_name:
            continue

        cid = c.get("id")
        status_label = map_status_label(c, profile_active_ids)
        if status_label in EXCLUDED_APPLIED_STATUSES:
            if cid:
                removed_applied_ids.append(str(cid))
            continue

        possible_days = (c.get("possibleDays") or "").strip()
        possible_time = extract_available_time(c)
        impossible_days = (c.get("impossibleDays") or "").strip()
        contact = extract_contact(c)
        offer = (c.get("offer") or "").strip()
        apply_end = c.get("applyEndAt")
        review_end = c.get("reviewEndAt") or c.get("extendedReviewEndAt")
        business_guide = extract_business_guide(c)
        keywords = extract_keywords(c, None, business_guide)

        detail = {}
        if cid and not rate_limited and (not possible_time or not contact or not business_guide):
            detail = get_detail(cid)
            possible_days = possible_days or (detail.get("possibleDays") or "").strip()
            possible_time = possible_time or extract_available_time(detail)
            impossible_days = impossible_days or (detail.get("impossibleDays") or "").strip()
            contact = contact or extract_contact(detail)
            offer = offer or (detail.get("offer") or "").strip()
            apply_end = apply_end or detail.get("applyEndAt")
            review_end = review_end or detail.get("reviewEndAt") or detail.get("extendedReviewEndAt")
            business_guide = extract_business_guide(c, detail)
            if not keywords:
                keywords = extract_keywords(c, detail, business_guide)

        applied_items.append({
            "platform": "리뷰노트",
            "status": status_label,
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
            "businessGuide": business_guide,
            "keywords": keywords,
        })

    if not items and not applied_items and not removed_applied_ids:
        print("리뷰노트 추출 항목 없음", flush=True)
        return

    print(
        f"리뷰노트 선정 {len(items)}건 / 신청내역 {len(applied_items)}건 / 제외대상 {len(removed_applied_ids)}건 (상세조회 {detail_calls}회). 시트 웹훅 전송 중...",
        flush=True,
    )
    hook_res = session.post(
        WEBHOOK_URL,
        json={
            "items": items,
            "appliedItems": applied_items,
            "removedAppliedIds": removed_applied_ids,
        },
        timeout=30,
    )
    hook_res.raise_for_status()
    print("시트 반영 결과:", hook_res.text, flush=True)


if __name__ == "__main__":
    main()
