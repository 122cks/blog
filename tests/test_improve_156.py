#!/usr/bin/env python3
"""2026-12-24 개선 1·5·6 + 위유 쓰레기 업체명 합성 테스트.

1. 타임아웃 재시도 제거: 전 파서 소스에 재시도 루프/30초 대기가
   없고, fetch 타임아웃 시 요청 1회로 즉시 중단·기록한다.
5. 신청중 신청자수·경쟁률 최신값 갱신(빈값 덮기 금지, 선정 유지),
   선정 상세에서 포스팅 가이드 함께 수집(추가 요청 없음).
6. 예정 슬롯 표기, 상태 확인불가 토큰 진단 전 파서.
+. 위유 RSC 쓰레기 업체명 거부·대체 추출, 웹훅 방어.
실행: python3 tests/test_improve_156.py
"""
import importlib.util
import os
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PARSERS = [
    "assaview", "cheheomin", "chuble", "cometoplay", "dinnerqueen",
    "fourblog", "gaboja", "gangnam", "modootogether", "mrblog",
    "odiya", "openreview", "popomon", "reviewnote", "reviewplace",
    "reviewus", "ringble", "seoulouba", "storyn", "weu",
]
KST = timezone(timedelta(hours=9))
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


class TimeoutSession:
    def __init__(self, exc):
        self.calls = 0
        self.exc = exc
        self.headers = {}

    def get(self, *a, **kw):
        self.calls += 1
        raise self.exc

    def post(self, *a, **kw):
        self.calls += 1
        raise self.exc


def test_no_timeout_retry(name, mod):
    src = open(os.path.join(ROOT, name + "_to_sheet.py"),
               encoding="utf-8").read()
    check("for attempt in (1, 2)" not in src, f"{name} 재시도 루프 잔존")
    check("time.sleep(30)" not in src, f"{name} 30초 대기 잔존")
    check("재시도 후에도" not in src, f"{name} 재시도 문구 잔존")
    fetch = getattr(mod, "fetch", None)
    if fetch is None:
        return
    import requests
    for attr, val in (("STOP", False), ("STOP_KIND", ""),
                      ("STOP_REASON", ""), ("LAST_REQUEST_AT", 0)):
        if hasattr(mod, attr):
            setattr(mod, attr, val)
    session = TimeoutSession(requests.Timeout("t"))
    real_sleep = mod.time.sleep
    mod.time.sleep = lambda s: None
    try:
        result = fetch(session, mod.BASE_URL + "/x", "테스트")
    finally:
        mod.time.sleep = real_sleep
    check(session.calls == 1,
          f"{name} 타임아웃 요청 {session.calls}회 (1회여야 함)")
    check(result == "", f"{name} 타임아웃 결과 {result!r}")
    check(getattr(mod, "STOP_KIND", "") == "timeout",
          f"{name} 타임아웃 중단 기록 없음: {getattr(mod, 'STOP_KIND', '')}")


def test_counts_and_guide(name, mod):
    # 신청자수 추출: 쌍 패턴 + 날짜 오인 방지
    check(mod._extract_applicants_recruit("신청 120 / 모집 10") == (120, 10),
          f"{name} 신청/모집 추출")
    check(mod._extract_applicants_recruit("모집 10명, 신청 120명") == (120, 10),
          f"{name} 모집/신청 추출")
    check(mod._extract_applicants_recruit("신청 마감 12/25") == (None, None),
          f"{name} 날짜를 신청자수로 오인")
    check(mod._extract_applicants_recruit("신청자수 미표시") == (None, None),
          f"{name} 미표시 추출")
    # 신청중 갱신 / 빈값 유지 / 선정 유지
    item = {"status": "신청중", "applicants": 30, "recruit": 10,
            "competitionRatio": 3.0}
    check(mod._refresh_pending_counts(item, 120, 10)
          and item["applicants"] == 120
          and item["competitionRatio"] == 12.0,
          f"{name} 신청중 최신값 갱신 {item}")
    check(not mod._refresh_pending_counts(item, None, None)
          and item["applicants"] == 120,
          f"{name} 빈값으로 덮음 {item}")
    selected = {"status": "선정(체험중)", "applicants": 30, "recruit": 10,
                "competitionRatio": 3.0}
    check(not mod._refresh_pending_counts(selected, 120, 10)
          and selected["applicants"] == 30,
          f"{name} 선정 행을 갱신함 {selected}")
    # 포스팅 가이드: 라벨 구간만, 체험 가이드와 분리
    text = ("체험 가이드\n예약 필수\n포스팅 가이드\n"
            "키워드 3회 이상 포함해 작성\n리뷰 마감 2027-01-05")
    guide = mod._posting_guide_from_detail(text)
    check("키워드 3회" in guide and "예약 필수" not in guide,
          f"{name} 포스팅 가이드 추출 {guide!r}")
    check(mod._posting_guide_from_detail("체험 가이드\n예약 필수") == "",
          f"{name} 체험 가이드를 포스팅으로 오인")


def test_slot_and_tokens(name, mod):
    weekday = (getattr(mod, "SCHEDULE_WEEKDAY_KST", None)
               or getattr(mod, "REVIEWNOTE_SCHEDULE_WEEKDAY_KST"))
    weekend = (getattr(mod, "SCHEDULE_WEEKEND_KST", None)
               or getattr(mod, "REVIEWNOTE_SCHEDULE_WEEKEND_KST"))
    monday = datetime(2026, 12, 28, tzinfo=KST)  # 월요일
    saturday = datetime(2026, 12, 26, tzinfo=KST)  # 토요일
    h, m = weekday[0]
    label = mod._scheduled_slot_label(
        monday.replace(hour=h, minute=m + 5))
    check(label == f"평일 {h:02d}:{m:02d} 슬롯",
          f"{name} 평일 슬롯 {label!r}")
    h, m = weekend[0]
    label = mod._scheduled_slot_label(
        saturday.replace(hour=h, minute=m + 5))
    check(label == f"주말 {h:02d}:{m:02d} 슬롯",
          f"{name} 주말 슬롯 {label!r}")
    check(mod._scheduled_slot_label(
        monday.replace(hour=23, minute=59)) == "예정 슬롯 창 밖",
        f"{name} 창 밖 표기")
    payload = mod.parse_status_payload("ok", "테스트", {})
    check("slot" in payload, f"{name} parseStatus.slot 없음")
    # 확인불가 토큰: 상태 관련 줄만, 긴 숫자 마스킹
    tokens = mod._unknown_status_tokens(
        "맛있는집\n심사중\n신청 120 / 모집 10\n전화 01012345678")
    check("심사중" in tokens, f"{name} 토큰 진단 {tokens}")
    check(all("12345678" not in t for t in tokens),
          f"{name} 토큰에 긴 숫자 노출 {tokens}")
    if name == "reviewnote":
        mod.UNKNOWN_STATUS_TOKENS[:] = ["WEIRD_TOKEN"]
        counts = mod._new_applied_status_counts()
        counts["상태 확인불가"] = 1
        reason = mod._applied_status_reason(counts, [])
        check("WEIRD_TOKEN" in reason, f"reviewnote 토큰 사유 {reason}")
        mod.UNKNOWN_STATUS_TOKENS[:] = []
    else:
        counts = mod._new_applied_status_counts()
        counts["상태 확인불가"] = 1
        reason = mod._applied_status_reason(
            counts, [], [{"tokens": ["심사중"]}])
        check("확인불가토큰[심사중" in reason,
              f"{name} 토큰 사유 {reason}")


def test_enrich_integration():
    mod = load("assaview")
    detail_text = ("신청 200 / 모집 10\n포스팅 가이드\n"
                   "방문 후기 키워드 포함 작성\n체험 가이드\n예약 필수")
    calls = []

    def fake_fetch(session, url, label, allow_404=False):
        calls.append(url)
        return detail_text

    base = {"benefit": "제공", "reviewEndAt": "2027-01-05",
            "announceAt": "2026-12-28", "businessGuide": "가이드",
            "keywords": "키워드", "contact": "010-0000-0000",
            "possibleTime": "평일 18시", "link": "https://x/1",
            "campaignId": "1", "storeName": "집"}
    selected = dict(base, status="선정(체험중)", postingGuide="",
                    applicants=30, recruit=10, competitionRatio=3.0)
    pending = dict(base, status="신청중", postingGuide="",
                   announceAt="", applicants=30, recruit=10,
                   competitionRatio=3.0, campaignId="2",
                   link="https://x/2")
    mod.STOP = False
    used = mod.enrich_applied_items(
        None, [selected, pending], 0, fake_fetch, lambda t: t, 8)
    check(used == 2 and len(calls) == 2,
          f"enrich 상세 호출 {used}/{len(calls)}")
    check("키워드 포함" in selected["postingGuide"],
          f"선정 포스팅 가이드 미수집 {selected['postingGuide']!r}")
    check(selected["applicants"] == 30, "선정 신청자수 변경됨")
    check(pending["applicants"] == 200
          and pending["competitionRatio"] == 20.0,
          f"신청중 상세 최신값 미갱신 {pending}")


def test_weu_garbage_name():
    mod = load("weu")
    check(mod._is_garbage_name("LoadingBoundaryProvider"), "weu 쓰레기 판정")
    check(mod._is_garbage_name("SuspenseBoundary"), "weu Suspense 판정")
    check(not mod._is_garbage_name("THE PLATE"), "weu 영문 상호 오판")
    check(not mod._is_garbage_name("맛있는집 본점"), "weu 한글 상호 오판")
    page = (
        '<script>self.__next_f.push([1,"LoadingBoundaryProvider '
        'href=\\"/ko-kr/detailPage/111\\" children"])</script>'
        '<div><a href="/ko-kr/detailPage/111">'
        '<span>[인천] 맛있는집 본점</span>'
        '<span>신청 120 / 모집 10</span></a></div>'
        '<div><a href="/ko-kr/detailPage/222">LoadingBoundaryProvider</a>'
        '<p>[부천] 진짜맛집</p><p>신청 50 / 모집 5</p></div>'
        '<div><a href="/ko-kr/detailPage/333">LoadingBoundaryProvider</a>'
        '<p>신청 10 / 모집 5</p></div>')
    cards = {c["campaignId"]: c for c in mod.parse_cards(page)}
    check(cards["111"]["name"] == "맛있는집 본점",
          f"weu RSC 카드 이름 {cards['111']['name']!r}")
    check(cards["222"]["name"] == "진짜맛집",
          f"weu 대체 추출 {cards['222']['name']!r}")
    check(cards["333"]["name"] == "",
          f"weu 쓰레기만 있으면 빈 이름이어야 함 {cards['333']['name']!r}")


def test_webhook_js():
    if not shutil.which("node"):
        print("node 없음: 웹훅 JS 테스트 건너뜀")
        return
    gs = os.path.join(ROOT, "apps_script_parser_webhook.gs")
    script = r"""
const fs = require('fs');
const vm = require('vm');
const ctx = {console, Utilities: {formatDate: () => ''}};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), ctx);
const bad = [];
if (!ctx.parserIsGarbageName_('LoadingBoundaryProvider')) bad.push('garbage');
if (ctx.parserIsGarbageName_('맛있는집 본점')) bad.push('korean');
if (ctx.parserIsGarbageName_('THE PLATE')) bad.push('english');
if (ctx.parserCompetitionText_(120, 10, '') !== '120/10 12.0:1') {
  bad.push('competition:' + ctx.parserCompetitionText_(120, 10, ''));
}
if (ctx.parserCompetitionText_('', '', '') !== '') bad.push('empty');
const src = fs.readFileSync(process.argv[1], 'utf8');
if (!src.includes('isPendingRow')) bad.push('pending-refresh-missing');
if (!src.includes('예정 슬롯')) bad.push('slot-missing');
if (bad.length) { console.error(bad.join(',')); process.exit(1); }
"""
    r = subprocess.run(["node", "-e", script, gs],
                       capture_output=True, text=True)
    check(r.returncode == 0,
          f"웹훅 JS 테스트 실패: {r.stderr.strip()[:300]}")


def main():
    for name in PARSERS:
        mod = load(name)
        test_no_timeout_retry(name, mod)
        test_counts_and_guide(name, mod)
        test_slot_and_tokens(name, mod)
    # 리뷰노트 상세 API 타임아웃도 1회만
    mod = load("reviewnote")
    import requests
    session = TimeoutSession(requests.Timeout("t"))
    real_sleep = mod.time.sleep
    mod.time.sleep = lambda s: None
    try:
        detail, status = mod.fetch_campaign_detail_once(session, "123")
    finally:
        mod.time.sleep = real_sleep
    check(session.calls == 1 and status.startswith("TIMEOUT"),
          f"reviewnote 상세 타임아웃 {session.calls}회 {status}")
    test_enrich_integration()
    test_weu_garbage_name()
    test_webhook_js()
    if failures:
        print(f"실패 {len(failures)}건")
        for f in failures:
            print("-", f)
        return 1
    print("개선 1·5·6 + 위유 업체명 합성 테스트 전부 통과 "
          f"(파서 {len(PARSERS)}개)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
