"""Audit real HSAW safety pauses and the bounded owner's explicit Stop exit."""
from hashlib import sha256
from pathlib import Path

import pytest

from conftest import write_json
from helpers import HOST, runs
from soulrun import SoulRunError, host
from test_round7_line_f import DOUBT
from test_serial_convergence_owner import _frozen, _proposal, _start, _two


def _assert_no_later_commit(core, store, target):
    forbidden = {"Sync", "After"} if target == "Sync" else {"Left", "Right", "Sync", "After"}
    assert not [event for event in core._read_ledger(store) if event["kind"] == "commit" and event["node"] in forbidden]
    index = store.read_index()
    barred_serves = forbidden - {target}
    assert not any(index["nodes"].get(node, {}).get("serves") for node in barred_serves)


def _answer_native_freeze(core, store, owner, target, choice):
    proposal = _proposal(owner, target, {}, status="PARTIAL")
    proposal.update(steps={"done": [], "remaining": ["step1"], "not_applicable": []},
                    hsaw_items=[DOUBT])
    proposal.pop("gate", None)
    paused = owner.commit(target, proposal)
    index = store.read_index()
    assert paused["status"] == "WAITING_USER" and index["run_state"] == "WAITING_USER", paused
    _assert_no_later_commit(core, store, target)
    question = index["gate"]["question_id"]
    gate = store.read_json(store.gate_path(question))
    assert gate["hsaw"] and gate["node"] == target
    assert [option["intent"] for option in gate["options"]] == ["continue", "cancel"]
    shown = owner.serve()
    assert shown["node"]["name"] == target
    answer = core.answer_gate(store.cache_dir, question, choice)
    return proposal, paused, question, answer


@pytest.mark.parametrize("target,decision", [("Left", "cancel"), ("Left", "continue"), ("Sync", "continue")])
def test_native_freeze_stops_bounded_convergence(soulrun, agent, tmp_path, target, decision):
    core, store, owner = _start(soulrun, agent, tmp_path)
    if target == "Left":
        assert owner.commit("Fork", _proposal(owner, "Fork", "started", successor="Left"))["next"]["node"] == "Left"
    else:
        _two(owner)
    choice = "2" if decision == "cancel" else "1"
    proposal, paused, question, answer = _answer_native_freeze(core, store, owner, target, choice)
    updated = store.read_index()
    _assert_no_later_commit(core, store, target)
    original = {"pause": paused, "question": question, "answer": answer, "index_after_answer": updated["run_state"]}
    if decision == "cancel":
        assert answer["cancelled"] and updated["current"]["name"] == "Engine.execute-report", answer
        assert owner.serve()["node"]["name"] == "Engine.execute-report"
        original["cancel_route"] = "Engine.execute-report"
    else:
        assert updated["run_state"] == "RUNNING" and updated["current"]["name"] == target, answer
        follow = {**proposal, "status": "PASS", "output": {"local": True},
                  "steps": {"done": ["step1"], "remaining": [], "not_applicable": []}}
        follow.pop("hsaw_items")
        before = _frozen(store)
        with pytest.raises(SoulRunError, match="CONVERGENCE_CONTINUATION_UNSUPPORTED"):
            owner.serve()
        denied = owner.commit(target, follow)
        assert denied["errors"][0]["code"] == "CONVERGENCE_CONTINUATION_UNSUPPORTED", denied
        assert _frozen(store) == before
        original["resume_refusal"] = denied["errors"][0]
        stop = host.stop(store.cache_dir, "927-explicit-stop-after-safety-resume-refusal")
        assert stop["action"] == "STOPPED"
        with pytest.raises(SoulRunError, match="RUN_STOPPED_BY_HUMAN"):
            owner.serve()
        original["explicit_original_stop"] = stop
    _assert_no_later_commit(core, store, target)
    write_json(tmp_path / "hsaw-scope-boundary.json", original)


@pytest.mark.parametrize(("target", "reverse"), [
    ("Left", False), ("Right", True), ("Sync", False), ("Sync", True),
])
def test_native_stop_then_human_cancel_abandons_original_convergence(soulrun, agent, tmp_path, target, reverse):
    session = "convergence-original-session"
    core, store, owner = _start(soulrun, agent, tmp_path, session=session, reverse=reverse)
    if target == "Sync":
        _two(owner, reverse=reverse)
        forbidden = {"After"}
    else:
        assert owner.commit("Fork", _proposal(owner, "Fork", "started", successor=target))["next"]["node"] == target
        forbidden = ({"Left", "Right"} - {target}) | {"Sync", "After"}

    proposal, _, question, answer = _answer_native_freeze(core, store, owner, target, "1")
    gate_path = store.gate_path(question)
    assert answer["status"] == "ANSWERED"
    assert store.read_index()["run_state"] == "RUNNING"
    assert store.read_index()["current"]["name"] == target
    native_answer = gate_path.read_bytes()
    assert store.read_json(gate_path)["answer_text"] == "1"
    with pytest.raises(SoulRunError, match="CONVERGENCE_CONTINUATION_UNSUPPORTED"):
        owner.serve()

    fenced = host.stop(store.cache_dir, "explicit-operator-stop", session_id=session)
    assert fenced["action"] == "STOPPED" and fenced["state"] == "OPEN" and fenced["run_state"] == "RUNNING"
    with pytest.raises(SoulRunError, match="RUN_STOPPED_BY_HUMAN"):
        owner.serve()

    options = {"session_id": session, "soulrun_cache_dir": tmp_path / "cache", "channel": "cli", **HOST}
    machine = soulrun(user_message="取消", human_turn=False, host_turn_id="machine-cancel-example", **options)
    assert machine.entry_mode == "stopped_hold" and machine.data["hold_reason"] == "machine_message"
    machine_index = store.read_index()
    assert machine_index["run_state"] == "RUNNING"
    assert machine_index["current"]["name"] == target
    stop_state = host.engine("lib.stop_state")
    assert stop_state.stop_status(store.cache_dir)["open"]

    ended = soulrun(user_message="取消", host_turn_id="explicit-human-cancel", **options)
    assert ended.cache_dir and Path(ended.cache_dir) == store.cache_dir
    assert ended.entry_mode == "terminal" and ended.data.get("stop_ended") is True
    assert runs(tmp_path / "cache") == [1]
    index = store.read_index()
    term = index["run_termination"]
    assert index["run_state"] == "ABANDONED"
    assert term["kind"] == "human_termination" and term["resume_prohibited"] is True
    assert index["current"]["name"] == target
    assert gate_path.read_bytes() == native_answer
    status = stop_state.stop_status(store.cache_dir)
    assert not status["open"]
    assert [{"stop_id": row["stop_id"], "kind": row["kind"], "by": row["by"]} for row in status["resolved"]] == [
        {"stop_id": fenced["stop_id"], "kind": "cancel_word", "by": "human"},
    ]

    facts_path = store.cache_dir / "_terminal_facts.json"
    facts = store.read_json(facts_path)
    raw_digest = sha256(native_answer).hexdigest()
    assert facts["unconsumed_answers"] == [
        {"question_id": question, "answer_text": "1", "path": str(gate_path), "sha256": raw_digest,
         "consumed_by_commit": False},
    ]
    notice = store.public_dir / "ended.txt"
    assert notice.is_file()
    stable = _frozen(store)
    terminal = owner.serve()
    assert terminal["run"]["state"] == "ABANDONED" and terminal["node"] is None
    assert terminal["terminal_delivery_refs"] == [terminal["error_report_ref"]]
    assert host.expand_refs(terminal["error_report_ref"], cache_dir=store.cache_dir) == notice.read_text(encoding="utf-8")
    rejected = owner.commit(target, proposal)
    assert rejected["status"] == "REJECTED" and rejected["errors"][0]["code"] == "RUN_STATE_FORBIDS_COMMIT"
    assert _frozen(store) == stable
    assert gate_path.read_bytes() == native_answer
    _assert_no_later_commit(core, store, target)

    write_json(tmp_path / "native-terminal-proof.json", {
        "engine": index["engine_build_sha256"], "target": target, "reverse": reverse,
        "session": session, "trace": index["trace_id"], "question_id": question, "answer": answer,
        "gate_sha256": raw_digest, "stop": fenced, "machine_run_state": machine_index["run_state"],
        "terminal_entry_mode": ended.entry_mode, "terminal_state": index["run_state"], "termination": term,
        "stop_resolution": status["resolved"], "terminal_facts": facts,
        "terminal_facts_sha256": sha256(facts_path.read_bytes()).hexdigest(),
        "terminal_notice_sha256": sha256(notice.read_bytes()).hexdigest(), "late_commit": rejected["errors"][0]["code"],
        "blocked_successors": sorted(forbidden), "served_after_termination": terminal["node"],
    })
