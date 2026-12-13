import os
from datetime import datetime, timedelta, timezone
import requests

REVIEWNOTE_API_URL = os.environ.get("REVIEWNOTE_API_URL", "").strip()
REVIEWNOTE_AUTH = os.environ.get("REVIEWNOTE_AUTH", "").strip()
WEBHOOK_URL = os.environ["APPS_SCRIPT_WEBHOOK_URL"]


def format_deadline(iso_str):
    if not iso_str:
        return ""
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        kst = dt.astimezone(timezone(timedelta(hours=9)))
        return f"{kst.month}/{kst.day}"
    except Exception:
        return str(iso_str)[:10]


def main():
    if not REVIEWNOTE_API_URL or not REVIEWNOTE_AUTH:
        print("REVIEWNOTE_API_URL 또는 REVIEWNOTE_AUTH가 설정되지 않아 건너뜁니다.")
        return

    auth_val = REVIEWNOTE_AUTH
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

    res = requests.get(REVIEWNOTE_API_URL, headers=headers, timeout=30)
    if res.status_code in (401, 403):
        raise RuntimeError(f"리뷰노트 인증 만료 또는 오류 (HTTP {res.status_code}): REVIEWNOTE_AUTH 값을 갱신해 주세요.")
    res.raise_for_status()

    try:
        data = res.json()
    except Exception:
        preview = res.text[:200].replace("\n", " ")
        raise RuntimeError(
            f"JSON 응답이 아닙니다 (HTTP {res.status_code}, Content-Type: {res.headers.get('Content-Type')}). "
            f"응답 미리보기: {preview!r}"
        )

    if isinstance(data, list):
        campaigns = data
    elif isinstance(data, dict):
        campaigns = (
            data.get("objects")
            or data.get("items")
            or data.get("data")
            or data.get("campaigns")
            or data.get("list")
            or []
        )
    else:
        campaigns = []

    items = []
    for c in campaigns:
        if not isinstance(c, dict):
            continue

        applies = c.get("applies")
        if isinstance(applies, list) and applies:
            if not any(isinstance(a, dict) and a.get("status") == "APPROVED" for a in applies):
                continue

        store_name = (c.get("title") or "").strip()
        if not store_name:
            continue

        city = (c.get("city") or "").strip()
        sido_obj = c.get("sido")
        sido_name = (sido_obj.get("name") or "").strip() if isinstance(sido_obj, dict) else ""
        region = f"{city} {sido_name}".strip()

        cid = c.get("id")
        link = f"https://www.reviewnote.co.kr/campaigns/{cid}" if cid else ""

        channel = (c.get("channel") or "").upper()
        target_sheet = "릴스 체험단" if channel in ("INSTAGRAM", "REELS", "CLIP", "SHORTS") else "블로그 체험단"

        items.append({
            "targetSheet": target_sheet,
            "platform": "리뷰노트",
            "region": region,
            "storeName": store_name,
            "deadline": format_deadline(c.get("reviewEndAt") or c.get("extendedReviewEndAt")),
            "availableTime": (c.get("scheduleInformation") or c.get("possibleTime") or "").strip(),
            "benefit": (c.get("offer") or "").strip(),
            "note": "체험중",
            "link": link,
        })

    if not items:
        print("리뷰노트 신규 선정 항목 없음")
        return

    print(f"리뷰노트 {len(items)}건 추출됨. 시트 웹훅 전송 중...")
    hook_res = requests.post(WEBHOOK_URL, json={"items": items}, timeout=30)
    hook_res.raise_for_status()
    print("시트 반영 결과:", hook_res.text)


if __name__ == "__main__":
    main()
