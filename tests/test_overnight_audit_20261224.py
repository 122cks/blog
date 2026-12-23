#!/usr/bin/env python3
"""2026-12-24 밤새 전수 점검 합성 테스트.

합성 입력으로 확인된 오판/누락 수정 검증:
- 상태: 선정되지 않음=미선정, 모집 진행중/당첨자 발표/취소 불가/
  예약 완료/체험 중지는 내 상태 아님
- D-day: 내일/모레/N일 후 마감
- 상대 리뷰 마감: 일주일·N주·N일내·종료 후·상시
- 신청자수: 슬래시 없는 쌍, 신청인원 라벨, 카드 날짜 오인 방지
- 지역: 부산 강서구 등 비수도권 동명 지역 제외
- 체험시간: 요일 목록/요일 접미/평일만·주말만/저녁/부터~까지/
  18시 이후/주말 불가 보존
- 링크 정규화: 추적 파라미터 경계(reference_id 보존)
- 웹훅: 경쟁률 340/10 오판, 지역 토큰 동기화, 상대 마감 채움,
  자리표시 정의, 제공 금액 천원, 선정되지 않음, 18시 이후 판정
접속 횟수·상한·간격 변경 없음.
실행: python3 tests/test_overnight_audit_20261224.py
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


def test_common(name, mod):
    # D-day (전 파서)
    check(mod._card_dday_days("내일 마감") == 1, f"{name} 내일 마감")
    check(mod._card_dday_days("모레 마감") == 2, f"{name} 모레 마감")
    check(mod._card_dday_days("3일 후 마감") == 3, f"{name} 3일 후 마감")
    check(mod._card_dday_days("마감 임박") == 999, f"{name} 마감 임박")
    # 신청자수/모집인원 (전 파서)
    check(mod._extract_applicants_recruit("모집 5명 신청 30명") == (30, 5),
          f"{name} 모집/신청 쌍")
    check(mod._extract_applicants_recruit("신청 30명 모집 5명") == (30, 5),
          f"{name} 신청/모집 쌍")
    check(mod._extract_applicants_recruit("신청인원 30명 모집인원 5") == (30, 5),
          f"{name} 신청인원 라벨")
    check(mod._extract_applicants_recruit("신청 12/25 마감") == (None, None),
          f"{name} 날짜 신청자수 오인")
    # 마감 텍스트
    check(mod._is_closed_text("접수 종료"), f"{name} 접수 종료")
    check(mod._is_closed_text("모집 완료"), f"{name} 모집 완료")
    check(not mod._is_closed_text("모집 완료 후 선정 발표"),
          f"{name} 모집 완료 후")
    check(not mod._is_closed_text("마감 임박"), f"{name} 마감 임박 아님")
    # 링크 정규화 경계
    link = mod._normalize_payload_link(
        "https://www.example.com/cp?id=123&reference_id=9&utm_source=x&ref=y")
    check("reference_id=9" in link and "utm_" not in link
          and "ref=y" not in link, f"{name} 링크 정규화 {link}")


def test_status(name, mod):
    if not hasattr(mod, "status_of"):
        return
    cases = [
        ("맛집\n선정되지 않았습니다", "미선정"),
        ("맛집\n모집 진행중\n신청하기", "상태 확인불가"),
        ("맛집\n당첨자 발표 12/25", "상태 확인불가"),
        ("맛집\n예약 취소 불가", "상태 확인불가"),
        ("맛집\n예약 완료 후 방문", "상태 확인불가"),
        ("맛집\n체험 중지 안내", "상태 확인불가"),
        ("맛집\n선정", "선정(체험중)"),
        ("맛집\n신청완료", "신청중"),
    ]
    for text, want in cases:
        got = mod.status_of(text)
        check(got == want, f"{name} status {text!r} -> {got} != {want}")


def test_deadline(name, mod):
    if not hasattr(mod, "extract_dday_deadline"):
        return
    today_fn = getattr(mod, "kst_now", None) or getattr(mod, "get_kst_now")
    today = today_fn().date()
    check(mod.extract_dday_deadline("내일 마감")
          == (today + timedelta(days=1)).isoformat(), f"{name} 내일 마감일")
    check(mod.extract_dday_deadline("모레 마감")
          == (today + timedelta(days=2)).isoformat(), f"{name} 모레 마감일")
    for text, want in [
            ("리뷰 마감 체험 후 일주일 이내", "체험 후 일주일 이내"),
            ("리뷰 마감 선정 후 7일내", "선정 후 7일내"),
            ("후기 등록 체험 종료 후 7일 이내", "체험 종료 후 7일 이내"),
            ("리뷰 마감 상시", "상시"),
            ("리뷰 마감 선정 후 2주 이내", "선정 후 2주 이내")]:
        got = mod._relative_review_deadline(text)
        check(got == want, f"{name} 상대마감 {text!r} -> {got!r}")


def test_region(name, mod):
    if hasattr(mod, "region_kind"):
        check(mod.region_kind("부산 강서구 명지 맛집",
                              exclude_text="부산 강서구") == "지역밖",
              f"{name} 부산 강서")
        check(mod.region_kind("서울 강서구 화곡 맛집",
                              exclude_text="서울 강서구") == "포함",
              f"{name} 서울 강서")
        check(mod.region_kind("인천 부평 맛집 부산식 국밥",
                              exclude_text="인천 부평") == "포함",
              f"{name} 인천 부산식")
    elif hasattr(mod, "region_ok"):
        check(not mod.region_ok("부산 강서구 명지"), f"{name} 부산 강서")
        check(mod.region_ok("서울 강서구 화곡"), f"{name} 서울 강서")


def test_experience(name, mod):
    if name in ("cheheomin", "mrblog", "gangnam", "reviewnote",
                "cometoplay"):
        return
    cases = [
        ("체험시간 평일만 17:00~21:00", "평일 17:00~21:00"),
        ("체험시간 주말만 11:00~15:00", "주말 11:00~15:00"),
        ("체험시간 월요일~금요일 17:00~21:00", "월~금 17:00~21:00"),
        ("체험시간 월,수,금 17:00~21:00", "월,수,금 17:00~21:00"),
        ("체험시간 토·일 11:00~15:00", "토·일 11:00~15:00"),
        ("체험시간 주말 11시부터 15시까지", "주말 11:00~15:00"),
        ("체험시간 오후 5시부터 오후 9시까지", "17:00~21:00"),
        ("체험시간 평일 저녁 6시~9시", "평일 18:00~21:00"),
        ("체험 가능 시간 평일 18시 이후", "평일 18:00 이후"),
    ]
    for text, want in cases:
        got = mod.extract_experience_time(text)
        check(got == want, f"{name} 체험시간 {text!r} -> {got!r} != {want!r}")
    if name != "dinnerqueen":
        got = mod.extract_experience_time("체험시간 17:00~21:00 (주말 불가)")
        check(got == "17:00~21:00 (주말 불가)",
              f"{name} 주말 불가 보존 {got!r}")


def test_card(name, mod):
    if not hasattr(mod, "card_dict"):
        return
    try:
        c = mod.card_dict("https://example.com/1", "1",
                          "[인천 부평] 맛집\n신청 12/25 마감")
    except TypeError:
        return
    check(c.get("applicants") in (None, ""),
          f"{name} 카드 날짜 오인 {c.get('applicants')}")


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
const eq = (got, want, label) => { if (got !== want) bad.push(label + ':' + got + '!=' + want); };
// 경쟁률 340/10 34대1 -> 34
let col = {'신청자수':0,'모집인원':1,'경쟁률':2};
eq(ctx.parserCandidateRatio_(['','','340/10 34대1'], col).ratio, 34, 'ratio340');
eq(ctx.parserCandidateRatio_(['','','34.0:1'], col).ratio, 34, 'ratio34');
eq(ctx.parserCandidateRatio_(['','', '5/1'], col).ratio, 5, 'ratio5');
// 지역 토큰 동기화
eq(ctx.parserRegionKind_('부천 상동','').kind, '제외', 'bucheon-sangdong');
eq(ctx.parserRegionKind_('인천 주안','').kind, '제외', 'incheon-juan');
eq(ctx.parserRegionKind_('인천 검암','').kind, '포함', 'incheon-geomam');
eq(ctx.parserRegionKind_('부산 강서구','').kind, '지역밖', 'busan-gangseo');
eq(ctx.parserRegionKind_('서울 강서구','').kind, '포함', 'seoul-gangseo');
// 자리표시
eq(ctx.parserIsPlaceholder_('리뷰 마감 확인 불가'), true, 'placeholder1');
eq(ctx.parserIsPlaceholder_('선정 후 7일 이내'), false, 'placeholder2');
eq(ctx.parserIsPlaceholder_('상시등록'), false, 'placeholder3');
// 제공 금액
eq(ctx.parserOfferAmount_('3만5천원 식사권'), 35000, 'offer35');
eq(ctx.parserOfferAmount_('5천원 음료'), 5000, 'offer5');
eq(ctx.parserGimpoOfferOk_('5천원 음료 제공'), false, 'gimpo5');
// 선정되지 않음
eq(ctx.parserIsAppliedStatus_('선정되지 않음'), false, 'applied1');
eq(ctx.parserIsAppliedStatus_('선정(체험중)'), true, 'applied2');
// 18시 이후 시간 판정 (주말 불가 + 평일 18시 이후 = 적합, 17시 이후는 18시 전 구간 포함이라 부적합 아님 주의)
eq(ctx.parserTimeClass_('평일 18시 이후, 주말 불가','','').kind, '적합', 'time18');
eq(ctx.parserTimeClass_('평일 11:00~15:00, 주말 불가','','').kind, '부적합', 'time11');
// 링크 정규화 경계
const nl = ctx.parserNormalizeLink_('https://www.example.com/cp?id=1&reference_id=9&utm_source=x');
if (!nl.includes('reference_id=9') || nl.includes('utm_')) bad.push('normlink:' + nl);
if (bad.length) { console.error(bad.join(',')); process.exit(1); }
"""
    r = subprocess.run(["node", "-e", script, gs],
                       capture_output=True, text=True)
    check(r.returncode == 0,
          f"웹훅 JS 테스트 실패: {r.stderr.strip()[:400]}")


def main():
    for name in PARSERS:
        mod = load(name)
        test_common(name, mod)
        test_status(name, mod)
        test_deadline(name, mod)
        test_region(name, mod)
        test_experience(name, mod)
        test_card(name, mod)
    # 강남맛집 상태
    mod = load("gangnam")
    check(mod.status_of_applied("맛집 선정되지 않았습니다") == "미선정",
          "gangnam 선정되지")
    check(mod.status_of_applied("맛집 체험 중지") == "상태 확인불가",
          "gangnam 체험 중지")
    test_webhook_js()
    if failures:
        print(f"실패 {len(failures)}건")
        for f in failures:
            print("-", f)
        return 1
    print(f"밤새 전수 점검 합성 테스트 전부 통과 (파서 {len(PARSERS)}개)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
