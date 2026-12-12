"""Exercise the isolated 724 opt-in API on the original native timed fixtures."""
from dataclasses import replace
import json
import os
from pathlib import Path
import threading

import pytest

from helpers import index
from soulrun import SoulRunError, host
from test_original_preindex_pause import interrupt
from test_timed_confirmation_retry import MENU, open_wait, retired_gate, timed_run as timed_run_fixture

timed_run = timed_run_fixture


@pytest.fixture(autouse=True)
def raw_receipt_directory(tmp_path, monkeypatch):
    if "AISOP724_RECEIPTS" not in os.environ:
        monkeypatch.setenv("AISOP724_RECEIPTS", str(tmp_path))


class ObservableOwnerLock:
    def __init__(self, native, clock):
        self.native = native
        self.clock = clock
        self.waiting = threading.Event()
        self.events = []

    def __enter__(self):
        waiting_reply = threading.current_thread().name == "reply-before-lock"
        if waiting_reply:
            self.events.append(["contended", str(self.clock[0])])
            self.waiting.set()
        self.native.acquire()
        if waiting_reply:
            self.events.append(["acquired", str(self.clock[0])])
        return self

    def __exit__(self, *_):
        self.native.release()


def start_case(timed_run, retry=False):
    session, cache, clock, timers = timed_run(ordered_ingress=True, attempts=2 if retry else None)
    question = open_wait(session, 1)
    clock[0] = 2**80 + 701
    early = session.answer_gate(question, "1")
    assert early["errors"][0]["code"] == "CONFIRM_NOT_READY"
    ready = session.mark_confirmation_ready(question)
    assert ready["status"] == "DELIVERED"
    deadline = int(ready["deadline_ns"])
    return session, cache, clock, timers, question, deadline


def original_gate(cache, question):
    return cache / f"_gate.{question}.json"


def measure(name, data):
    receipt = Path(os.environ["AISOP724_RECEIPTS"]) / f"{name}.json"
    with receipt.open("x", encoding="utf-8", newline="\n") as out:
        out.write(json.dumps(data, indent=2) + "\n")


def decision_rows(cache, question):
    ledger = host.engine("lib.engine_core").verify_evidence_ledger(cache)["events"]
    return [row for row in ledger if row["kind"] == "gate_answer" and row.get("question_id") == question]


@pytest.mark.parametrize("interleave", ["answer", "timer", "owner-cancel", "owner-close", "ready-again"])
def test_preserve_admitted_reply_under_late_lock(timed_run, interleave):
    session, cache, clock, timers, question, deadline = start_case(timed_run)
    clock[0] = deadline - 2
    invalid = session.answer_gate(question, "None of the choices")
    assert invalid["errors"][0]["code"] == "CONFIRM_CHOICE_INVALID"
    initial = original_gate(cache, question).read_bytes()
    lock = session._lock
    observed = ObservableOwnerLock(lock, clock)
    session._lock = observed
    responses = []
    errors = []

    def reply():
        try:
            responses.append(session.answer_gate(question, "1"))
        except Exception as error:
            errors.append(repr(error))

    with lock:
        clock[0] = deadline - 1
        worker = threading.Thread(target=reply, name="reply-before-lock")
        worker.start()
        assert observed.waiting.wait(5) and worker.is_alive()
        assert original_gate(cache, question).read_bytes() == initial
        # Duplicates have no slot and cannot wait behind the original holder.
        duplicate = session.answer_gate(question, "Cancel")
        assert duplicate["errors"][0]["code"] == "CONFIRM_REPLY_PENDING"
        assert session._pending_answer.proof.received_ns == deadline - 1
        clock[0] = deadline + 7
        competing = None
        if interleave == "timer":
            timers[0].expire()
        elif interleave == "owner-cancel":
            competing = session.end_confirmation(question, reason="cancelled")
            assert competing["status"] == "ANSWERED"
        elif interleave == "owner-close":
            competing = session.close()
            assert competing["status"] == "TERMINATED"
        elif interleave == "ready-again":
            competing = session.mark_confirmation_ready(question)
            assert competing["status"] == "ANSWERED"
    worker.join(5)
    assert not worker.is_alive() and not errors and len(responses) == 1
    assert responses[0]["status"] == "ANSWERED"
    gate_raw = original_gate(cache, question).read_bytes()
    gate = json.loads(gate_raw)
    window = gate["confirmation_window"]
    assert int(window["decision_ns"]) == deadline - 1
    assert window["selection_binding"]["value"] == "Accept this record"
    assert len(decision_rows(cache, question)) == 1
    assert not timers[0].is_alive()
    stale = session.answer_gate(question, "Cancel")
    assert stale["status"] == "REJECTED"
    assert original_gate(cache, question).read_bytes() == gate_raw
    measure(f"delayed-{interleave}", {"deadline":str(deadline),"events":observed.events,"gate":gate,
             "duplicate":duplicate,"result":responses[0],"stale":stale,"competing":competing,"synthetic":True})


@pytest.mark.parametrize("offset", [0, 1, 7])
def test_late_and_equal_never_authorize(timed_run, offset):
    session, cache, clock, timers, question, deadline = start_case(timed_run)
    clock[0] = deadline + offset
    result = session.answer_gate(question, "1")
    assert result["status"] == "CONFIRM_TIMEOUT" and result["reason"] == "expired"
    gate = json.loads(retired_gate(cache, question, reason="expired").read_bytes())
    assert len(decision_rows(cache, question)) == 0
    assert gate["answered_at"] is None and not timers[0].is_alive()
    measure(f"boundary-{offset}", {"offset":offset,"result":result,"gate":gate,"synthetic":True})


def test_forged_and_consumed_event_not_a_native_capability(timed_run):
    session, cache, clock, timers, question, deadline = start_case(timed_run)
    clock[0] = deadline - 1
    disposition, answer = session._offer_arrival(question, "1")
    assert disposition == "ADMITTED"
    core = host.engine("lib.engine_core")
    forged = replace(answer.proof, received_ns=deadline - 2)
    before = original_gate(cache, question).read_bytes()
    with pytest.raises(SoulRunError, match="CONFIRM_CLOCK_CAPABILITY_ERROR"):
        session._call(core._answer_admitted_confirmation, forged)
    assert original_gate(cache, question).read_bytes() == before
    with pytest.raises(TypeError):
        core.answer_gate(cache, question, "1", answer_ns=deadline - 2)
    with pytest.raises(SoulRunError, match="CONFIRM_CLOCK_CAPABILITY_ERROR"):
        # A genuine same-process event cannot be used outside its adapter context.
        with session._translate():
            core._answer_admitted_confirmation(cache, answer.proof)
    timers[0].expire()
    assert answer.result["status"] == "ANSWERED"
    with pytest.raises(SoulRunError, match="CONFIRM_CLOCK_CAPABILITY_ERROR"):
        session._call(core._answer_admitted_confirmation, answer.proof)
    assert len(decision_rows(cache, question)) == 1
    measure("forged-consumed", {"result":answer.result,"rejected_forgery":True,
                                "rejected_submitter_timestamp":True,"rejected_replay":True,"synthetic":True})


def test_wrong_visits_and_wrong_menu_cannot_consume(timed_run):
    session, cache, clock, timers, question, deadline = start_case(timed_run, retry=True)
    clock[0] = deadline
    first = session.answer_gate(question, "1")
    assert first["next"]["node"] == "Confirm"
    old_path = retired_gate(cache, question, reason="expired")
    old_bytes = old_path.read_bytes()
    wait = session.serve()
    fresh = wait["resume"]["source"]
    assert fresh != question and wait["node"]["position"]["visit"] == 2
    with pytest.raises(SoulRunError, match="GATE_MISMATCH"):
        session.answer_gate(question, "1")
    early = session.answer_gate(fresh, "1")
    assert early["errors"][0]["code"] == "CONFIRM_NOT_READY"
    new_deadline = int(session.mark_confirmation_ready(fresh)["deadline_ns"])
    clock[0] = new_deadline - 1
    disposition, answer = session._offer_arrival(fresh, "1")
    assert disposition == "ADMITTED"
    fresh_path = original_gate(cache, fresh)
    landed = json.loads(fresh_path.read_bytes())
    landed["options"][0]["label"] = "Changed after admission"
    fresh_path.write_text(json.dumps(landed),encoding="utf-8")
    timers[1].expire()
    assert answer.result["status"] == "REJECTED"
    assert answer.result["errors"][0]["code"] == "CONFIRM_OCCURRENCE_MISMATCH"
    assert not decision_rows(cache, fresh) and not decision_rows(cache, question)
    assert old_path.read_bytes() == old_bytes
    assert index(cache)["run_state"] == "FAILED"
    measure("stale-and-changed-menu", {"first":first,"fresh_answer":answer.result,"old_unchanged":True,
                                       "changed_menu_bound":False,"synthetic":True})


def test_raw_shutdown_boundary_still_independent(timed_run):
    session, cache, clock, timers, question, deadline = start_case(timed_run)
    core = host.engine("lib.engine_core")
    clock[0] = deadline - 2
    disposition, answer = session._offer_arrival(question, "1")
    assert disposition == "ADMITTED"
    clock[0] = deadline - 1
    stop = core.terminate_run(cache, kind="fatal", by="host", reason="Synthetic external stop")
    retired = retired_gate(cache, question, reason="host_ended")
    raw = retired.read_bytes()
    timers[0].expire()
    assert answer.result["status"] == "REJECTED"
    assert not decision_rows(cache, question) and retired.read_bytes() == raw
    measure("raw-stop-unowned", {"stop":stop,"later_admitted":answer.result,"synthetic":True,
                                 "raw_stop_gap_kept":True})

def test_timer_on_independent_thread_drains_before_reply_returns(timed_run):
    session, cache, clock, timers, question, deadline = start_case(timed_run)
    clock[0] = deadline - 3
    timers[0].expire()
    assert not timers[0].is_alive() and len(timers) == 2 and timers[1].is_alive()
    reached = threading.Event()
    resume = threading.Event()
    native_lock = session._lock
    events = []

    class HoldAnswerBeforeLock:
        def __enter__(self):
            if threading.current_thread().name == "reply-before-lock" and not reached.is_set():
                reached.set()
                assert resume.wait(5)
            native_lock.acquire()
            return self

        def __exit__(self, *_):
            native_lock.release()

    session._lock = HoldAnswerBeforeLock()
    clock[0] = deadline - 1
    answer = threading.Thread(target=lambda: events.append(session.answer_gate(question, "1")), name="reply-before-lock")
    answer.start()
    try:
        assert reached.wait(5)
        assert session._pending_answer.proof.received_ns == deadline-1
        clock[0] = deadline + 7
        timer = threading.Thread(target=timers[1].expire, name="independent-native-timer")
        timer.start()
        timer.join(5)
        assert not timer.is_alive() and not events and answer.is_alive()
        gate = json.loads(original_gate(cache, question).read_bytes())
        assert int(gate["confirmation_window"]["decision_ns"]) == deadline-1
    finally:
        resume.set()
        answer.join(5)
    assert not answer.is_alive() and len(events) == 1 and events[0]["status"] == "ANSWERED"
    assert len(decision_rows(cache, question)) == 1
    assert all(not timer.is_alive() for timer in timers)
    measure("independent-timer", {"early_rearmed":True,"settled_before_reply_returns":True,
                                  "decision_ns":gate["confirmation_window"]["decision_ns"],
                                  "deadline_ns":str(deadline),"result":events[0],"synthetic":True})


def test_clock_loss_fences_later_candidate(timed_run):
    session, cache, clock, timers, question, deadline = start_case(timed_run)
    clock[0] = deadline - 125_000_000 - 1
    lost = session.answer_gate(question, "1")
    assert lost["status"] == "CONFIRM_TIMEOUT" and lost["reason"] == "host_ended"
    assert lost["confirmation_failure"]["monotonic_ns"] is None
    before = retired_gate(cache, question, reason="host_ended").read_bytes()
    clock[0] = deadline-1
    later = session.answer_gate(question, "1")
    assert later["status"] == "REJECTED" and later["errors"][0]["code"] == "CONFIRM_NOT_READY"
    assert retired_gate(cache, question, reason="host_ended").read_bytes() == before
    assert not decision_rows(cache, question)
    assert all(not worker.is_alive() for worker in timers)
    measure("clock-loss", {"lost":lost,"later":later,"synthetic":True})


def test_admitted_explicit_refusal_keeps_its_own_reason(timed_run):
    session, cache, clock, timers, question, deadline = start_case(timed_run)
    clock[0] = deadline - 1
    disposition, answer = session._offer_arrival(question, "Cancel")
    assert disposition == "ADMITTED"
    clock[0] = deadline + 7
    timers[0].expire()
    result = answer.result
    assert result["status"] == "REJECTED_BY_USER" and result["error_type"] == "confirm_rejected"
    assert int(result["confirmation_failure"]["monotonic_ns"]) == deadline-1
    gate = json.loads(retired_gate(cache, question, reason="rejected").read_bytes())
    assert gate["resolution_kind"] == "cancel" and len(decision_rows(cache, question)) == 1
    measure("admitted-refusal", {"result":result,"gate":gate,"synthetic":True})
def test_native_stop_cannot_be_bypassed_by_a_queued_input(timed_run):
    session, cache, clock, timers, question, deadline = start_case(timed_run)
    clock[0] = deadline - 1
    kind, submitted = session._offer_arrival(question, "1")
    assert kind == "ADMITTED"
    stopped = host.stop(cache, "ordered-local-stop-before-settlement")
    assert stopped["action"] == "STOPPED"
    original = original_gate(cache, question).read_bytes()
    timers[0].expire()
    assert submitted.result["errors"][0]["code"] == "RUN_STOPPED_BY_HUMAN"
    assert original_gate(cache, question).read_bytes() == original
    assert not decision_rows(cache, question)
    session.close()
    assert original_gate(cache, question).read_bytes() == original
    measure("real-stop-fences-admission", {"outcome": submitted.result, "actual_stop": stopped,
                                            "original_gate_preserved": True, "synthetic": True})


def test_recovered_original_wait_gets_ordered_input_only_after_ready(timed_run, monkeypatch, tmp_path):
    session, core, store, clock, timers, proof, question = interrupt(
        lambda: timed_run(ordered_ingress=True), monkeypatch, tmp_path)
    monkeypatch.setenv("SOULBOT_RESUME_INTERRUPTED_RUNS", "1")
    original = store.gate_path(question).read_bytes()
    result = session.recover_interrupted_confirmation()
    assert result["resume"]["source"] == question and not timers
    assert store.gate_path(question).read_bytes() == original
    pre_ready = session.answer_gate(question, "2")
    assert pre_ready["errors"][0]["code"] == "CONFIRM_NOT_READY"
    ready = session.mark_confirmation_ready(question)
    assert ready["status"] == "DELIVERED" and len(timers) == 1
    clock[0] = int(ready["deadline_ns"]) - 1
    refused = session.answer_gate(question, "2")
    assert refused["status"] == "REJECTED_BY_USER" and refused["error_type"] == "confirm_rejected"
    raw = store.read_json(store.gate_path(question))
    assert raw["confirmation_window"]["decision_ns"] == str(clock[0])
    assert "selection_binding" not in raw["confirmation_window"]
    assert len(decision_rows(store.cache_dir, question)) == 1 and not timers[0].is_alive()
    measure("recovered-original-wait", {"question": question, "ready": ready, "refused": refused,
                                      "original_identity": proof["pause_record"]["question_id"],
                                      "synthetic": True})


def test_empty_ordered_retry_has_fresh_ready_and_no_approval(timed_run):
    session, cache, clock, timers = timed_run(ordered_ingress=True, attempts=2, native_options="[]", portable=True)
    frame = session.serve()
    payload = frame["payload_skeleton"]
    gate = dict(MENU, options=[MENU["options"][1]], recommendation="cancel")
    payload.update(status="PARTIAL", gate=gate, output="Only independent refusal is available.",
                   user_summary="Review the synthetic record.",
                   steps={"done": [], "not_applicable": [], "remaining": ["step1"]})
    opened = session.commit("Confirm", payload)
    assert opened["status"] == "WAITING_USER", opened
    original = opened["gate"]["question_id"]
    clock[0] = 2000000000
    start = session.mark_confirmation_ready(original)
    clock[0] = int(start["deadline_ns"])
    timed_out = session.answer_gate(original, "1")
    assert timed_out["reason"] == "expired" and timed_out["next"]["node"] == "Confirm"
    raw = original_gate(cache, original).read_bytes()
    reopened = session.serve()["resume"]["source"]
    assert reopened != original
    early = session.answer_gate(reopened, "1")
    assert early["errors"][0]["code"] == "CONFIRM_NOT_READY"
    clock[0] += 500
    fresh = session.mark_confirmation_ready(reopened)
    assert fresh["start_ns"] != start["start_ns"]
    clock[0] = int(fresh["deadline_ns"]) - 1
    invalid = session.answer_gate(reopened, "Approve")
    assert invalid["errors"][0]["code"] == "CONFIRM_CHOICE_INVALID"
    rejected = session.answer_gate(reopened, "1")
    assert rejected["status"] == "REJECTED_BY_USER" and rejected["error_type"] == "confirm_rejected"
    second = json.loads(original_gate(cache, reopened).read_bytes())
    assert second["confirmation_window"]["native_labels"] == {}
    assert not second["confirmation_window"].get("selection_binding")
    assert original_gate(cache, original).read_bytes() == raw
    assert not decision_rows(cache, original) and len(decision_rows(cache, reopened)) == 1
    measure("fresh-empty-retry", {"first_question": original, "first_ready": start, "expiry": timed_out,
                                 "second_question": reopened, "second_ready": fresh, "refusal": rejected,
                                 "approval_count": 0, "synthetic": True})
