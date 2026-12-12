"""Actual native untimed options closure, with independent negative controls."""
from hashlib import sha256

import pytest

from conftest import write_json
from test_confirmation_no_interface_and_empty import make_run, observe, state_receipt, submit
from test_native_repeated_confirmation_options import open_menu as open_menu_fixture

open_menu = open_menu_fixture

CASES = (
    ("cancelled", False, "CONFIRM_NOT_READY"),
    ("cancelled", True, None),
    ("no_interface", False, None),
    ("no_interface", True, "CONFIRM_ALREADY_READY"),
    ("host_ended", False, None),
    ("host_ended", True, None),
)


def _case(mode, soulrun, agent, tmp_path, open_menu):
    if mode == "empty":
        core, store, commit, frame, _, _, samples, timers = make_run(soulrun, agent, tmp_path, empty=True, local_success=True)
        opened = submit(commit, frame, empty=True)
        assert not samples and not timers
    else:
        core, store, _, _, timers, opened = open_menu()
        assert not timers
    assert opened["status"] == "WAITING_USER"
    assert core.program_guard.current_build_digest() == store.read_index()["engine_build_sha256"]
    return core, store, opened["gate"]["question_id"]


def _original_bytes(store, question):
    paths = (store.gate_path(question), store.index_path, store.evidence_path)
    return {path.name:sha256(path.read_bytes()).hexdigest() for path in paths}


@pytest.mark.parametrize("mode", ["empty", "repeated"])
@pytest.mark.parametrize("reason,ready_before,problem", CASES)
def test_end_keeps_a_native_selection_unapproved(soulrun, agent, tmp_path, open_menu, mode, reason, ready_before, problem):
    core, store, question = _case(mode, soulrun, agent, tmp_path, open_menu)
    if ready_before:
        assert core.mark_confirmation_ready(store.cache_dir, question)["status"] == "DELIVERED"
    original = _original_bytes(store, question)
    result = observe(core.end_confirmation, store.cache_dir, question, reason=reason)
    final = state_receipt(store)
    saved = store.read_json(store.gate_path(question))
    ledger = core._read_ledger(store)
    if problem is not None:
        assert result["code"] == problem and original == _original_bytes(store, question)
    else:
        assert (result["status"], result["error_type"], result["reason"], result["wait_kind"]) == (
            "CONFIRM_TIMEOUT", "confirm_timeout", reason, "untimed",
        )
        assert core.read_confirmation_failure(store.cache_dir, question) == result["confirmation_failure"]
        assert saved["confirmation_failure"]["monotonic_ns"] is None
        assert saved.get("confirmation_window") is None and saved["answered_at"] is None
        assert saved["consumed_by_commit"] is False and "selection_binding" not in saved["untimed_selection"]
        assert final["state"] == ("RUNNING" if mode == "empty" else "FAILED")
        assert final["current"]["name"] == ("TimeoutExact" if mode == "empty" else "Ask")
        rows = [event for event in ledger if event["kind"] == "confirmation_wait_end"]
        assert len(rows) == 1 and rows[0]["question_id"] == question and rows[0]["reason"] == reason
        assert rows[0]["gate_sha256"] == sha256(store.gate_path(question).read_bytes()).hexdigest()
        assert not any(event["kind"] == "gate_answer" for event in ledger)
        before_replay = _original_bytes(store, question)
        assert core.end_confirmation(store.cache_dir, question, reason=reason) == result
        assert before_replay == _original_bytes(store, question)
        again = observe(core.end_confirmation, store.cache_dir, question,
                        reason="host_ended" if reason != "host_ended" else "cancelled")
        assert again["code"] == "CONFIRM_DECISION_RECORDED"
        assert before_replay == _original_bytes(store, question)
    write_json(tmp_path / "receipt.json", {"result":result, "source_build":store.read_index()["engine_build_sha256"],
                                           "decision":False, "wait_ready":ready_before,
                                           "before":original, "after":_original_bytes(store, question),
                                           "terminal_state":final["state"], "slot":mode, "reason":reason})


@pytest.mark.parametrize("mode", ["empty", "repeated"])
def test_original_refusal_remains_an_explicit_refusal(soulrun, agent, tmp_path, open_menu, mode):
    core, store, question = _case(mode, soulrun, agent, tmp_path, open_menu)
    core.mark_confirmation_ready(store.cache_dir, question)
    refusal = core.answer_gate(store.cache_dir, question, "1" if mode == "empty" else "3", by="host")
    assert refusal["status"] == "ROUTED"
    record = store.read_json(store.gate_path(question))
    assert record["resolution_kind"] == "cancel" and record["answered_by"] == "host"
    before = _original_bytes(store, question)
    refused = observe(core.end_confirmation, store.cache_dir, question, reason="cancelled")
    assert refused["code"] == "CONFIRM_DECISION_RECORDED"
    events = [event["kind"] for event in core._read_ledger(store) if event.get("question_id") == question]
    assert events.count("gate_answer") == 1 and "confirmation_wait_end" not in events
    assert before == _original_bytes(store, question)
    write_json(tmp_path / "receipt.json", {"refusal":refusal, "closure":refused, "original":record})


@pytest.mark.parametrize("changed", ["selection", "menu-intents", "pause"])
def test_closure_declines_altered_original(soulrun, agent, tmp_path, open_menu, changed):
    core, store, question = _case("repeated", soulrun, agent, tmp_path, open_menu)
    core.mark_confirmation_ready(store.cache_dir, question)
    gate = store.read_json(store.gate_path(question))
    if changed == "selection":
        gate["untimed_selection"]["selection_binding"] = {"name":"selected", "value":"Same display", "step":"step1"}
        store.write_json(store.gate_path(question), gate)
    elif changed == "menu-intents":
        gate["options"][0]["intent"] = "changed_first"
        del gate["untimed_selection"]["native_labels"]["first_row"]
        gate["untimed_selection"]["native_labels"]["changed_first"] = gate["options"][0]["label"]
        store.write_json(store.gate_path(question), gate)
    else:
        index = store.read_index()
        node = core._catalog_entry(index, "Ask")
        pause = core._cache_path_for(store, index, node, 1)
        pause.write_bytes(pause.read_bytes() + b"\n")
    before = _original_bytes(store, question)
    refused = observe(core.end_confirmation, store.cache_dir, question, reason="cancelled")
    assert refused["code"] == "CONFIRM_FAILURE_EVIDENCE_INVALID"
    assert before == _original_bytes(store, question)
    write_json(tmp_path / "receipt.json", {"closure":refused, "before":before, "after":_original_bytes(store, question)})


@pytest.mark.parametrize("mode", ["empty", "repeated"])
def test_whole_run_stop_remains_a_distinct_fence(soulrun, agent, tmp_path, open_menu, mode):
    core, store, question = _case(mode, soulrun, agent, tmp_path, open_menu)
    core.mark_confirmation_ready(store.cache_dir, question)
    write_json(store.cache_dir / "_host_lifecycle.json", {"stop":{"stop_id":"s-960", "state":"OPEN"}})
    before = _original_bytes(store, question)
    denied = observe(core.end_confirmation, store.cache_dir, question, reason="host_ended")
    assert denied["code"] == "CONFIRM_WAIT_STOPPED"
    assert _original_bytes(store, question) == before
    write_json(tmp_path / "receipt.json", {"closure":denied, "before":before, "after":_original_bytes(store, question)})


def test_original_untimed_choice_close_recovers_interrupted_index(soulrun, agent, tmp_path, open_menu, monkeypatch):
    core, store, question = _case("empty", soulrun, agent, tmp_path, open_menu)
    core.mark_confirmation_ready(store.cache_dir, question)
    before = store.index_path.read_bytes()

    def interrupt(*args, **kwargs):
        raise OSError("Cut before the original index write")

    with monkeypatch.context() as patch:
        patch.setattr(core, "_write_index", interrupt)
        with pytest.raises(OSError, match="before the original index"):
            core.end_confirmation(store.cache_dir, question, reason="cancelled")
    assert store.index_path.read_bytes() == before
    gate = store.gate_path(question).read_bytes()
    ledger = store.evidence_path.read_bytes()
    resumed = core.end_confirmation(store.cache_dir, question, reason="cancelled")
    assert resumed["error_type"] == "confirm_timeout" and resumed["reason"] == "cancelled"
    assert gate == store.gate_path(question).read_bytes() and ledger == store.evidence_path.read_bytes()
    ended = store.read_index()
    assert sum(ticket["question_id"] == question and ticket["state"] == "RETIRED" for ticket in ended["tickets"]) == 1
    assert core.read_confirmation_failure(store.cache_dir, question) == resumed["confirmation_failure"]
    write_json(tmp_path / "receipt.json", {"closure":resumed, "preserved_gate":sha256(gate).hexdigest(),
                                           "preserved_ledger":sha256(ledger).hexdigest()})
