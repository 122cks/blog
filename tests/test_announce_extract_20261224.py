#!/usr/bin/env python3
"""2026-12-24 결산 개선 2 후속: 체험인·디너의여왕 발표일 추출 보완.

진단(announce-date-diagnosis-20261224) 적용분(웹훅 게이트·슬롯 예약·
선정일/당첨자 라벨) 뒤에도 남아 있던 추출 실패 경로 검증:
- 신청 카드·신청 상세 보완이 후보 상세보다 좁은 라벨/JSON 힌트를 써서
  '선정일' 문구·announcement/selecteddate 키를 놓치던 불일치
- 상세 상한으로 못 연 후보는 카드 텍스트/목록 JSON에 발표일이 있어도
  신청·리뷰 마감과 달리 카드 폴백이 없던 경로
- 라벨 변형(선정 예정일·당첨일·선정 공지일/안내일)과 라벨-날짜 사이
  빈 줄, JSON 값 형식(YYYYMMDD·연도 없는 M/D)
접속 횟수·상한·간격 변경 없음(추가 요청 0).
실행: python3 tests/test_announce_extract_20261224.py
"""
import importlib.util
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAIL = []


def load(name):
    spec = importlib.util.spec_from_file_location(
        name, os.path.join(ROOT, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def check(cond, label):
    print(("PASS " if cond else "FAIL ") + label)
    if not cond:
        FAIL.append(label)


for name in ("cheheomin_to_sheet", "dinnerqueen_to_sheet"):
    m = load(name)
    kw = m._ANNOUNCE_KEYWORDS
    cases = [
        ("선정일 2026-12-28", "2026-12-28"),
        ("당첨자 발표 12/28", "12/28"),
        ("선정자 발표일\n2026-12-28", "2026-12-28"),
        ("발표일\n\n2026-12-28", "2026-12-28"),  # 빈 줄 낀 표 구조
        ("선정 예정일 2026-12-28", "2026-12-28"),
        ("당첨일 2026-12-28", "2026-12-28"),
        ("선정 공지일 2026-12-28", "2026-12-28"),
        ("결과 안내일 2026-12-28", "2026-12-28"),
        ("발표 예정일 2026-12-28", "2026-12-28"),
        # 발표일 뒤 체험기간이 붙어도 끝 날짜를 집지 않는다
        ("발표 12.28 체험기간 12.29~01.05", "12/28"),
        ("선정일 12.28 리뷰 마감 01.05", "12/28"),
        # 발표 문구가 없으면 만들지 않는다
        ("체험기간 12.29~01.05 리뷰 마감 01.05", ""),
        # '선정 안내' 뒤 체험 마감 날짜를 발표일로 오인하지 않는다
        ("선정 안내 후 12/28까지 체험 가능합니다", ""),
    ]
    for text, want in cases:
        got = m.extract_deadline(text, kw)
        check(got == want, f"{name} extract {text!r} -> {got!r} (want {want!r})")
    # 신청/리뷰 마감 추출 회귀 없음
    check(m.extract_deadline("신청 마감 2026-12-28", ["신청 마감", "마감"])
          == "2026-12-28", f"{name} apply deadline regression")
    check(m.extract_deadline("모집기간 12.20~12.28", ["신청 마감", "모집 마감", "마감"])
          == "12/28", f"{name} apply period last-date regression")
    check(m.extract_deadline("리뷰 마감 2027-01-05", ["리뷰 마감", "후기 마감"])
          == "2027-01-05", f"{name} review deadline regression")

che = load("cheheomin_to_sheet")
hints = che._ANNOUNCE_JSON_HINTS
json_cases = [
    ({"announcementDate": "2026-12-28"}, "2026-12-28"),
    ({"selectedDate": "2026-12-28"}, "2026-12-28"),
    ({"selectedAt": "2026-12-28T00:00:00"}, "2026-12-28"),
    ({"announceDate": "20261228"}, "2026-12-28"),
    ({"announceDate": "12/28"}, "12/28"),
    ({"발표일": "2026-12-28"}, "2026-12-28"),
    ({"data": {"selectionAnnouncementDate": "2026-12-28"}}, "2026-12-28"),
    # 존재하지 않는 날짜는 버리고 다음 후보 키를 본다
    ({"announceDate": "2026-02-30", "resultDate": "2026-12-28"},
     "2026-12-28"),
    # 힌트 없는 키의 날짜는 발표일로 만들지 않는다
    ({"applyEndDate": "2026-12-28"}, ""),
]
for obj, want in json_cases:
    got = che.extract_json_deadline(obj, hints)
    check(got == want, f"cheheomin json {obj} -> {got!r} (want {want!r})")

# 디너의여왕 상세 enrich: 새 라벨 + 빈칸 사유 구분
din = load("dinnerqueen_to_sheet")
card = {"offer": "", "text": "", "name": "테스트"}
din.enrich_card_from_detail(
    card, "테스트 업체\n선정 예정일 2026-12-28\n체험기간 12.29~01.05")
check(card.get("announce_at") == "2026-12-28",
      f"dinner enrich announce {card.get('announce_at')!r}")
card2 = {"offer": "", "text": "", "name": "테스트"}
din.enrich_card_from_detail(card2, "테스트 업체\n선정 예정일 미정")
check("추출 실패" in card2.get("announce_missing_reason", ""),
      f"dinner missing reason {card2.get('announce_missing_reason')!r}")

print(f"\n{len(FAIL)} failures")
sys.exit(1 if FAIL else 0)
