#!/usr/bin/env python3
"""공통 구조 점검(2026-12-24) 합성 테스트.

- 상태 표식: 신청자수·선정 발표일·마감완료·캠페인 진행중 같은 카드
  부속 문구를 신청중/선정/등록완료로 오판하지 않는다(전 파서).
- 명시 표식([신청중]·상태:·선정대기·신청완료)은 그대로 인정한다.
- payload 중복: ID만 있는 행과 링크만 있는 같은 캠페인 행을 합치고,
  채널/대상시트가 다르면 합치지 않으며, ID가 다르면 합치지 않는다.
실행: python3 tests/test_common_status_dedupe.py
"""
import importlib.util
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PARSERS = [
    "assaview", "cheheomin", "chuble", "cometoplay", "dinnerqueen",
    "fourblog", "gaboja", "gangnam", "modootogether", "mrblog",
    "odiya", "openreview", "popomon", "reviewnote", "reviewplace",
    "reviewus", "ringble", "seoulouba", "storyn", "weu",
]
UNKNOWN = "상태 확인불가"
ACCESSORY = [
    "업체명\n30명 신청중 / 10명 모집",
    "업체명\n선정 발표일 2026-12-28",
    "업체명\n신청 마감완료",
    "업체명\n캠페인 진행중",
    "업체명\n체험 완료 후 리뷰",
    "업체명\n오늘 마감\n신청 30명 / 모집 10명",
    "업체명\n이미지 등록완료",
]
EXPLICIT = [
    ("업체명\n[신청중]", "신청중"),
    ("업체명\n상태: 신청중", "신청중"),
    ("업체명\n선정대기", "신청중"),
    ("업체명\n신청완료", "신청중"),
    ("업체명\n[선정]", "선정(체험중)"),
    ("업체명\n[미선정]", "미선정"),
]


def load(name):
    path = os.path.join(ROOT, name + "_to_sheet.py")
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main():
    failures = []
    for name in PARSERS:
        mod = load(name)
        fn = (getattr(mod, "status_of", None)
              or getattr(mod, "status_of_applied", None))
        if name == "dinnerqueen":
            fn = mod.applied_status
        if fn is not None:
            for text in ACCESSORY:
                got = fn(text)
                # 디너의여왕은 발표일 표기를 플랫폼 근거로 신청중 처리
                # (기존 확정 동작)하므로 발표일 케이스만 예외로 둔다.
                if name == "dinnerqueen" and "발표일" in text:
                    continue
                if got != UNKNOWN:
                    failures.append(f"{name} 부속문구 오판 {text!r} -> {got}")
            for text, want in EXPLICIT:
                got = fn(text)
                if got != want:
                    failures.append(f"{name} 명시표식 {text!r} -> {got} != {want}")
        # dedupe: ID-only + link-only same campaign merge
        items = [
            {"platform": "P", "campaignId": "12345", "link": "",
             "storeName": "업체", "status": "신청중", "benefit": ""},
            {"platform": "P", "campaignId": "",
             "link": "http://www.example.com/campaign/12345/?utm_source=x",
             "storeName": "업체", "status": "선정(체험중)",
             "benefit": "제공"},
            {"platform": "P", "campaignId": "99999",
             "link": "https://example.com/campaign/99999",
             "storeName": "업체", "status": "신청중"},
            {"platform": "P", "campaignId": "12345", "link": "",
             "storeName": "업체", "status": "신청중",
             "targetSheet": "릴스 체험단"},
        ]
        out = mod._dedupe_payload_items([dict(x) for x in items])
        if len(out) != 3:
            failures.append(f"{name} dedupe 건수 {len(out)} != 3")
        elif out[0].get("status") != "선정(체험중)" \
                or out[0].get("benefit") != "제공":
            failures.append(f"{name} dedupe 병합 실패 {out[0]}")
    if failures:
        print("FAIL")
        for f in failures:
            print(" -", f)
        return 1
    print(f"OK: {len(PARSERS)}개 파서 상태 표식·dedupe 합성 테스트 통과")
    return 0


if __name__ == "__main__":
    sys.exit(main())
