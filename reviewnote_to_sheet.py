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

# 429 방지: 하루 2번만 허용한다(2026-12-20 재설계).
# 평일 05:45/14:45, 주말 08:45/15:45 KST부터 45분 창 허용한다.
# 후보 수집(2026-12-20 추가): 공개 목록 API(/api/v2/campaigns) 최대
# 2페이지(page=0,1), 간격 10초, 상세 접속 없이 목록 카드 정보만으로
# 후보를 뽑는다. 체험시간은 확인 불가로 표시한다. 실패하면 그 회차
# 전부 중단·재시도 없음(fetch_json의 중단 규칙 그대로).
# 기준: 포함 지역(서울 강서·영등포, 부천, 김포·고양, 인천 제외구 제외)
# 경쟁률 5:1 이상 또는 신청 300명 이상. 지역 밖이어도 서울·경기·인천
# 안에서 경쟁률 20:1 이상이면 추천 후보로 포함해 표시한다.
# 제외 지역(종로·용산·연수 등)은 추천에도 넣지 않는다.
REVIEWNOTE_SCHEDULE_WEEKDAY_KST = ((5, 45), (14, 45))
REVIEWNOTE_SCHEDULE_WEEKEND_KST = ((8, 45), (15, 45))
REVIEWNOTE_SCHEDULE_WINDOW_MINUTES = 45
# 상세 조회는 최소한으로: 기본 5회, 환경변수로 올려도 5회를 넘지 않는다.
DEFAULT_MAX_DETAIL_CALLS = min(
    int(os.environ.get("REVIEWNOTE_DETAIL_LIMIT", "5").strip() or "5"), 5
)
DETAIL_REQUEST_DELAY = 10.0
# 실패하면 그 회차의 리뷰노트 요청을 전부 멈춘다. 실패한 요청을 반복하지 않는다.
STOP_REQUESTS = False

PLATFORM_NAME = "리뷰노트"
PARSE_STARTED_AT = ""
PROFILE_METRIC = {}
STOP_KIND = ""
STOP_REASON = ""


def mark_stop(kind, reason):
    """첫 중단 사유만 parseStatus용으로 남긴다(비밀값 금지)."""
    global STOP_REQUESTS, STOP_KIND, STOP_REASON
    STOP_REQUESTS = True
    if not STOP_KIND:
        STOP_KIND, STOP_REASON = kind, reason


def parse_status_payload(status=None, reason="", counts=None):
    # 캡차·타임아웃·인증 만료 중단은 not_found로 덮지 않는다.
    if STOP_KIND in ("restricted", "timeout", "auth_expired", "error") \
            and status in (None, "not_found"):
        status = STOP_KIND
        reason = STOP_REASON or reason
    if status is None:
        status = STOP_KIND or ("stopped" if STOP_REQUESTS else "ok")
    return {
        "platform": PLATFORM_NAME,
        "status": status,
        "reason": (reason or STOP_REASON)[:300],
        "startedAt": PARSE_STARTED_AT,
        "finishedAt": get_kst_now().strftime("%Y-%m-%dT%H:%M:%S+09:00"),
        "forced": os.environ.get("REVIEWNOTE_FORCE_RUN", "").strip() == "1",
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
        "timeConfirmed": bool(possible_time) and possible_time != "확인 불가",
        "appliedChecked": applied_checked,
        "source": "parser",
        "checkedAt": get_kst_now().strftime("%Y-%m-%dT%H:%M:%S+09:00"),
    }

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
    weekend = kst_now.weekday() >= 5
    times = (REVIEWNOTE_SCHEDULE_WEEKEND_KST if weekend
             else REVIEWNOTE_SCHEDULE_WEEKDAY_KST)
    label = "주말" if weekend else "평일"
    for hour, minute in times:
        start = hour * 60 + minute
        now_minutes = kst_now.hour * 60 + kst_now.minute
        if start <= now_minutes < start + REVIEWNOTE_SCHEDULE_WINDOW_MINUTES:
            return True, (
                f"KST {kst_now.strftime('%Y-%m-%d %H:%M')} 허용 "
                f"({label} {hour:02d}:{minute:02d} 실행)"
            )
    allowed = ", ".join(f"{h:02d}:{m:02d}" for h, m in times)
    return False, (
        f"KST {kst_now.strftime('%H:%M')}"
        f"({label} 허용: {allowed} 창)"
    )


def format_date(iso_str):
    if not iso_str:
        return ""
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        kst = dt.astimezone(timezone(timedelta(hours=9)))
        return f"{kst.year:04d}-{kst.month:02d}-{kst.day:02d}"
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
    if STOP_REQUESTS:
        print("이전 요청 실패로 이번 회차 리뷰노트 요청을 중단합니다.", flush=True)
        return {}
    res = None
    for attempt in (1, 2):
        try:
            res = session.get(url, timeout=(15, 90))
            break
        except requests.Timeout as exc:
            if attempt == 1:
                print(f"목록 API 요청 타임아웃({type(exc).__name__}) -> "
                      "30초 기다린 뒤 1회만 재시도", flush=True)
                time.sleep(30)
                continue
            mark_stop("timeout", f"목록 API 요청 타임아웃({type(exc).__name__}) 재시도 후에도 실패")
            print("목록 API 요청 타임아웃 재시도 후에도 실패 -> 이번 회차 중단", flush=True)
            return {}
        except Exception as exc:
            mark_stop("error", f"목록 API 요청 실패({type(exc).__name__})")
            print(f"목록 API 요청 실패({type(exc).__name__}) -> 이번 회차 추가 요청 중단", flush=True)
            return {}
    if res.status_code in (401, 403):
        mark_stop("auth_expired",
                  f"리뷰노트 인증 만료 또는 오류 (HTTP {res.status_code})")
        print(f"목록 API 인증 오류 HTTP {res.status_code} -> 이번 회차 중단. "
              "REVIEWNOTE_AUTH 값을 갱신해 주세요.", flush=True)
        return {}
    if res.status_code == 429:
        mark_stop("restricted", "목록 API 429 제한 감지")
        print("목록 API 429 제한 감지 -> 이번 회차 추가 요청 중단", flush=True)
        return {}
    if res.status_code != 200:
        mark_stop("error", f"목록 API HTTP {res.status_code}")
        print(f"목록 API HTTP {res.status_code} -> 이번 회차 추가 요청 중단", flush=True)
        return {}
    try:
        return res.json()
    except Exception:
        mark_stop("error", f"JSON 응답이 아닙니다 (HTTP {res.status_code})")
        print(f"JSON 응답이 아닙니다 (HTTP {res.status_code}, "
              f"Content-Type: {res.headers.get('Content-Type')}) -> 중단",
              flush=True)
        return {}

def extract_profile_metric(raw):
    """프로필 응답(HTML/JSON)에서 노출점수·등급·방문자 추출. 추가 요청 없음."""
    text = clean_text(raw or "")
    metric = {}
    score_m = re.search(r"노출점수\s*([\d.]+)\s*점", text) or \
        re.search(r'"(?:exposureScore|exposure_score|score)"\s*:\s*([\d.]+)', raw or "")
    if score_m:
        metric["exposureScore"] = float(score_m.group(1))
    grade_m = re.search(r"(프리미어|인플루언서|고급|중급|초급|일반)\s*(?:등급)?", text)
    if grade_m:
        metric["grade"] = grade_m.group(1)
    vis_m = re.search(r"방문자\s*([\d,]+)\s*명", text) or \
        re.search(r'"(?:visitorCount|visitors|dailyVisitors)"\s*:\s*([\d,]+)', raw or "")
    if vis_m:
        metric["visitors"] = int(vis_m.group(1).replace(",", ""))
    return metric


def metric_due(now):
    """노출점수는 주 1회(목요일) 갱신. 목요일 아침 회차와 강제 실행에서만 전송."""
    if os.environ.get("REVIEWNOTE_FORCE_RUN", "").strip() == "1":
        return True
    return now.weekday() == 3 and now.hour < 12


def fetch_profile_active_ids(session, profile_url):
    if not profile_url or STOP_REQUESTS:
        return set()
    time.sleep(0.8)
    res = None
    for attempt in (1, 2):
        try:
            res = session.get(profile_url, timeout=(15, 90))
            break
        except requests.Timeout as exc:
            if attempt == 1:
                print(f"프로필 조회 타임아웃({type(exc).__name__}) -> "
                      "30초 기다린 뒤 1회만 재시도", flush=True)
                time.sleep(30)
                continue
            mark_stop("timeout", f"프로필 조회 타임아웃({type(exc).__name__}) 재시도 후에도 실패")
            print("프로필 조회 타임아웃 재시도 후에도 실패 -> 중단", flush=True)
            return set()
        except Exception as exc:
            mark_stop("error", f"프로필 조회 실패({type(exc).__name__})")
            print(f"프로필 조회 실패({type(exc).__name__}) -> 이번 회차 추가 요청 중단", flush=True)
            return set()
    if res.status_code != 200:
        mark_stop("restricted" if res.status_code in (403, 429) else "error",
                  f"프로필 조회 HTTP {res.status_code}")
        print(f"프로필 조회 HTTP {res.status_code} -> 이번 회차 추가 요청 중단", flush=True)
        return set()
    global PROFILE_METRIC
    PROFILE_METRIC = extract_profile_metric(res.text)
    if PROFILE_METRIC:
        print(f"프로필 지표 추출: {PROFILE_METRIC}", flush=True)
    else:
        print("프로필 지표 문구 미발견(노출점수·등급·방문자 확인 불가)", flush=True)
    ids = set(re.findall(r"/campaigns/(\d+)", res.text))
    if ids:
        print(f"프로필 진행중 캠페인 ID {len(ids)}건 확인", flush=True)
    return ids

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
    for attempt in (1, 2):
        try:
            res = session.get(url, timeout=(15, 90))
            break
        except requests.Timeout as exc:
            if attempt == 1:
                print(f"상세 API 타임아웃(id={cid}, {type(exc).__name__}) -> "
                      "30초 기다린 뒤 1회만 재시도", flush=True)
                time.sleep(30)
                continue
            return {}, f"TIMEOUT({type(exc).__name__})"
        except Exception as exc:
            return {}, f"ERR({type(exc).__name__})"
    if res.status_code == 200:
        try:
            data = res.json()
        except Exception:
            return {}, "BADJSON"
        if isinstance(data, dict):
            inner = data.get("data") if isinstance(data.get("data"), dict) else data
            if isinstance(inner, dict) and inner:
                return inner, "200"
    return {}, str(res.status_code)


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


CANDIDATE_LIST_API = "https://www.reviewnote.co.kr/api/v2/campaigns"
CANDIDATE_MAX_PAGES = 2
CANDIDATE_PAGE_DELAY = 10.0
EXCLUDED_REGION_TOKENS = [
    "종로", "용산", "천호", "광진", "성북", "동작", "서초", "강남구",
    "은평", "연수", "송도", "강화", "미추홀", "남동", "영종", "검단",
    "원미",
]


def candidate_region_kind(c):
    """(종류, 지역표기) 반환. 종류: 포함/추천/제외/지역밖.

    목록 카드의 city(서울/경기/인천)와 sido.name(강서구/부천시/계양구)
    만으로 판정한다. 상세 접속은 하지 않는다.
    """
    city = (c.get("city") or "").strip()
    sido_obj = c.get("sido")
    sido = (sido_obj.get("name") or "").strip() if isinstance(sido_obj, dict) else ""
    region = f"{city} {sido}".strip()
    if any(tok in sido for tok in EXCLUDED_REGION_TOKENS):
        return "제외", region
    if city == "서울" and any(tok in sido for tok in ("강서", "영등포")):
        return "포함", region
    if city == "경기" and any(tok in sido for tok in ("부천", "김포", "고양")):
        return "포함", region
    if city == "인천":
        return "포함", region
    if city in ("서울", "경기", "인천"):
        return "추천", region
    return "지역밖", region


def fetch_candidates(session, applied_ids):
    """목록 API 최대 2페이지에서 후보를 뽑는다. 상세 접속 없음.

    이미 신청·선정한 캠페인(applied_ids)은 제외한다. 실패하면
    fetch_json이 중단 표시를 세우고 빈 목록을 돌려준다(재시도 없음).
    """
    candidates = []
    seen = set()
    scanned = 0
    for page in range(CANDIDATE_MAX_PAGES):
        if STOP_REQUESTS:
            break
        if page:
            time.sleep(CANDIDATE_PAGE_DELAY)
        data = fetch_json(session, f"{CANDIDATE_LIST_API}?page={page}")
        batch = extract_campaigns(data)
        if not batch:
            break
        scanned += len(batch)
        for raw in batch:
            c = normalize_campaign_record(raw)
            cid = c.get("id")
            if not cid or str(cid) in seen or str(cid) in applied_ids:
                continue
            seen.add(str(cid))
            # 블로그 방문형만. 배송형·기자단·클립/릴스/인스타 제외.
            if (c.get("channel") or "").upper() != "BLOG":
                continue
            if (c.get("sort") or "").upper() != "VISIT":
                continue
            applicants = c.get("applicantCount")
            recruit = c.get("infNum")
            if not isinstance(applicants, (int, float)) or not recruit:
                continue
            ratio = applicants / recruit
            kind, region = candidate_region_kind(c)
            if kind == "포함":
                if ratio < 5 and applicants < 300:
                    continue
                status = "후보"
            elif kind == "추천":
                if ratio < 20:
                    continue
                status = "추천(지역 밖 고경쟁률)"
            else:
                continue
            # 목록 응답에 이미 있는 리뷰 마감·시간·가이드·키워드·연락처를
            # 버리지 않는다(추가 요청 없음). 없으면 확인 불가로 둔다.
            guide_text = extract_business_guide(c)
            candidates.append(candidate_item(
                {
                    "campaignId": cid,
                    "link": f"https://www.reviewnote.co.kr/campaigns/{cid}",
                    "region": region,
                    "name": (c.get("title") or "").strip(),
                    "offer": (c.get("offer") or c.get("benefit")
                              or c.get("provide") or "").strip(),
                    "applicants": int(applicants),
                    "recruit": int(recruit),
                    "contact": extract_contact(c),
                    "businessGuide": guide_text,
                    "keywords": extract_keywords(c, guide_text=guide_text),
                    "possibleDays": str(c.get("possibleDays") or "").strip(),
                },
                status=status,
                possible_time=extract_available_time(c) or "확인 불가",
                apply_end=format_date(
                    c.get("applyEndAt") or c.get("applyEndDate")
                    or c.get("applicationEndAt")),
                review_end=format_date(
                    c.get("reviewEndAt") or c.get("extendedReviewEndAt")
                    or c.get("reviewEndDate")),
                impossible_days=str(c.get("impossibleDays") or "").strip(),
                applied_checked=True,
            ))
    candidates.sort(
        key=lambda it: (it["status"] != "후보",
                        -(it["competitionRatio"] or 0)))
    print(f"후보 수집: 목록 {scanned}건 스캔, 후보 {len(candidates)}건 "
          f"(추천 포함, 체험시간 확인 불가)", flush=True)
    return candidates


def main():
    if REVIEWNOTE_PAUSED:
        print("리뷰노트 동기화 일시중지 상태(REVIEWNOTE_PAUSED=True) -> 접속하지 않고 건너뜁니다.", flush=True)
        return

    global PARSE_STARTED_AT
    kst_now = get_kst_now()
    PARSE_STARTED_AT = kst_now.strftime("%Y-%m-%dT%H:%M:%S+09:00")
    allowed, reason = is_reviewnote_schedule_allowed(kst_now)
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
    if not REVIEWNOTE_API_URL or not REVIEWNOTE_AUTH:
        print("REVIEWNOTE_API_URL 또는 REVIEWNOTE_AUTH가 설정되지 않아 건너뜁니다.", flush=True)
        send_webhook(requests.Session(), [], [], status="config_missing",
                     reason="REVIEWNOTE_API_URL/REVIEWNOTE_AUTH 미설정")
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
            kind = ("restricted" if st in ("403", "429")
                    else "timeout" if st.startswith("TIMEOUT")
                    else "auth_expired" if st == "401" else "error")
            mark_stop(kind, f"상세 API 실패(id={cid}, 상태={st})")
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
    # 신청 목록 API가 중단 없이 끝났을 때만 대조완료로 보고
    # removedAppliedIds를 보낸다(실패 회차 오삭제 방지).
    applied_checked = not STOP_REQUESTS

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

    # 후보 수집: 신청·선정 동기화가 끝난 뒤 목록 API 최대 2페이지.
    # 이미 신청한 캠페인은 제외한다. 중단 신호가 있으면 접속하지 않는다.
    candidate_items = []
    if not STOP_REQUESTS and not rate_limited:
        time.sleep(CANDIDATE_PAGE_DELAY)
        applied_id_set = {str(c.get("id")) for c in merged_campaigns if c.get("id")}
        candidate_items = fetch_candidates(session, applied_id_set)

    metric_items = []
    if PROFILE_METRIC and metric_due(kst_now):
        metric_items = [{
            "platform": PLATFORM_NAME,
            "date": kst_now.strftime("%Y-%m-%d"),
            "grade": PROFILE_METRIC.get("grade", ""),
            "exposureScore": PROFILE_METRIC.get("exposureScore", ""),
            "visitors": PROFILE_METRIC.get("visitors", ""),
            "note": "노출점수 주 1회(목요일) 갱신",
            "checkedAt": kst_now.strftime("%Y-%m-%dT%H:%M:%S+09:00"),
            "sourceUrl": "https://www.reviewnote.co.kr/users/my_campaign",
        }]
    elif not REVIEWNOTE_PROFILE_URL:
        print("REVIEWNOTE_PROFILE_URL 미설정 -> 지표 확인 불가", flush=True)

    print(
        f"리뷰노트 선정 {len(items)}건 / 신청내역 {len(applied_items)}건 / 후보 {len(candidate_items)}건 / 제외대상 {len(removed_applied_ids)}건 (상세조회 {detail_calls}회). 시트 웹훅 전송 중...",
        flush=True,
    )
    # 추출 0건·중단 회차도 parseStatus를 보내 조회 기록에 남긴다.
    send_webhook(session, applied_items, candidate_items, items=items,
                 metric_items=metric_items,
                 removed_applied_ids=removed_applied_ids,
                 applied_checked=applied_checked,
                 counts={"detailCalls": detail_calls,
                         "selected": len(items),
                         "removed": len(removed_applied_ids),
                         "appliedChecked": 1 if applied_checked else 0})


if __name__ == "__main__":
    main()
