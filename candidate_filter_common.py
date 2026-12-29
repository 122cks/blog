"""체험단 후보 공통 필터(2026-12-29).

여러 파서가 같은 기준을 쓰도록 한곳에 모은다. 체험단 사이트에는 접속하지
않는다(known_details만 우리 시트 웹훅에 읽기 전용으로 묻는다).
- is_non_food: 음식점·카페가 아닌 캠페인(미용·안경·강습 등) 제외
- is_gem: 지역별 최소 제공 금액과 경쟁률 상한을 만족하는 알짜 여부
- is_easy_gem: 경쟁률 5대1 미만이지만 제공이 좋은 후보(버리지 않는다)
- regions_for_now: 회차(아침/오후)별 검색 지역
- cap_candidates: 알짜를 먼저 남기고 회차당 전송 건수를 제한
"""

import re
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
MAX_SEND = 30

_NON_FOOD_RE = re.compile(
    r"헤어(?!질)|브로우|눈썹|반영구|필라테스|(?<!필)요가(?!든)|골프|왁싱|마사지|"
    r"테라피|에스테틱|네일|학원|레슨|\bpt\b|안경|콘택트\s*렌즈|수강|강습|"
    r"뷰티(?!풀)|(?<![가-힣])신점|보살|타로|(?<!회)사주|상담|테일러|셔츠|세차|문신|타투|"
    r"염색|(?<!요거)커트(?!러리)|컷트|바버|미용|두피|각질|산소케어|웰니스|"
    r"헬스|피트니스|점핑|스터디|스튜디오|사진관|액자|한의원|의원|치과|"
    r"병원|클리닉|힐링센터|태닝|스파(?!게티|이시|이스|클|크)|"
    r"(?<![가-힣])펌(?!킨|프)|수영장|스윔|클라이밍|볼링|방탈출|꽃집|플라워|"
    r"꽃다발|세탁|인테리어|반려견\s*미용|스킨(?!십)|에스떼|메이크업|윤곽|"
    r"체형|재활|바디\s*(?:관리|케어)|셀룰라이트|아크네|리프팅|매트리스|카페트|"
    r"리셋\s*케어|속\s*눈썹|안마|도수|LDM|탈모|관리\s*1\s*회|1\s*회\s*관리|발레|복싱|주짓수|태권도|"
    r"향수|조향|원데이\s*클래스|(?<!무)한복(?!어|집)|가발|가르마", re.I)
# 제공 문구에만 걸렸을 때, 음식 단어가 있으면 식당으로 본다.
_FOOD_RE = re.compile(
    r"식사|국밥|고기|한우|갈비|삼겹|곱창|족발|보쌈|치킨|피자|파스타|초밥|(?<!\d)(?<!\d )회\b|"
    r"횟집|짬뽕|탕수육|국수|냉면|찌개|전골|샤브|커피|음료|디저트|케이크|"
    r"베이커리|브런치|돈까스|덮밥|김밥|떡볶이|메뉴|식당|오마카세|코스\s*요리")
# 식사가 붙어 있어도 음식점 체험이 아닌 것.
_STRONG_RE = re.compile(r"소개팅|웨딩\s*(?:홀|상담)|코어\s*체험|결혼\s*상담")
_BODY_NAME_RE = re.compile(r"[가-힣]바디(?![가-힣])")
# 피부는 '피부 관리'처럼 시술일 때만 뺀다(콜라겐 안내 문구 오탐 방지).
_SKIN_RE = re.compile(r"피부\s*(?:관리|과|샵|케어)")


def is_non_food(name, offer=""):
    """업체명·제공 문구가 음식점·카페가 아닌 곳이면 True."""
    name = str(name or "")
    offer = str(offer or "")[:200]
    if _NON_FOOD_RE.search(name) or _SKIN_RE.search(name) \
            or _BODY_NAME_RE.search(name) \
            or _STRONG_RE.search(name + "\n" + offer):
        return True
    if not (_NON_FOOD_RE.search(offer) or _SKIN_RE.search(offer)):
        return False
    return not _FOOD_RE.search(name + "\n" + offer)


def offer_amount(text):
    """제공 문구에서 가장 큰 금액(원). 없으면 0."""
    text = str(text or "")
    amounts = [0]
    for m in re.finditer(
            r"(\d+(?:\.\d+)?)\s*만(?:\s*(\d)\s*천|\s*(\d,?\d{3})(?=\s*원))?",
            text):
        amounts.append(int(round(float(m.group(1)) * 10000))
                       + int(m.group(2) or 0) * 1000
                       + int((m.group(3) or "0").replace(",", "")))
    for m in re.finditer(
            r"(?<![\d,.])(\d{1,3}(?:,\d{3})+|\d{4,7})\s*원", text):
        amounts.append(int(m.group(1).replace(",", "")))
    return max(amounts)


def gem_need(region):
    """지역별 알짜 최소 제공 금액(원)."""
    region = str(region or "")
    if re.search(r"고양|김포|일산", region):
        return 70000
    if re.search(r"부평|청라|서해|서구|계양|부천|강서", region):
        return 40000
    return 50000


def is_gem(region, offer, applicants, recruit, max_ratio=20):
    """제공이 지역 기준 이상이고 경쟁률이 상한 이하면 알짜.

    경쟁률이 낮거나 신청이 0명이어도 당첨이 쉬운 것이라 알짜로 본다
    (2026-12-29: 3대1 미만을 버려 포포몬·포블로그·가보자 알짜를 놓쳤다).
    """
    if applicants in (None, "") or not recruit:
        return False
    return (offer_amount(offer) >= gem_need(region)
            and applicants / recruit <= max_ratio)


def is_easy_gem(region, offer, applicants, recruit):
    """경쟁률 5대1 미만이라 기존 기준에서 빠지지만 제공이 좋은 후보."""
    return (is_gem(region, offer, applicants, recruit)
            and applicants / recruit < 5)


def is_morning(hour=None):
    if hour is None:
        hour = datetime.now(KST).hour
    return hour < 12


def regions_for_now(morning, evening, hour=None):
    """KST 12시 전이면 아침 지역, 아니면 오후 지역."""
    return list(morning if is_morning(hour) else evening)


def cap_candidates(candidates, limit=MAX_SEND, max_ratio=20):
    """알짜 우선으로 최대 limit건만 남긴다. 원래 순서는 유지한다."""
    def field(c, *names):
        for n in names:
            if c.get(n) not in (None, ""):
                return c.get(n)
        return ""

    def num(v):
        m = re.search(r"\d+(?:\.\d+)?",
                      str("" if v is None else v).replace(",", ""))
        return float(m.group()) if m else None

    scored = []
    for i, c in enumerate(candidates):
        offer = field(c, "benefit", "offer")
        a, r = num(c.get("applicants")), num(c.get("recruit"))
        ratio = a / r if a and r else 0
        gem = is_gem(f"{field(c, 'region')} {field(c, 'name', 'storeName')}",
                     offer, a, r, max_ratio)
        c["_gem"] = gem
        over = ratio > max_ratio
        scored.append((not gem, over, -offer_amount(offer), i))
    keep = {row[3] for row in sorted(scored)[:limit]}
    return [c for i, c in enumerate(candidates) if i in keep]


def rotate(entries, size, turn):
    """상세 상한보다 많으면 회차마다 시작 위치를 돌린다."""
    entries = list(entries)
    size = max(int(size or 1), 1)
    if len(entries) <= size:
        return entries
    pages = -(-len(entries) // size)
    start = (int(turn) % pages) * size
    return entries[start:] + entries[:start]


def gem_first(candidates):
    """알짜를 앞에 두고 나머지 순서는 유지한다(상세를 먼저 열 순서)."""
    return sorted(candidates, key=lambda c: not c.get("_gem"))


_KNOWN_RE = re.compile(
    r"KNOWN_DETAILS:cand=([\d,]*):applied=([\d,]*):selected=([\d,]*)"
    r"(?::all=([\d,]*))?:end")


def parse_known_details(text):
    """웹훅 응답에서 상세를 이미 확보한 캠페인 ID 묶음을 뽑는다."""
    m = _KNOWN_RE.search(str(text or ""))
    if not m:
        return None
    return {key: {x for x in (m.group(i) or "").split(",") if x}
            for i, key in enumerate(
                ("cand", "applied", "selected", "all"), 1)}


def known_details(webhook_url, platform):
    """시트에 상세가 채워진 캠페인을 묻는다. 실패하면 None(기존 방식 유지).

    같은 캠페인의 상세를 회차마다 다시 여는 낭비를 막는다. 상세 상한은
    그대로다. 시트는 빈 값으로 기존 값을 지우지 않아 건너뛰어도 안전하다.
    """
    if not str(webhook_url or "").lower().startswith("https://"):
        return None
    try:
        import requests
        res = requests.post(webhook_url, json={"stateQuery": {
            "platform": platform, "kind": "knownDetails"}}, timeout=60)
        res.raise_for_status()
        known = parse_known_details(res.text)
    except Exception as exc:
        print(f"상세 확보 목록 조회 실패({type(exc).__name__}) -> 기존 순서",
              flush=True)
        return None
    if known is None:
        print("상세 확보 목록 없음 -> 기존 순서", flush=True)
        return None
    print("상세 확보: 후보 {cand}건·신청중 {applied}건·선정 {selected}건"
          " -> 다시 열지 않음".format(
              **{k: len(v) for k, v in known.items()}), flush=True)
    return known


def order_unknown(gems, rest, known, amount, cid):
    """상세를 열 후보만: 모르는 곳 중 알짜를 제공 금액 순으로 먼저."""
    skip = known["cand"]
    return (sorted((x for x in gems if str(cid(x)) not in skip),
                   key=lambda x: -amount(x))
            + [x for x in rest if str(cid(x)) not in skip])
