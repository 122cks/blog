#!/usr/bin/env python3
"""2026-12-24 제공·신청마감 빈칸 사유/마감 경과 제외 합성 테스트.

양문숯불갈비 개화산역점(디너의여왕) 사례: 제공·신청마감이 빈칸인 채
마감 지난 후보가 리스트에 실렸다. 검증 항목:
- 양문 픽스처(리뷰정보/8만원 체험권 (2인기준)/신청 마감까지 2일)
  제공·신청마감 추출
- 마감 지난 날짜·D+ 후보 판정 앞단 제외, 날짜 미확인 후보 포함
- 빈칸 사유 5종(상세 미조회 상한/중단·상세 빈 응답·추출 실패·미표시)
  + detailChecked payload
- 제공 라벨 변형(리뷰 정보·체험 내용·지원내역·단독 제공·혜택)과
  금액 표기(5천원·3만5천원·₩80,000·8만 상당), 신청/마감 동행 줄 분리
- 마감 라벨 변형(신청 기간·모집기간·접수 마감)과 '12.23 마감'·'~12/23'
- 웹훅: 보완 필요·실패 원인·날짜 확인에 사유 표시, 재계산 시 유지
접속 횟수·상한·간격 변경 없음.
실행: python3 tests/test_benefit_deadline_20261224.py
"""
import importlib.util
import os
import shutil
import subprocess
import sys
from datetime import timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PARSERS = [
    "assaview", "cheheomin", "chuble", "cometoplay", "dinnerqueen",
    "fourblog", "gaboja", "gangnam", "modootogether", "mrblog",
    "odiya", "openreview", "popomon", "reviewnote", "reviewplace",
    "reviewus", "ringble", "seoulouba", "storyn", "weu",
]
failures = []


def check(cond, msg):
    if not cond:
        failures.append(msg)


def load(name):
    path = os.path.join(ROOT, name + "_to_sheet.py")
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def today_of(mod):
    fn = getattr(mod, "kst_now", None) or getattr(mod, "get_kst_now")
    return fn().date()


OFFER_CASES = [
    ("리뷰정보\n8만원 체험권 (2인기준)", "8만원 체험권 (2인기준)"),
    ("리뷰 정보\n8만원 체험권 (2인기준)", "8만원 체험권 (2인기준)"),
    ("혜택: 5천원 음료", "5천원 음료"),
    ("지원내역\n3만5천원 식사권", "3만5천원 식사권"),
    ("체험 내용 ₩80,000 이용권", "₩80,000 이용권"),
    ("단독 제공 8만 상당 세트", "8만 상당 세트"),
    ("8만원 체험권 · 신청 마감 12/23", "8만원 체험권"),
    ("신청 마감 12/23 · 8만원 체험권", "8만원 체험권"),
]


def test_offer_and_deadline(name, mod):
    for text, want in OFFER_CASES:
        got = mod._offer_from_text(text)
        check(got == want, f"{name} 제공 {text!r} -> {got!r} != {want!r}")
    today = today_of(mod)
    past = (today - timedelta(days=1)).isoformat()
    future = (today + timedelta(days=2)).isoformat()
    check(mod._apply_deadline_passed(past), f"{name} 지난 마감 제외")
    check(not mod._apply_deadline_passed(future), f"{name} 미래 마감 포함")
    check(not mod._apply_deadline_passed(today.isoformat()),
          f"{name} 오늘 마감 포함")
    check(mod._apply_deadline_passed("", "D+2"), f"{name} D+ 제외")
    check(not mod._apply_deadline_passed(""), f"{name} 날짜 미확인 포함")
    check(mod._loose_apply_deadline("12.23 마감") == "12/23",
          f"{name} 12.23 마감")
    check(mod._loose_apply_deadline("신청 ~12/23") == "12/23",
          f"{name} ~12/23")
    if hasattr(mod, "extract_deadline"):
        check(mod.extract_deadline("신청 기간 12.20 ~ 12.23",
                                   ["신청 마감"]) == "12/23",
              f"{name} 신청 기간 라벨")
        check(mod.extract_deadline("모집기간 12.20~12.26",
                                   ["신청 마감"]) == "12/26",
              f"{name} 모집기간 라벨")
        check(mod.extract_deadline("접수 마감 12/26",
                                   ["신청 마감"]) == "12/26",
              f"{name} 접수 마감 라벨")
        check(mod.extract_deadline("12.23 마감", ["신청 마감"]) == "12/23",
              f"{name} 느슨한 마감 표기")


def base_card(**kw):
    c = {"campaignId": "1", "link": "https://example.com/1",
         "region": "인천 부평", "name": "양문숯불갈비", "offer": "",
         "applicants": 100, "recruit": 10, "text": "양문숯불갈비",
         "type": "visit", "channel": "blog"}
    c.update(kw)
    return c


def test_missing_reasons(name, mod):
    # 상세 미조회(상한)
    item = mod.candidate_item(base_card())
    check(item["benefitMissingReason"] == "상세 미조회(상한)",
          f"{name} 사유 상한 {item['benefitMissingReason']!r}")
    check(item["applyEndMissingReason"] == "상세 미조회(상한)",
          f"{name} 마감 사유 상한")
    check(item["detailChecked"] is False, f"{name} detailChecked False")
    # 상세 미조회(중단)
    if hasattr(mod, "STOP"):
        mod.STOP = True
    if hasattr(mod, "STOP_REQUESTS"):
        mod.STOP_REQUESTS = True
    try:
        item = mod.candidate_item(base_card())
        check(item["benefitMissingReason"] == "상세 미조회(중단)",
              f"{name} 사유 중단 {item['benefitMissingReason']!r}")
    finally:
        if hasattr(mod, "STOP"):
            mod.STOP = False
        if hasattr(mod, "STOP_REQUESTS"):
            mod.STOP_REQUESTS = False
    # 상세 빈 응답: checked를 세우지 않는다
    c = base_card()
    check(mod._mark_detail_result(c, "") is False, f"{name} 빈 응답 False")
    item = mod.candidate_item(c)
    check(item["benefitMissingReason"] == "상세 빈 응답",
          f"{name} 사유 빈 응답")
    check(item["detailChecked"] is False, f"{name} 빈 응답 checked 아님")
    # 추출 실패(상세에 문구 있음)
    c = base_card()
    mod._mark_detail_result(c, "제공내역\n키워드 안내\n신청 마감 안내")
    item = mod.candidate_item(c)
    check(item["benefitMissingReason"] == "추출 실패(상세에 문구 있음)",
          f"{name} 사유 추출 실패 {item['benefitMissingReason']!r}")
    check(item["applyEndMissingReason"] == "추출 실패(상세에 문구 있음)",
          f"{name} 마감 사유 추출 실패")
    check(item["detailChecked"] is True, f"{name} detailChecked True")
    # 미표시(상세에 없음)
    c = base_card()
    mod._mark_detail_result(c, "맛집 소개\n영업시간 안내")
    item = mod.candidate_item(c)
    check(item["benefitMissingReason"] == "미표시(상세에 없음)",
          f"{name} 사유 미표시")
    check(item["applyEndMissingReason"] == "미표시(상세에 없음)",
          f"{name} 마감 사유 미표시")
    # 값이 있으면 사유 없음
    c = base_card(offer="3만원 식사권")
    mod._mark_detail_result(c, "제공내역 3만원 식사권")
    item = mod.candidate_item(
        c, apply_end=(today_of(mod) + timedelta(days=2)).isoformat())
    check(item["benefitMissingReason"] == "", f"{name} 제공 있으면 사유 없음")
    check(item["applyEndMissingReason"] == "", f"{name} 마감 있으면 사유 없음")


def test_front_exclusion(name, mod):
    today = today_of(mod)
    past = (today - timedelta(days=1)).isoformat()
    future = (today + timedelta(days=2)).isoformat()
    past_card = base_card(text=f"양문숯불갈비\n신청 마감 {past}")
    future_card = base_card(text=f"양문숯불갈비\n신청 마감 {future}")
    unknown_card = base_card(text="양문숯불갈비\n3만원 식사권")
    if hasattr(mod, "candidate_status") and name != "popomon":
        check(mod.candidate_status(dict(past_card), set(), set()) == "",
              f"{name} 앞단 지난 마감 제외")
        check(mod.candidate_status(dict(future_card), set(), set()) != "",
              f"{name} 앞단 미래 마감 포함")
        check(mod.candidate_status(dict(unknown_card), set(), set()) != "",
              f"{name} 앞단 날짜 미확인 포함")
    if hasattr(mod, "fallback_candidate"):
        check(mod.fallback_candidate([dict(past_card)], set(), set()) is None,
              f"{name} fallback 지난 마감 제외")
    if hasattr(mod, "candidate_ok"):
        check(mod.candidate_ok(dict(past_card), set(), set()) is False,
              f"{name} candidate_ok 지난 마감 제외")
        check(mod.candidate_ok(dict(future_card), set(), set()) is True,
              f"{name} candidate_ok 미래 마감 포함")
        check(mod.candidate_ok(dict(unknown_card), set(), set()) is True,
              f"{name} candidate_ok 날짜 미확인 포함")


def test_yangmun_fixture():
    mod = load("dinnerqueen")
    today = today_of(mod)
    fixture = ("[서울 강서] 양문숯불갈비 개화산역점\n리뷰정보\n"
               "8만원 체험권 (2인기준)\n신청 마감까지 2일\n"
               "체험시간 평일 17:00~21:00")
    c = base_card(campaignId="1706377", region="서울 강서",
                  name="양문숯불갈비 개화산역점", text=fixture)
    mod.enrich_card_from_detail(c, fixture)
    check(c.get("offer") == "8만원 체험권 (2인기준)",
          f"양문 제공 추출 {c.get('offer')!r}")
    check(c.get("apply_end") == (today + timedelta(days=2)).isoformat(),
          f"양문 신청마감 추출 {c.get('apply_end')!r}")
    item = mod.candidate_item(c, apply_end=c.get("apply_end", ""),
                              review_end=c.get("review_end", ""))
    check(item["benefit"] == "8만원 체험권 (2인기준)", "양문 payload 제공")
    check(item["benefitMissingReason"] == "", "양문 제공 사유 없음")
    check(item["applyEndMissingReason"] == "", "양문 마감 사유 없음")
    check(item["detailChecked"] is True, "양문 detailChecked")
    # 상세 배분: 마감 임박 후보가 경쟁률 높은 후보보다 먼저 온다
    urgent = base_card(campaignId="u", text="맛집 D-1", applicants=50)
    rich = base_card(campaignId="r", text="맛집 D-10", applicants=900)
    ordered = sorted([rich, urgent], key=mod._main_detail_priority)
    check(ordered[0]["campaignId"] == "u", "디너 상세 배분 마감 임박 우선")
    check(not hasattr(mod, "_detail_order"), "디너 _detail_order 제거")


def test_gangnam_reviewnote():
    mod = load("gangnam")
    today = today_of(mod)
    past = (today - timedelta(days=1)).isoformat()
    item = {"campaignId": "1", "cardText":
            f"[인천 부평] 맛집\n신청 100명 / 모집 10명\n신청 마감 {past}"}
    shortlist, _ = mod.build_shortlist({"1": item}, set())
    check(shortlist == [], "강남 앞단 지난 마감 제외")
    item["cardText"] = item["cardText"].replace(
        past, (today + timedelta(days=2)).isoformat())
    shortlist, _ = mod.build_shortlist({"1": item}, set())
    check(len(shortlist) == 1, "강남 미래 마감 포함")

    mod = load("reviewnote")
    today = today_of(mod)
    past = (today - timedelta(days=1)).isoformat()
    future = (today + timedelta(days=2)).isoformat()

    def raw(cid, title, apply_end):
        return {"id": cid, "channel": "BLOG", "sort": "VISIT",
                "city": "인천", "sido": {"name": "부평구"},
                "applicantCount": 100, "infNum": 10, "title": title,
                "offer": "3만원 식사권", "applyEndAt": apply_end}

    batches = [[raw("1", "지난맛집", past), raw("2", "미래맛집", future),
                raw("3", "맛집 모집마감", future)], []]
    orig_fetch, orig_sleep = mod.fetch_json, mod.time.sleep
    mod.fetch_json = lambda session, url: batches.pop(0)
    mod.time.sleep = lambda s: None
    try:
        items = mod.fetch_candidates(None, set())
    finally:
        mod.fetch_json, mod.time.sleep = orig_fetch, orig_sleep
    names = [it["storeName"] for it in items]
    check(names == ["미래맛집"], f"리뷰노트 마감 경과·종료 제외 {names}")
    check(mod.CANDIDATE_COVERAGE.get("candidateDeadlinePassedExcluded") == 2,
          "리뷰노트 제외 통계")
    check(items and items[0]["benefitMissingReason"] == "",
          "리뷰노트 제공 사유 없음")
    check(items and items[0]["detailChecked"] is False,
          "리뷰노트 detailChecked False")


def test_webhook_js():
    if not shutil.which("node"):
        print("node 없음: 웹훅 JS 테스트 건너뜀")
        return
    gs = os.path.join(ROOT, "apps_script_parser_webhook.gs")
    script = r"""
const fs = require('fs');
const vm = require('vm');
const ctx = {console, Utilities: {formatDate: (d, tz, f) => {
  const p = n => String(n).padStart(2, '0');
  if (f === 'yyyy-MM-dd') return d.getFullYear() + '-' + p(d.getMonth()+1) + '-' + p(d.getDate());
  return '';
}}};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), ctx);
const bad = [];
const has = (s, sub, label) => { if (String(s).indexOf(sub) < 0) bad.push(label + ':' + s); };
const hasnt = (s, sub, label) => { if (String(s).indexOf(sub) >= 0) bad.push(label + ':' + s); };
const headers = ['플랫폼','업체명','지역','제공','체험시간','신청 마감','리뷰 마감',
  '링크','신청 상태','신청목록 대조','보완 필요','실패 원인','날짜 확인',
  '만료 여부','링크·시간 확보 여부','추천 여부','추천 사유','신청자수',
  '모집인원','경쟁률','확인 일시','마지막 확인 회차','가능 요일','불가 요일',
  '캠페인ID','출처'];
const col = {}; headers.forEach((h, i) => col[h] = i);
const today = new Date(); const p = n => String(n).padStart(2, '0');
const todayIso = today.getFullYear() + '-' + p(today.getMonth()+1) + '-' + p(today.getDate());
const future = new Date(today.getTime() + 5 * 86400000);
const futureIso = future.getFullYear() + '-' + p(future.getMonth()+1) + '-' + p(future.getDate());
function blankRow() { return new Array(headers.length).fill(''); }
// 병합: payload 사유가 보완 필요·실패 원인·날짜 확인에 표시된다
let row = blankRow();
ctx.parserMergeCandidateRow_(row, col, {
  platform: '디너의여왕', storeName: '맛집', region: '인천 부평',
  benefit: '', possibleTime: '평일 18:00~21:00', applyEndAt: '',
  reviewEndAt: '', link: 'https://example.com/1', campaignId: '1',
  applicants: 100, recruit: 10, status: '후보', appliedChecked: true,
  checkedAt: todayIso + 'T10:00:00+09:00', source: 'parser',
  benefitMissingReason: '상세 미조회(상한)',
  applyEndMissingReason: '추출 실패(상세에 문구 있음)',
  reviewEndMissingReason: '미표시(상세에 없음)'});
has(row[col['보완 필요']], '제공: 상세 미조회(상한)', 'needs-benefit');
has(row[col['보완 필요']], '신청 마감: 추출 실패(상세에 문구 있음)', 'needs-apply');
has(row[col['보완 필요']], '리뷰 마감: 미표시(상세에 없음)', 'needs-review');
has(row[col['실패 원인']], '제공: 상세 미조회(상한)', 'fail-benefit');
has(row[col['날짜 확인']], '신청 마감 확인 불가(추출 실패(상세에 문구 있음))', 'date-apply');
// 사유 없이 전체 행 재계산해도 사유가 유지된다
ctx.parserRecomputeCandidateDerived_(row, col, '');
has(row[col['보완 필요']], '제공: 상세 미조회(상한)', 'needs-keep');
// 값이 채워지면 사유 항목이 빠진다
row[col['제공']] = '8만원 체험권';
row[col['신청 마감']] = futureIso;
ctx.parserRecomputeCandidateDerived_(row, col, '');
hasnt(row[col['보완 필요']], '제공', 'needs-filled-benefit');
hasnt(row[col['보완 필요']], '신청 마감', 'needs-filled-apply');
if (bad.length) { console.error(bad.join(',')); process.exit(1); }
"""
    r = subprocess.run(["node", "-e", script, gs],
                       capture_output=True, text=True)
    check(r.returncode == 0,
          f"웹훅 JS 테스트 실패: {r.stderr.strip()[:600]}")


def main():
    for name in PARSERS:
        mod = load(name)
        test_offer_and_deadline(name, mod)
        test_missing_reasons(name, mod)
        test_front_exclusion(name, mod)
    test_yangmun_fixture()
    test_gangnam_reviewnote()
    test_webhook_js()
    if failures:
        print(f"실패 {len(failures)}건")
        for f in failures:
            print("-", f)
        return 1
    print(f"제공·마감 사유/경과 제외 합성 테스트 전부 통과 (파서 {len(PARSERS)}개)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
