"""Verify the native, local-only handling of a failed confirmation."""

from functools import partial
from hashlib import sha256

import pytest

from helpers import index
from soulrun import SoulRunError
from test_timed_confirmation_retry import open_retry, open_wait, retired_gate
from test_timed_confirmation_retry import timed_run as timed_run_fixture

timed_run = timed_run_fixture


@pytest.fixture
def report_run(timed_run):
    return partial(timed_run, protected_step='sys.io.write("pending.txt", "prepared record")')


PRINT = 'sys.io.print("Confirmation ended.")'


def reports(*names, step=PRINT):
    return {name: {"step1": step} for name in names}


def check_report(cache, session, outcome, question, *, node, source, error):
    record = retired_gate(cache, question, reason=outcome["reason"])
    receipt = outcome["confirmation_failure_report"]
    assert receipt["kind"] == "native_print" and receipt["authority"] == "none"
    assert receipt["message"] == "Confirmation ended."
    assert receipt["handler_node"] == node and receipt["route_source"] == source
    assert receipt["question_id"] == question and receipt["error_type"] == error
    assert receipt["gate_sha256"] == sha256(record.read_bytes()).hexdigest()
    state = index(cache)
    assert state["current"] == {"name": "Confirm", "visit": receipt["source_visit"]}
    assert state["confirmation_failure_report"] == receipt
    assert state["run_state"] == ("ABANDONED" if error == "confirm_rejected" else "FAILED")
    assert not state["nodes"].get(node, {}).get("serves")
    raw = (cache / "_index.json").read_bytes()
    assert session.inspect_failure_route()["applied"] is False
    assert session.serve()["confirmation_failure_report"] == receipt
    assert session.serve()["confirmation_failure_report"] == receipt
    assert (cache / "_index.json").read_bytes() == raw


@pytest.mark.parametrize(
    ("routes", "expected", "source"),
    [
        ({"confirm_timeout": "Exact", "default": "Default"}, "Exact", "exact_type"),
        ({"default": "Default"}, "Default", "default"),
        ({}, "Fallback", "error_edge"),
    ],
)
def test_reports_at_first_applicable_local_handler(report_run, routes, expected, source):
    session, cache, _, _ = report_run(routes, edge=True, handlers=reports("Exact", "Default", "Fallback"))
    question = open_wait(session, 1)
    outcome = session.end_confirmation(question, reason="no_interface")
    assert outcome["status"] == "CONFIRM_TIMEOUT"
    check_report(cache, session, outcome, question, node=expected, source=source, error="confirm_timeout")


def test_explicit_refusal_can_report_without_an_approval(report_run):
    session, cache, _, _ = report_run({"confirm_rejected": "Exact"}, handlers=reports("Exact"))
    question = open_wait(session, 1)
    session.mark_confirmation_ready(question)
    outcome = session.answer_gate(question, "2")
    assert outcome["status"] == "REJECTED_BY_USER"
    check_report(cache, session, outcome, question, node="Exact", source="exact_type", error="confirm_rejected")


@pytest.mark.parametrize("step", [
    'sys.io.print(message)',
    'sys.io.print("Confirmation ended.") -> result',
    'sys.io.print("Confirmation ended.", "Other")',
    'sys.io.print("Confirmation ended.") later',
    'sys.io.print("Confirmation ended."))',
    'sys.io.notify("Confirmation ended.")',
    'Display the confirmation outcome.',
])
def test_unsupported_exact_handling_cannot_fall_through(report_run, step):
    handlers = {**reports("Default", "Fallback"), **reports("Exact", step=step)}
    session, cache, _, _ = report_run({"confirm_timeout": "Exact", "default": "Default"},
                                   edge=True, handlers=handlers)
    question = open_wait(session, 1)
    outcome = session.end_confirmation(question, reason="no_interface")
    assert outcome["run_state"] == "FAILED"
    assert "confirmation_failure_report" not in outcome
    assert "confirmation_failure_report" not in index(cache)


def test_a_success_reachable_handler_is_not_executed(report_run):
    session, cache, _, _ = report_run({"confirm_timeout": "Protected"}, handlers=reports("Protected"))
    question = open_wait(session, 1)
    outcome = session.end_confirmation(question, reason="no_interface")
    assert outcome["run_state"] == "FAILED"
    assert "confirmation_failure_report" not in outcome
    assert not index(cache)["nodes"]["Protected"]["serves"]


def test_native_retry_takes_priority_then_timeout_reports(report_run):
    session, cache, clock, timers = report_run({"confirm_timeout": "Exact"}, handlers=reports("Exact"), attempts=2)
    first = open_wait(session, 1)
    outcome = session.end_confirmation(first, reason="no_interface")
    assert outcome["run_state"] == "RUNNING" and "confirmation_failure_report" not in outcome
    second = open_retry(session, cache, first)
    clock[0] = int(session.mark_confirmation_ready(second)["deadline_ns"])
    timers[0].expire()
    assert session.timer_error is None
    check_report(cache, session, session.outcome, second, node="Exact", source="exact_type", error="confirm_timeout")


@pytest.mark.parametrize("reopen", ["unavailable", "ready", "cancel"])
def test_an_index_interruption_cannot_partially_publish_report(report_run, monkeypatch, reopen):
    session, cache, _, _ = report_run({"confirm_timeout": "Exact"}, handlers=reports("Exact"))
    question = open_wait(session, 1)
    core = session._core
    write_index = core._write_index

    def interrupted(store, projection):
        if "confirmation_failure_report" in projection:
            raise OSError("isolated interrupted index commit")
        return write_index(store, projection)

    with monkeypatch.context() as patch:
        patch.setattr(core, "_write_index", interrupted)
        with pytest.raises(OSError, match="isolated interrupted index commit"):
            session._call(core.end_confirmation, question, reason="no_interface")
    original = (cache / f"_gate.{question}.json").read_bytes()
    state = index(cache)
    assert state["run_state"] == "WAITING_USER" and "confirmation_failure_report" not in state
    if reopen == "ready":
        outcome = session.mark_confirmation_ready(question)
    else:
        reason = "no_interface" if reopen == "unavailable" else "cancelled"
        outcome = session.end_confirmation(question, reason=reason)
    assert (cache / f"_gate.{question}.json").read_bytes() == original
    if reopen == "cancel":
        assert outcome["run_state"] == "FAILED"
        assert "confirmation_failure_report" not in index(cache)
    else:
        check_report(cache, session, outcome, question, node="Exact", source="exact_type", error="confirm_timeout")
    with pytest.raises(SoulRunError, match="GATE_MISMATCH"):
        session.answer_gate(question, "1")


def test_whole_session_shutdown_does_not_apply_report_route(report_run):
    session, cache, clock, _ = report_run({"confirm_timeout": "Exact"}, handlers=reports("Exact"))
    question = open_wait(session, 1)
    clock[0] = int(session.mark_confirmation_ready(question)["deadline_ns"])
    outcome = session.close()
    assert outcome["run_state"] == "FAILED"
    assert "confirmation_failure_report" not in index(cache)


def test_handler_with_extra_work_is_not_interpreted(report_run):
    handler = {"Exact": {"step1": PRINT, "step2": "Record another outcome."}}
    session, cache, _, _ = report_run({"confirm_timeout": "Exact"}, handlers=handler)
    question = open_wait(session, 1)
    outcome = session.end_confirmation(question, reason="no_interface")
    assert outcome["run_state"] == "FAILED"
    assert "confirmation_failure_report" not in index(cache)


@pytest.mark.parametrize("step", [PRINT, 'sys.io.print(message)', "Perform the business action."])
def test_uncertain_or_duplicate_success_effect_stays_terminal(timed_run, step):
    session, cache, _, _ = timed_run({"confirm_timeout": "Exact"}, handlers=reports("Exact"),
                                    protected_step=step)
    question = open_wait(session, 1)
    result = session.end_confirmation(question, reason="no_interface")
    assert result["run_state"] == "FAILED"
    assert "confirmation_failure_report" not in index(cache)


def test_a_join_with_a_print_is_not_a_standalone_handler(report_run):
    session, cache, _, _ = report_run({"confirm_timeout": "Exact"}, handlers=reports("Exact"),
                                    flow_format="jsonflow")
    question = open_wait(session, 1)
    result = session.end_confirmation(question, reason="no_interface")
    assert result["run_state"] == "FAILED"
    assert "confirmation_failure_report" not in index(cache)


def test_repeated_readiness_can_be_first_expiry_observation(report_run):
    session, cache, clock, timers = report_run({"confirm_timeout": "Exact"}, handlers=reports("Exact"))
    question = open_wait(session, 1)
    clock[0] = int(session.mark_confirmation_ready(question)["deadline_ns"])
    result = session.mark_confirmation_ready(question)
    assert result["reason"] == "expired"
    assert not timers[0].is_alive()
    check_report(cache, session, result, question, node="Exact", source="exact_type", error="confirm_timeout")
