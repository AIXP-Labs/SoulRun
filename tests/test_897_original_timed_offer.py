"""Synthetic local host tests. Requests never run a protected successor."""
from hashlib import sha256
import json
import threading

import pytest

from helpers import index
from soulrun import SoulRunError, host
from test_724_ordered_ingress import ObservableOwnerLock, decision_rows, original_gate
from test_timed_confirmation_retry import open_wait, timed_run as timed_run_fixture

timed_run = timed_run_fixture


def show(session, cache, question):
    offer = session.inspect_timed_confirmation_offer()
    assert offer is not None
    raw = (cache / "_public" / f"menu.{question}.txt").read_bytes()
    assert offer["menu"].encode("utf-8") == raw
    assert offer["witness"] == {
        "trace_id": index(cache)["trace_id"], "question_id": question, "node": "Confirm",
        "visit": index(cache)["current"]["visit"], "menu_sha256": sha256(raw).hexdigest(),
    }
    return offer


def test_exact_menu_readiness_and_synthetic_refusal(timed_run):
    session, cache, clock, timers = timed_run(ordered_ingress=True)
    assert session.inspect_timed_confirmation_offer() is None
    question = open_wait(session, 1)
    gate = original_gate(cache, question)
    prior = (gate.read_bytes(), (cache / "_index.json").read_bytes())
    clock_before = session._clock._last
    clock[0] += 1
    witness = show(session, cache, question)["witness"]
    assert session._clock._last == clock_before
    assert (gate.read_bytes(), (cache / "_index.json").read_bytes()) == prior
    assert not timers

    wrong = {**witness, "visit": True}
    with pytest.raises(SoulRunError, match="CONFIRM_HOST_INPUT_MISMATCH"):
        session.mark_confirmation_ready(question, host_input=wrong)
    assert session.answer_gate(question, "2", host_input=witness)["errors"][0]["code"] == "CONFIRM_NOT_READY"
    assert (gate.read_bytes(), (cache / "_index.json").read_bytes()) == prior
    assert not timers and show(session, cache, question)["witness"] == witness

    ready = session.mark_confirmation_ready(question, host_input=witness)
    assert ready["status"] == "DELIVERED" and len(timers) == 1
    assert json.loads(gate.read_bytes())["host_input_binding"] == witness
    assert show(session, cache, question)["witness"] == witness
    ready_gate = gate.read_bytes()
    with pytest.raises(SoulRunError, match="CONFIRM_HOST_INPUT_REQUIRED"):
        session.mark_confirmation_ready(question)
    with pytest.raises(SoulRunError, match="CONFIRM_HOST_INPUT_MISMATCH"):
        session.mark_confirmation_ready(question, host_input=wrong)
    core = host.engine("lib.engine_core")
    with pytest.raises(SoulRunError, match="CONFIRM_HOST_INPUT_REQUIRED"):
        session._call(core.mark_confirmation_ready, question)
    assert session._call(core.answer_gate, question, "2", by="host")["errors"][0]["code"] == "CONFIRM_HOST_INPUT_REQUIRED"
    assert session.answer_gate(question, "2")["errors"][0]["code"] == "CONFIRM_HOST_INPUT_REQUIRED"
    assert session.answer_gate(question, "2", host_input=wrong)["errors"][0]["code"] == "CONFIRM_HOST_INPUT_MISMATCH"
    assert session.mark_confirmation_ready(question, host_input=witness) == ready
    assert gate.read_bytes() == ready_gate and not decision_rows(cache, question)

    clock[0] = int(ready["deadline_ns"]) - 1
    refused = session.answer_gate(question, "2", host_input=witness)
    assert refused["status"] == "REJECTED_BY_USER"
    settled_gate = gate.read_bytes()
    assert session.answer_gate(question, "2", host_input=witness)["status"] == "REJECTED"
    assert gate.read_bytes() == settled_gate
    assert len(decision_rows(cache, question)) == 1 and not timers[0].is_alive()
    assert not index(cache)["nodes"]["Protected"].get("serves")


@pytest.mark.parametrize("bad_menu", [None, b"", b"\xff", b"x" * (128 * 1024 + 1), b"not the original menu"],
                         ids=["absent", "empty", "invalid-utf8", "over-limit", "different"])
def test_readonly_offer_fails_without_an_original_menu(timed_run, bad_menu):
    session, cache, _, timers = timed_run(ordered_ingress=True)
    question = open_wait(session, 1)
    witness = show(session, cache, question)["witness"]
    path = cache / "_public" / f"menu.{question}.txt"
    raw = path.read_bytes()
    gate = original_gate(cache, question)
    prior = (gate.read_bytes(), (cache / "_index.json").read_bytes())
    try:
        if bad_menu is None:
            path.unlink()
        else:
            path.write_bytes(bad_menu)
        with pytest.raises(SoulRunError, match="CONFIRM_HOST_INPUT_MISMATCH"):
            session.inspect_timed_confirmation_offer()
        with pytest.raises(SoulRunError, match="CONFIRM_HOST_INPUT_MISMATCH"):
            session.mark_confirmation_ready(question, host_input=witness)
        assert (gate.read_bytes(), (cache / "_index.json").read_bytes()) == prior
        assert not timers and not decision_rows(cache, question)
    finally:
        path.write_bytes(raw)


def test_bound_menu_is_reverified_when_a_reply_reaches_native_lock(timed_run):
    session, cache, clock, _ = timed_run(ordered_ingress=True)
    question = open_wait(session, 1)
    witness = show(session, cache, question)["witness"]
    ready = session.mark_confirmation_ready(question, host_input=witness)
    path = cache / "_public" / f"menu.{question}.txt"
    path.write_bytes(path.read_bytes() + b"drift")
    clock[0] = int(ready["deadline_ns"]) - 1
    result = session.answer_gate(question, "2", host_input=witness)
    assert result["status"] == "REJECTED" and result["errors"][0]["code"] == "CONFIRM_HOST_INPUT_MISMATCH"
    assert not decision_rows(cache, question)
    assert json.loads(original_gate(cache, question).read_bytes()).get("answered_at") is None
    assert not index(cache)["nodes"]["Protected"].get("serves")


def test_old_witness_does_not_bind_retry(timed_run):
    session, cache, clock, timers = timed_run(ordered_ingress=True, attempts=2)
    first = open_wait(session, 1)
    old = show(session, cache, first)["witness"]
    ready = session.mark_confirmation_ready(first, host_input=old)
    clock[0] = int(ready["deadline_ns"])
    timers[0].expire()
    old_gate = original_gate(cache, first).read_bytes()
    second = session.serve()["resume"]["source"]
    assert first != second
    current = show(session, cache, second)["witness"]
    with pytest.raises(SoulRunError, match="GATE_MISMATCH"):
        session.mark_confirmation_ready(first, host_input=old)
    with pytest.raises(SoulRunError, match="CONFIRM_HOST_INPUT_MISMATCH"):
        session.mark_confirmation_ready(second, host_input=old)
    assert original_gate(cache, first).read_bytes() == old_gate
    clock[0] += 1
    session.mark_confirmation_ready(second, host_input=current)
    assert session.answer_gate(second, "2", host_input=old)["errors"][0]["code"] == "CONFIRM_HOST_INPUT_MISMATCH"
    assert session.answer_gate(second, "2", host_input=current)["status"] == "REJECTED_BY_USER"
    assert not decision_rows(cache, first) and len(decision_rows(cache, second)) == 1


def test_legacy_ordered_wait_cannot_become_witness_bound_after_readiness(timed_run):
    session, cache, _, _ = timed_run(ordered_ingress=True)
    question = open_wait(session, 1)
    witness = show(session, cache, question)["witness"]
    session.mark_confirmation_ready(question)
    before = original_gate(cache, question).read_bytes()
    with pytest.raises(SoulRunError, match="CONFIRM_HOST_INPUT_MISMATCH"):
        session.inspect_timed_confirmation_offer()
    with pytest.raises(SoulRunError, match="CONFIRM_HOST_INPUT_MISMATCH"):
        session.mark_confirmation_ready(question, host_input=witness)
    assert session.answer_gate(question, "2", host_input=witness)["errors"][0]["code"] == "CONFIRM_HOST_INPUT_MISMATCH"
    assert original_gate(cache, question).read_bytes() == before
    assert session.answer_gate(question, "2")["status"] == "REJECTED_BY_USER"



def test_witnessed_arrival_uses_its_original_tick_after_lock_delay(timed_run):
    session, cache, clock, _, = timed_run(ordered_ingress=True)
    question = open_wait(session, 1)
    witness = show(session, cache, question)["witness"]
    ready = session.mark_confirmation_ready(question, host_input=witness)
    deadline = int(ready["deadline_ns"])
    lock = session._lock
    observed = ObservableOwnerLock(lock, clock)
    session._lock = observed
    outcomes = []
    with lock:
        clock[0] = deadline - 1
        worker = threading.Thread(
            target=lambda: outcomes.append(session.answer_gate(question, "2", host_input=witness)),
            name="reply-before-lock",
        )
        worker.start()
        assert observed.waiting.wait(5) and worker.is_alive()
        assert session._pending_answer.proof.received_ns == deadline - 1
        clock[0] = deadline + 7
    worker.join(5)
    assert not worker.is_alive() and len(outcomes) == 1 and outcomes[0]["status"] == "REJECTED_BY_USER"
    gate = json.loads(original_gate(cache, question).read_bytes())
    assert gate["host_input_binding"] == witness
    assert gate["confirmation_window"]["decision_ns"] == str(deadline - 1)
    assert len(decision_rows(cache, question)) == 1 and not index(cache)["nodes"]["Protected"].get("serves")
