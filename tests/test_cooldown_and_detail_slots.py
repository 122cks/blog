"""합성 테스트: 포블로그 403 쿨다운 게이트 + 리뷰노트 상세 슬롯 배분.

실행: python3 tests/test_cooldown_and_detail_slots.py
네트워크·시트 접속 없음(웹훅 조회·전송은 가짜 함수로 교체).
"""
import importlib.util
import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


rn = load("reviewnote_to_sheet")
fb = load("fourblog_to_sheet")


def test_detail_slot_budgets():
    assert rn.detail_slot_budgets(5) == (3, 2)
    assert rn.detail_slot_budgets(4) == (2, 2)
    assert rn.detail_slot_budgets(2) == (0, 2)
    assert rn.detail_slot_budgets(0) == (0, 0)


def test_applied_capped_at_3_candidate_gets_2():
    b = rn.DetailSlotBudget(5)
    allowed = []
    for cid in range(1, 7):  # 선정·신청 6건이 상세를 원함
        if b.allow("applied", cid):
            b.record_use("applied")
            allowed.append(cid)
    assert allowed == [1, 2, 3], allowed
    assert b.deferred_applied == [4, 5, 6], b.deferred_applied
    cand = []
    for cid in (101, 102, 103):
        if b.allow("candidate", cid):
            b.record_use("candidate")
            cand.append(cid)
    assert cand == [101, 102], cand  # 예약 2건 보장, 총 5건 불변
    assert b.used == 5 and b.applied_used == 3 and b.candidate_used == 2


def test_candidate_uses_leftover_when_applied_under_3():
    b = rn.DetailSlotBudget(5)
    assert b.allow("applied", 1)
    b.record_use("applied")
    cand = 0
    for cid in range(101, 110):
        if b.allow("candidate", cid):
            b.record_use("candidate")
            cand += 1
    assert cand == 4, cand  # 남은 슬롯 전부 후보
    assert b.used == 5


def test_cached_detail_uses_no_slot():
    b = rn.DetailSlotBudget(5)
    for cid in (1, 2, 3):
        assert b.allow("applied", cid)
        b.record_use("applied")
    assert b.allow("applied", 1, cached=True)
    assert b.used == 3 and b.deferred_applied == []


def test_cooldown_skip_rounds():
    assert fb.cooldown_skip_rounds(0) == 1
    assert fb.cooldown_skip_rounds(1) == 1
    assert fb.cooldown_skip_rounds(2) == 3
    assert fb.cooldown_skip_rounds(3) == 7
    assert fb.cooldown_skip_rounds(9) == 7


def test_parse_cooldown_decision():
    payload = {"metricChanges": ["FOURBLOG_COOLDOWN:skip:streak=2:skip=1/3"]}
    d = fb.parse_cooldown_decision(payload)
    assert d == {"action": "skip", "streak": 2,
                 "skipIndex": 1, "skipTotal": 3}, d
    d = fb.parse_cooldown_decision('{"cooldownDecision":'
                                   '{"action":"run","streak":1}}'
                                   " FOURBLOG_COOLDOWN:run:streak=1")
    assert d["action"] == "run" and d["streak"] == 1, d
    assert fb.parse_cooldown_decision({"ok": True}) is None
    assert fb.parse_cooldown_decision("") is None


def _gate_with(decision, force=False):
    sent = []
    orig_q, orig_s = fb.query_cooldown_decision, fb.send_webhook
    fb.query_cooldown_decision = lambda: decision
    fb.send_webhook = lambda *a, **k: sent.append(k)
    old = os.environ.get("FOURBLOG_FORCE_RUN")
    os.environ["FOURBLOG_FORCE_RUN"] = "1" if force else "0"
    try:
        result = fb.cooldown_gate()
    finally:
        fb.query_cooldown_decision, fb.send_webhook = orig_q, orig_s
        if old is None:
            os.environ.pop("FOURBLOG_FORCE_RUN", None)
        else:
            os.environ["FOURBLOG_FORCE_RUN"] = old
    return result, sent


def test_gate_skip_records_without_access():
    result, sent = _gate_with({"action": "skip", "streak": 2,
                               "skipIndex": 1, "skipTotal": 3})
    assert result is True
    assert len(sent) == 1 and sent[0]["status"] == "cooldown_skip"
    assert "제외 검토 대상" in sent[0]["reason"]
    assert "접속 없음" in sent[0]["reason"]
    assert sent[0]["counts"]["cooldownStreak"] == 2
    assert sent[0]["counts"]["detailCalls"] == 0


def test_gate_run_after_cooldown_and_reason_suffix():
    result, sent = _gate_with({"action": "run", "streak": 2,
                               "skipIndex": 0, "skipTotal": 3})
    assert result is False and sent == []
    assert fb.COOLDOWN_STREAK == 2
    fb.STOP_KIND, fb.STOP_REASON = "restricted", "지역 목록 HTTP 403 본문분류=일반오류페이지"
    payload = fb.parse_status_payload()
    # 이번 확인도 403이면 연속 3회 -> 7회차 스킵 후 1회 확인.
    assert "연속 징조 3회" in payload["reason"], payload
    assert "제외 검토 대상" in payload["reason"]
    assert "7회차 쿨다운 스킵" in payload["reason"]
    fb.STOP_KIND, fb.STOP_REASON = "", ""


def test_gate_first_diag_reason_suffix():
    result, _ = _gate_with({"action": "run", "streak": 0,
                            "skipIndex": 0, "skipTotal": 0})
    assert result is False
    fb.STOP_KIND, fb.STOP_REASON = "restricted", "지역 목록 HTTP 403 본문분류=챌린지"
    payload = fb.parse_status_payload()
    assert "연속 징조 1회" in payload["reason"], payload
    assert "다음 1회차 쿨다운 스킵" in payload["reason"]
    assert "제외 검토" not in payload["reason"]
    fb.STOP_KIND, fb.STOP_REASON = "", ""


def test_gate_no_decision_and_forced_run():
    result, sent = _gate_with(None)  # 웹훅 미반영: 1회 확인으로 진행
    assert result is False and sent == []
    fb.STOP_KIND, fb.STOP_REASON = "restricted", "지역 목록 HTTP 403 본문분류=챌린지"
    payload = fb.parse_status_payload()
    assert "쿨다운 상태 미확인" in payload["reason"], payload
    assert "연속 징조" not in payload["reason"]
    fb.STOP_KIND, fb.STOP_REASON = "", ""
    called = []
    orig_q = fb.query_cooldown_decision
    fb.query_cooldown_decision = lambda: called.append(1)
    try:
        result, sent = _gate_with({"action": "skip", "streak": 1,
                                   "skipIndex": 1, "skipTotal": 1},
                                  force=True)
    finally:
        fb.query_cooldown_decision = orig_q
    assert result is False and sent == []  # 강제 실행은 쿨다운 우회


if __name__ == "__main__":
    tests = [(k, v) for k, v in sorted(globals().items())
             if k.startswith("test_")]
    for name, fn in tests:
        fn()
        print(f"PASS {name}")
    print(f"{len(tests)} tests passed")
