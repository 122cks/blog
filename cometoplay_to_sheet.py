#!/usr/bin/env python3
"""놀러와(cometoplay.kr) 인증 파싱 -> 체험단 시트 웹훅 전송.

사용자가 로그인 후 복사한 Cookie 값을 저장소 비밀값 COMETOPLAY_AUTH로
받아 Cookie 헤더로만 사용한다. 값은 코드·로그에 남기지 않는다.

동작:
- 내 신청 목록(/review_wait_list.php)을 가져와 신청내역 시트에 반영한다
  (payload appliedItems, 기존 파서들과 동일). 이미 신청한 캠페인은
  후보에서 제외한다.
- 지역 검색 최대 4회(인천·부천·김포·고양). 검색 폼 주소는 메인 페이지
  HTML에서 발견해 쓰고(추측 주소 반복 접속 방지), 못 찾으면
  /search.php?stx= 폴백 1종만 쓴다.
- 상세는 신규 후보만 최대 8건, 요청 간격 최소 10초.
- 후보 기준: 서울 강서·영등포, 부천(원미구 제외), 인천(연수·송도·
  강화·미추홀·남동·영종·검단 제외), 김포, 고양. 경쟁률 5:1 이상
  또는 신청 300명 이상, 방문형만(배송형·재택·기자단 제외).
- 실행 창: 11:15·20:15 KST부터 10분. 수동 검증은 COMETOPLAY_FORCE_RUN=1.
- 인증 실패·요청 실패·제한 문구 시 그 회차 중단, 재시도 없음.
  실패 원인은 HTTP 상태/타임아웃/로그인 이동/로그인 폼/제한 문구로
  구분해 로그에 남긴다(비밀값은 남기지 않음).
"""
import html
import os
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urljoin, urlparse

import requests

BASE_URL = "https://cometoplay.kr"
APPLIED_URL = BASE_URL + "/review_wait_list.php"
WEBHOOK_URL = os.environ.get("APPS_SCRIPT_WEBHOOK_URL", "").strip()
AUTH_RAW = os.environ.get("COMETOPLAY_AUTH", "").strip()

SCHEDULE_TIMES_KST = {(11, 15), (20, 15)}
SCHEDULE_WINDOW_MINUTES = 10
SEARCH_KEYWORDS = ["인천", "부천", "김포", "고양"]  # 최대 4회
MAX_DETAIL_CALLS = 8
REQUEST_DELAY = 10.0  # 서버 지연 배려: 요청 간격 여유 있게

INCLUDE_TOKENS = ["인천", "부천", "김포", "고양", "일산", "강서", "마곡",
                  "화곡", "발산", "영등포", "여의도", "문래"]
EXCLUDE_TOKENS = ["연수", "송도", "강화", "미추홀", "남동", "영종", "검단",
                  "원미", "종로", "용산", "천호", "광진", "성북", "동작",
                  "서초", "강남구", "은평"]
EXCLUDE_TYPES = ["배송", "재택", "기자단", "쇼핑몰", "제품"]
RESTRICTION_PHRASES = ["비정상적인 접근", "자동입력 방지", "보안문자",
                       "captcha", "Too Many Requests"]
# 로그인 상태로 볼 수 있는 긍정 신호(하나라도 있으면 인증 통과로 본다)
AUTH_OK_MARKERS = ["로그아웃", "logout", "마이페이지", "신청한 캠페인",
                   "선정된 캠페인", "리뷰 대기", "신청 목록"]
# 로그인 폼/벽 신호
LOGIN_MARKERS = ['type="password"', "type='password'", "로그인 해주세요",
                 "로그인이 필요", "회원 로그인"]

STOP = False
STOP_REASON = ""
LAST_REQUEST_AT = 0.0


def kst_now():
    return datetime.now(timezone(timedelta(hours=9)))


def schedule_allowed(now):
    if os.environ.get("COMETOPLAY_FORCE_RUN", "").strip() == "1":
        return True, f"KST {now:%Y-%m-%d %H:%M} 강제 실행(수동 검증)"
    mins = now.hour * 60 + now.minute
    for h, m in SCHEDULE_TIMES_KST:
        if h * 60 + m <= mins < h * 60 + m + SCHEDULE_WINDOW_MINUTES:
            return True, f"KST {now:%Y-%m-%d %H:%M} 허용 ({h:02d}:{m:02d} 실행)"
    return False, f"KST {now:%H:%M} (허용: 11:15, 20:15 창)"


def clean(raw):
    txt = re.sub(r"<br\s*/?>", "\n", raw or "", flags=re.I)
    txt = re.sub(r"</p>|</div>|</li>|</tr>|</td>", "\n", txt, flags=re.I)
    txt = re.sub(r"<script.*?</script>|<style.*?</style>", " ", txt,
                 flags=re.S | re.I)
    txt = re.sub(r"<[^>]+>", " ", txt)
    lines = [re.sub(r"[ \t]+", " ", l).strip()
             for l in html.unescape(txt).splitlines()]
    return "\n".join(l for l in lines if l).strip()


def stop(reason):
    global STOP, STOP_REASON
    STOP, STOP_REASON = True, reason
    print(reason + " -> 이번 회차 중단, 재시도 없음", flush=True)


def stop_timeout(label, exc):
    stop(f"{label} 요청 타임아웃({type(exc).__name__}) 재시도 후에도 실패 "
         "-> 서버 지연으로 구분")


def stop_fail(label, exc):
    stop(f"{label} 요청 실패({type(exc).__name__})")


def fetch(session, url, label, auth_required=False):
    """실패 시 STOP을 세우고 빈 문자열 반환. 타임아웃만 30초 쉰 뒤 1회 재시도."""
    global LAST_REQUEST_AT
    if STOP:
        print("이전 실패로 이번 회차 놀러와 요청을 중단합니다.", flush=True)
        return ""
    wait = REQUEST_DELAY - (time.time() - LAST_REQUEST_AT)
    if LAST_REQUEST_AT and wait > 0:
        time.sleep(wait)
    started = time.time()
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
    final_path = urlparse(res.url or "").path.lower()
    if res.status_code != 200:
        stop(f"{label} HTTP {res.status_code}")
        return ""
    res.encoding = res.apparent_encoding or "utf-8"
    page = res.text
    for phrase in RESTRICTION_PHRASES:
        if phrase.lower() in page.lower():
            stop(f"{label} 제한/캡차 문구('{phrase}')")
            return ""
    if "login" in final_path:
        stop(f"{label} 로그인 페이지로 이동({final_path}) -> 인증 만료 추정. "
             "COMETOPLAY_AUTH 값을 갱신해 주세요.")
        return ""
    if auth_required:
        has_login_form = any(m in page for m in LOGIN_MARKERS)
        has_auth_ok = any(m in page for m in AUTH_OK_MARKERS)
        if has_login_form and not has_auth_ok:
            stop(f"{label} 로그인 폼만 보임 -> 인증 만료 추정. "
                 "COMETOPLAY_AUTH 값을 갱신해 주세요.")
            return ""
        if not has_auth_ok:
            stop(f"{label} 로그인 상태 신호(로그아웃/마이페이지 등) 없음 "
                 "-> 인증 또는 페이지 구조 확인 필요")
            return ""
    return page


def parse_counts(text):
    """신청/모집 인원 추출. 상세 표기 '신청인원 4 / 모집인원 10' 우선."""
    m = re.search(r"신청\s*인원\s*([\d,]+)\s*/\s*모집\s*인원\s*([\d,]+)", text)
    if not m:
        m = re.search(r"신청\s*([\d,]+)\s*명.*?\s*/\s*모집\s*([\d,]+)\s*명",
                      text, re.S)
    if not m:
        m = re.search(r"신청자\s*한마디\s*([\d,]+)\s*/\s*([\d,]+)", text)
    if not m:
        return None, None
    return int(m.group(1).replace(",", "")), int(m.group(2).replace(",", ""))


def parse_period(text, label):
    """'리뷰어 신청 12.03 ~ 12.09' / '리뷰등록 12.11 ~ 12.25' 종료일."""
    m = re.search(r"(?:" + label + r")[^\d]{0,10}\d{1,2}[./]\d{1,2}\s*[~\-]\s*"
                  r"(\d{1,2})[./](\d{1,2})", text)
    return f"{int(m.group(1))}/{int(m.group(2))}" if m else ""


def grab_after(text, label, max_len=120):
    m = re.search(label + r"\s*[:：]?\s*\n?\s*([^\n]{1,%d})" % max_len, text)
    return m.group(1).strip() if m else ""


def parse_cards(page):
    """it_id 상세 링크 주변 텍스트로 카드 구성(중복 id 제거)."""
    matches = list(re.finditer(
        r'href="([^"]*item\.php\?[^"]*it_id=(\d+)[^"]*)"', page))
    out, seen = [], set()
    for i, m in enumerate(matches):
        cid = m.group(2)
        if cid in seen:
            continue
        seen.add(cid)
        end = matches[i + 1].start() if i + 1 < len(matches) \
            else m.start() + 2500
        inner = page[m.start():min(end, m.start() + 2500)]
        out.append(card_dict(cid, inner))
    return out


def card_dict(cid, inner):
    text = clean(inner)
    title_m = re.search(r"\[([^\]]{1,30})\]\s*([^\n]{2,80})", text)
    region = title_m.group(1).strip() if title_m else ""
    name = (title_m.group(2).strip() if title_m else
            grab_after(text, r"캠페인명|제목") or "")
    a, r = parse_counts(text)
    return {
        "campaignId": cid,
        "link": f"{BASE_URL}/item.php?it_id={cid}",
        "region": region,
        "name": name,
        "offer": grab_after(text, r"제공\s*내역"),
        "applicants": a,
        "recruit": r,
        "apply_end": parse_period(text, r"리뷰어\s*신청|신청\s*기간"),
        "review_end": parse_period(text, r"리뷰\s*등록|리뷰등록"),
        "text": text,
    }


def region_ok(text):
    if any(t in text for t in EXCLUDE_TOKENS):
        return False
    return any(t in text for t in INCLUDE_TOKENS)


def type_excluded(text):
    head = text[:300]
    return any(t in head for t in EXCLUDE_TYPES)


def status_of(text):
    for label in ["선정", "미선정", "신청중", "대기", "종료", "완료"]:
        if label in text:
            return "선정(체험중)" if label == "선정" else (
                "신청중" if label in ("신청중", "대기") else label)
    return "신청중"


def discover_search_url(session):
    """메인 페이지 검색 폼에서 action/입력명을 발견. 실패 시 폴백 1종."""
    page = fetch(session, BASE_URL + "/", "메인(검색 폼 발견)")
    if STOP:
        return ""
    for form in re.finditer(r"<form[^>]*>(.*?)</form>", page, re.S | re.I):
        head = page[form.start():form.start() + 300]
        body = form.group(1)
        if not re.search(r"search|stx|keyword|query", head + body, re.I):
            continue
        action_m = re.search(r'action="([^"]*)"', head)
        input_m = re.search(
            r'<input[^>]*name="(stx|keyword|query|search\w*|q)"', body, re.I)
        if action_m and input_m:
            action = urljoin(BASE_URL + "/", html.unescape(action_m.group(1)))
            print(f"검색 폼 발견: {urlparse(action).path}?"
                  f"{input_m.group(1)}=", flush=True)
            sep = "&" if "?" in action else "?"
            return f"{action}{sep}{input_m.group(1)}="
    print("검색 폼 미발견 -> 폴백 /search.php?stx= 사용", flush=True)
    return BASE_URL + "/search.php?stx="


def main():
    now = kst_now()
    allowed, reason = schedule_allowed(now)
    if not allowed:
        print(f"놀러와 스케줄 실행 건너뜀 ({reason})", flush=True)
        return
    if not AUTH_RAW:
        print("COMETOPLAY_AUTH가 설정되지 않아 건너뜁니다.", flush=True)
        return
    if not WEBHOOK_URL:
        print("APPS_SCRIPT_WEBHOOK_URL이 설정되지 않아 건너뜁니다.", flush=True)
        return
    cookie = AUTH_RAW
    for prefix in ("cookie:", "Cookie:"):
        if cookie.startswith(prefix):
            cookie = cookie[len(prefix):].strip()
            break
    if len(cookie) >= 2 and cookie[0] == cookie[-1] and cookie[0] in ("'", '"'):
        cookie = cookie[1:-1].strip()
    # 진단: 쿠키 이름만 로그에 남긴다(값은 절대 금지)
    cookie_names = [p.split("=", 1)[0].strip() for p in cookie.split(";")
                    if "=" in p]
    print(f"COMETOPLAY_AUTH 쿠키 이름 {len(cookie_names)}개: "
          f"{', '.join(cookie_names[:12])}", flush=True)
    session = requests.Session()
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                      "AppleWebKit/537.36 (KHTML, like Gecko) "
                      "Chrome/159.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml",
        "Referer": BASE_URL + "/",
        "Cookie": cookie,
    })

    # 1단계: 내 신청 목록 (인증 검증 겸용)
    page = fetch(session, APPLIED_URL, "신청 목록", auth_required=True)
    if STOP:
        print("놀러와 인증/접속 실패로 이번 회차 중단합니다. "
              "재시도하지 않습니다.", flush=True)
        return
    print("인증 확인: 신청 목록 페이지 로그인 상태 신호 확인됨", flush=True)
    applied_cards = parse_cards(page)
    applied_ids = {c["campaignId"] for c in applied_cards}
    print(f"신청 목록 카드 {len(applied_cards)}건 추출", flush=True)

    applied_items = []
    for c in applied_cards:
        if not c["name"]:
            continue
        a, r = c["applicants"], c["recruit"]
        applied_items.append({
            "platform": "놀러와체험단",
            "status": status_of(c["text"]),
            "region": c["region"],
            "storeName": c["name"],
            "benefit": c["offer"],
            "possibleDays": "",
            "possibleTime": "",
            "impossibleDays": "",
            "applyEndAt": c["apply_end"],
            "reviewEndAt": c["review_end"],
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
    for it in applied_items:
        print(f"신청목록: [{it['status']}] {it['region']} "
              f"{it['storeName'][:40]} {it['link']}", flush=True)

    # 2단계: 지역 검색 최대 4회, 후보 수집
    search_prefix = discover_search_url(session)
    candidates = {}
    if not STOP:
        for kw in SEARCH_KEYWORDS:
            page = fetch(session, search_prefix + quote(kw),
                         f"지역 검색({kw})")
            if STOP:
                break
            cards = parse_cards(page)
            kept = 0
            for c in cards:
                if c["campaignId"] in applied_ids or \
                        c["campaignId"] in candidates:
                    continue
                if type_excluded(c["text"]):
                    continue
                if not region_ok(f"{c['region']} {c['name']} {c['text'][:200]}"):
                    continue
                a, r = c["applicants"], c["recruit"]
                if a and r and a / r < 5 and a < 300:
                    continue  # 인원 확인된 탈락만 제외, 미확인은 상세에서 판정
                candidates[c["campaignId"]] = c
                kept += 1
            print(f"지역 검색 {kw}: 카드 {len(cards)}건, "
                  f"신규 후보 {kept}건", flush=True)

    # 3단계: 신규 후보 상세 최대 8건 (인원·체험시간 확인 후 최종 판정)
    def sort_key(c):
        a, r = c["applicants"], c["recruit"]
        return -(a / r) if a and r else 0
    ordered = sorted(candidates.values(), key=sort_key)
    final, detail_calls = [], 0
    for c in ordered:
        if detail_calls >= MAX_DETAIL_CALLS or STOP:
            break
        detail_calls += 1
        detail = fetch(session, c["link"], "상세")
        if STOP:
            break
        text = clean(detail)
        a, r = parse_counts(text)
        if a:
            c["applicants"], c["recruit"] = a, r
        c["offer"] = c["offer"] or grab_after(text, r"제공\s*내역")
        c["apply_end"] = c["apply_end"] or parse_period(
            text, r"리뷰어\s*신청|신청\s*기간")
        c["review_end"] = c["review_end"] or parse_period(
            text, r"리뷰\s*등록|리뷰등록")
        c["address"] = grab_after(text, r"업체\s*주소")
        m = re.search(r"체험\s*가능\s*시간[^\n]*\n?\s*([^\n]{1,60})", text)
        c["experience_time"] = m.group(1).strip() if m else ""
        if type_excluded(text) or not region_ok(
                f"{c['region']} {c['name']} {c.get('address', '')}"):
            print(f"상세 제외(유형/지역) id={c['campaignId']} "
                  f"{c['name'][:30]}", flush=True)
            continue
        a, r = c["applicants"], c["recruit"]
        if not a or not r or (a / r < 5 and a < 300):
            print(f"상세 제외(경쟁률) id={c['campaignId']} {c['name'][:30]} "
                  f"신청 {a}명·모집 {r}명", flush=True)
            continue
        final.append(c)
        print(f"상세 확인 id={c['campaignId']} {c['name'][:30]} "
              f"신청 {a}명·모집 {r}명 {a / r:.1f}대1 "
              f"체험시간={c['experience_time'] or '미확인'}", flush=True)

    print(f"놀러와 후보 {len(final)}건 (상세조회 {detail_calls}회), "
          f"신청내역 반영 {len(applied_items)}건", flush=True)
    for c in final:
        print(f"후보: {c['region']} {c['name']} 신청 {c['applicants']}명·"
              f"모집 {c['recruit']}명 "
              f"{c['applicants'] / c['recruit']:.1f}대1 "
              f"신청마감 {c['apply_end'] or '미확인'} "
              f"리뷰마감 {c['review_end'] or '미확인'} {c['link']}",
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
