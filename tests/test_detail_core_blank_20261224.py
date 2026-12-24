#!/usr/bin/env python3
"""2026-12-24 결산 개선 1번 합성 테스트.

활성 후보 116건 중 리뷰 마감 미충전 57건(49.1%)·체험시간 미충전
41건(35.3%)이라, 상세 배분에서 본 리스트 상위 후보의 리뷰 마감·
체험시간 빈칸을 더 우선하게 한 변경을 검증한다.

- 공통 _main_detail_priority(19개 파서): 핵심 빈칸 수(체험시간+
  리뷰마감) 티어, 가중치 각 5, 자리표시 빈칸 판정, 카드 텍스트에
  이미 있는 리뷰 마감은 빈칸으로 세지 않음, 본 후보·마감 임박
  (dday<=2) 기존 티어 유지.
- 미블 _candidate_detail_sort_key, 놀러와 sort_key(메인 안 로컬 함수라
  AST로 꺼내 실행), 강남 build_shortlist 정렬.
- 상세 상한(8건, 강남·리뷰노트·오픈리뷰 5건)과 리뷰노트 후보 슬롯
  예약(총 5건 중 후보 2건) 불변.
플랫폼 접속 없음. 실행: python3 tests/test_detail_core_blank_20261224.py
"""
import ast
import importlib.util
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PARSERS = [
    "assaview", "cheheomin", "chuble", "cometoplay", "dinnerqueen",
    "fourblog", "gaboja", "gangnam", "modootogether", "mrblog",
    "odiya", "openreview", "popomon", "reviewnote", "reviewplace",
    "reviewus", "ringble", "seoulouba", "storyn", "weu",
]
CAPS = {"gangnam": 5, "openreview": 5, "reviewnote": 5}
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


def cand(cid, **kw):
    c = {
        "campaignId": cid,
        "cand_status": "후보",
        "status": "후보",
        "applicants": 100,
        "recruit": 10,
        "experience_time": "평일 17:00~21:00",
        "possibleTime": "평일 17:00~21:00",
        "review_end": "2027-01-10",
        "reviewEndAt": "2027-01-10",
        "offer": "3만원 식사권",
        "benefit": "3만원 식사권",
        "apply_end": "2026-12-30",
        "applyEndAt": "2026-12-30",
        "businessGuide": "가이드",
        "text": "맛집 D-10",
        "cardText": "맛집 D-10",
        "dday": "D-10",
    }
    c.update(kw)
    return c


def test_priority(name, mod):
    pri = mod._main_detail_priority

    def order(*cs):
        return [c["campaignId"] for c in sorted(cs, key=pri)]

    # 핵심 빈칸 1개(리뷰마감만, 경쟁률 5:1)가 핵심 빈칸 0개인데
    # 제공·신청마감 빈칸(옛 점수 4)인 경쟁률 10:1 후보보다 먼저다.
    core1 = cand("core1", applicants=50, review_end="", reviewEndAt="")
    core0 = cand("core0", offer="", benefit="",
                 apply_end="", applyEndAt="")
    check(order(core0, core1) == ["core1", "core0"],
          f"{name} 리뷰마감 빈칸이 제공·신청마감 빈칸보다 우선")

    # 체험시간 빈칸만 있어도 마찬가지다.
    time1 = cand("time1", applicants=50,
                 experience_time="", possibleTime="")
    check(order(core0, time1) == ["time1", "core0"],
          f"{name} 체험시간 빈칸이 제공·신청마감 빈칸보다 우선")

    # 핵심 빈칸 2개가 1개보다 먼저다(경쟁률이 낮아도).
    core2 = cand("core2", applicants=50, review_end="", reviewEndAt="",
                 experience_time="", possibleTime="")
    rich1 = cand("rich1", applicants=900, review_end="", reviewEndAt="")
    check(order(rich1, core2) == ["core2", "rich1"],
          f"{name} 핵심 빈칸 2개가 1개보다 우선")

    # 자리표시 값도 빈칸으로 센다.
    placeholder = cand("ph", applicants=50,
                       experience_time="미표시(상세에 없음)",
                       possibleTime="미표시(상세에 없음)",
                       review_end="확인 불가", reviewEndAt="확인 불가")
    check(order(core0, placeholder) == ["ph", "core0"],
          f"{name} 자리표시 체험시간·리뷰마감 빈칸 판정")

    # 상대 표기 리뷰 마감은 채워진 값이다.
    relative = cand("rel", review_end="선정 후 7일 이내",
                    reviewEndAt="선정 후 7일 이내")
    check(order(relative, core1) == ["core1", "rel"],
          f"{name} 상대 표기 리뷰 마감은 빈칸 아님")

    # 카드 텍스트에 리뷰 마감이 이미 있으면 필드가 비어도 빈칸이
    # 아니다(상세 없이 카드 폴백으로 채워짐). 리뷰노트는 후보
    # payload에 카드 텍스트가 없어 이 케이스를 건너뛴다.
    if name != "reviewnote":
        in_card = cand("incard", review_end="", reviewEndAt="",
                       text="맛집 리뷰 마감 2027-01-10 D-10",
                       cardText="맛집 리뷰 마감 2027-01-10 D-10")
        check(order(in_card, core1) == ["core1", "incard"],
              f"{name} 카드에 있는 리뷰 마감은 빈칸 아님")

    # 본 후보 티어가 핵심 빈칸보다 앞이다(추천 후보가 슬롯을 먼저
    # 가져가지 않는다).
    non_main = cand("nonmain", applicants=900,
                    cand_status="추천(플랫폼별 최소 1건)",
                    status="추천(플랫폼별 최소 1건)",
                    review_end="", reviewEndAt="",
                    experience_time="", possibleTime="")
    check(order(non_main, core0) == ["core0", "nonmain"],
          f"{name} 본 후보가 추천 핵심 빈칸보다 우선")

    # 마감 임박(dday<=2) 티어는 기존대로 핵심 빈칸보다 앞이다.
    urgent = cand("urgent", text="맛집 D-1", cardText="맛집 D-1",
                  dday="D-1")
    check(order(core2, urgent) == ["urgent", "core2"],
          f"{name} 마감 임박 티어 유지")

    # 같은 핵심 빈칸 수 안에서는 빈칸 점수, 그다음 경쟁률 순이다.
    more_blank = cand("more", applicants=50, review_end="",
                      reviewEndAt="", offer="", benefit="")
    check(order(rich1, more_blank) == ["more", "rich1"],
          f"{name} 같은 핵심 빈칸이면 빈칸 점수 우선")


def test_mrblog(mod):
    def card(cid, text, applicants, offer="3만원 식사권"):
        return {"campaignId": cid, "text": text, "dday": "",
                "applicants": applicants, "recruit": 10, "offer": offer}

    core2 = card("core2", "맛집 D-10", 50)
    core0 = card("core0",
                 "체험시간 평일 17:00~21:00 리뷰 마감 2027-01-10 D-10",
                 900, offer="")
    urgent = card("urgent",
                  "체험시간 평일 17:00~21:00 리뷰 마감 2027-01-10 D-1",
                  900, offer="")
    ordered = [c["campaignId"] for c in sorted(
        [core0, core2], key=mod._candidate_detail_sort_key)]
    check(ordered == ["core2", "core0"],
          f"mrblog 핵심 빈칸 2개가 경쟁률 높은 핵심 빈칸 0개보다 우선 {ordered}")
    ordered = [c["campaignId"] for c in sorted(
        [core2, urgent], key=mod._candidate_detail_sort_key)]
    check(ordered == ["urgent", "core2"],
          f"mrblog 마감 임박 티어 유지 {ordered}")


def test_cometoplay(mod):
    # sort_key는 main() 안 로컬 함수라 AST로 꺼내 그대로 실행한다.
    src = open(os.path.join(ROOT, "cometoplay_to_sheet.py"),
               encoding="utf-8").read()
    tree = ast.parse(src)
    fn = None
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "sort_key":
            fn = node
    check(fn is not None, "cometoplay sort_key 존재")
    if fn is None:
        return
    code = compile(ast.Module(body=[fn], type_ignores=[]),
                   "cometoplay_sort_key", "exec")
    ns = {"re": re, "_card_dday_days": mod._card_dday_days}
    exec(code, ns)
    sort_key = ns["sort_key"]

    def card(cid, text, applicants, review_end="", offer="3만원 식사권",
             apply_end="2026-12-30"):
        return {"campaignId": cid, "text": text, "applicants": applicants,
                "recruit": 10, "review_end": review_end, "offer": offer,
                "apply_end": apply_end}

    core2 = card("core2", "맛집 D-10", 50)
    core0 = card("core0", "맛집 체험 가능 시간 평일 17:00~21:00 D-10",
                 900, review_end="2027-01-10", offer="", apply_end="")
    urgent = card("urgent", "맛집 체험 가능 시간 평일 17:00~21:00 D-2",
                  900, review_end="2027-01-10", offer="", apply_end="")
    ordered = [c["campaignId"] for c in sorted([core0, core2],
                                               key=sort_key)]
    check(ordered == ["core2", "core0"],
          f"cometoplay 핵심 빈칸 2개 우선 {ordered}")
    ordered = [c["campaignId"] for c in sorted([core2, urgent],
                                               key=sort_key)]
    check(ordered == ["urgent", "core2"],
          f"cometoplay 마감 임박(<=3일) 티어 유지 {ordered}")
    # 신청내역 빈칸 슬롯 예약 코드는 그대로다.
    check("candidate_detail_cap = MAX_DETAIL_CALLS - min(" in src,
          "cometoplay 신청내역 슬롯 예약 유지")


def test_gangnam(mod):
    items = {
        "a": {"campaignId": "a", "searchRegion": "인천",
              "cardText": "[인천 부평] 맛집A\n신청 900명 / 모집 10명\n"
                          "체험 가능 시간 평일 17:00~21:00\n"
                          "리뷰 마감 2027-01-10"},
        "b": {"campaignId": "b", "searchRegion": "인천",
              "cardText": "[인천 부평] 맛집B\n신청 50명 / 모집 10명"},
        "c": {"campaignId": "c",
              "cardText": "[인천 부평] 맛집C\n신청 500명 / 모집 10명"},
    }
    shortlist, excluded = mod.build_shortlist(items, set())
    ids = [e[3]["campaignId"] for e in shortlist]
    check(ids == ["b", "a", "c"],
          f"gangnam 지역검색 티어 안에서 핵심 빈칸 우선 {ids}")
    check(excluded == 0, "gangnam 제외 건수")


def test_reservations_and_caps(mods):
    for name, mod in mods.items():
        cap = getattr(mod, "MAX_DETAIL_CALLS", None)
        if cap is None:
            cap = getattr(mod, "DEFAULT_MAX_DETAIL_CALLS", None)
        check(cap == CAPS.get(name, 8),
              f"{name} 상세 상한 불변 {cap}")
    # 리뷰노트 후보 슬롯 예약: 총 5건, 선정·신청 3건 + 후보 2건.
    budget = mods["reviewnote"].DetailSlotBudget(5)
    check(budget.applied_budget == 3 and budget.candidate_reserved == 2,
          "reviewnote 후보 슬롯 예약 2건 유지")
    for i in range(3):
        check(budget.allow("applied", f"a{i}"),
              f"reviewnote 선정·신청 슬롯 {i}")
        budget.record_use("applied")
    check(not budget.allow("applied", "a3"),
          "reviewnote 선정·신청이 후보 예약 슬롯을 가져가지 않음")
    check(budget.allow("candidate", "c0"), "reviewnote 후보 예약 슬롯 사용")
    # 체험인·디너 신청중 발표일 빈 행 슬롯 예약 코드 유지.
    for name in ("cheheomin", "dinnerqueen"):
        src = open(os.path.join(ROOT, name + "_to_sheet.py"),
                   encoding="utf-8").read()
        check("_announce_reserve = 1 if any(" in src,
              f"{name} 발표일 빈 행 슬롯 예약 유지")


def main():
    mods = {}
    for name in PARSERS:
        mod = load(name)
        mods[name] = mod
        if name != "cometoplay":
            test_priority(name, mod)
    test_mrblog(mods["mrblog"])
    test_cometoplay(mods["cometoplay"])
    test_gangnam(mods["gangnam"])
    test_reservations_and_caps(mods)
    if failures:
        print(f"실패 {len(failures)}건")
        for f in failures:
            print(" -", f)
        raise SystemExit(1)
    print("test_detail_core_blank_20261224 통과 "
          f"(파서 {len(PARSERS)}개, 핵심 빈칸 티어·가중치·예약·상한)")


if __name__ == "__main__":
    main()
