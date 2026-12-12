"""Additional native parent-route controls for refusal and interrupted settlement."""

import json

import pytest

from helpers import index
from soulrun import SoulRunError
from test_parent_confirmation_report import IDENTITY
from test_parent_confirmation_report import native_child as native_child_fixture

native_child = native_child_fixture


def test_explicit_child_refusal_is_reported_without_parent_resume(native_child):
    session, cache, question, _ = native_child({"confirm_rejected": "Exact", "default": "Default"})
    before = index(cache)
    assert session.mark_confirmation_ready(question)["status"] == "DELIVERED"
    outcome = session.answer_gate(question, "2")
    assert outcome["status"] == "REJECTED_BY_USER" and outcome["run_state"] == "ABANDONED"
    failure = outcome["confirmation_failure"]
    report = outcome["confirmation_failure_report"]
    assert (failure["error_type"], failure["reason"]) == ("confirm_rejected", "rejected")
    assert (report["error_type"], report["reason"]) == ("confirm_rejected", "rejected")
    assert (report["handler_node"], report["route_source"], report["authority"]) == ("Exact", "exact_type", "none")
    state = index(cache)
    assert state["current"] == before["current"] == IDENTITY
    assert state["nodes"]["Call"] == before["nodes"]["Call"]
    assert state["call_stack"] == before["call_stack"]
    assert state["completed"] == before["completed"]
    gate_path = cache / f"_gate.{question}.json"
    gate_bytes = gate_path.read_bytes()
    gate = json.loads(gate_bytes)
    assert gate["confirmation_failure"] == failure and gate["consumed_by_commit"] is False
    assert gate["confirmation_window"].get("selection_binding") is None
    index_bytes = (cache / "_index.json").read_bytes()
    assert session.serve()["confirmation_failure_report"] == report
    with pytest.raises(SoulRunError, match="GATE_MISMATCH"):
        session.answer_gate(question, "1")
    assert (cache / "_index.json").read_bytes() == index_bytes
    assert gate_path.read_bytes() == gate_bytes


def test_interrupted_parent_report_settles_from_same_child_gate_only(native_child, monkeypatch):
    session, cache, question, _ = native_child({"confirm_timeout": "Exact"})
    waiting = index(cache)
    core = session._core
    write_index = core._write_index

    def interrupt_report(store, projection):
        if "confirmation_failure_report" in projection:
            raise OSError("isolated parent report interruption")
        return write_index(store, projection)

    with monkeypatch.context() as patch:
        patch.setattr(core, "_write_index", interrupt_report)
        with pytest.raises(OSError, match="isolated parent report interruption"):
            session._call(core.end_confirmation, question, reason="no_interface")
    pending = index(cache)
    assert pending["run_state"] == "WAITING_USER" and pending["current"] == IDENTITY
    assert "confirmation_failure_report" not in pending
    gate_path = cache / f"_gate.{question}.json"
    gate_before = gate_path.read_bytes()
    original_failure = json.loads(gate_before)["confirmation_failure"]
    assert original_failure["question_id"] == question
    recovered = session.end_confirmation(question, reason="no_interface")
    assert recovered["confirmation_failure"] == original_failure
    assert recovered["run_state"] == "FAILED"
    report = recovered["confirmation_failure_report"]
    assert report["handler_node"] == "Exact" and report["parent_node"] == "Call"
    settled = index(cache)
    assert settled["current"] == IDENTITY
    assert settled["call_stack"] == waiting["call_stack"]
    assert settled["nodes"]["Call"] == waiting["nodes"]["Call"]
    assert settled["confirmation_failure_report"] == report
    index_bytes = (cache / "_index.json").read_bytes()
    assert session.serve()["confirmation_failure_report"] == report
    assert session.serve()["confirmation_failure_report"] == report
    assert gate_path.read_bytes() == gate_before
    assert (cache / "_index.json").read_bytes() == index_bytes
