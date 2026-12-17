"""Routing and safety evidence must refer to the current authored decision."""
from copy import deepcopy
import json

import pytest

from test_refusal_and_typed_input import CONFIRM, TAIL, WORK, ask, complete, current, start
from test_round7_line_f import DOUBT
from test_same_node_gate_sources import final, open_menu, proposal, submit

CHOICE = {"kind": "execute", "label": "Keep original", "intent": "rejected"}
YES = {"kind": "execute", "label": "Save", "intent": "approved"}
NO = {"kind": "cancel", "label": "Do not save", "intent": "cancel"}


def branch(soulrun, agent):
    graph = {"Ask": {"branches": {"approved": "Save", "rejected": "Declined"}}, **TAIL}
    return start(soulrun, agent, graph, {"Ask": CONFIRM, **WORK}, ["Ask", "Save"])


@pytest.mark.parametrize("mismatch", [{"next_hint": "Save"}, {"label": "approved"}])
def test_initial_mismatch_does_not_publish(soulrun, agent, mismatch):
    core, store = branch(soulrun, agent)
    p = proposal(core.serve(store.cache_dir), 0, "Save the note?", "approved")
    p["gate"]["options"] = [YES, dict(CHOICE, **mismatch), NO]
    result = submit(core, store, p)
    assert result["status"] == "REJECTED" and result["errors"][0]["code"] == "GATE_BRANCH_CONFLICT"
    assert not store.read_index()["tickets"]


@pytest.mark.parametrize("option", ["1", "2", "3"])
def test_declared_route_controls_action(soulrun, agent, option):
    core, store = branch(soulrun, agent)
    path = store.cache_dir
    target = agent / "note.txt"
    target.write_bytes(b"keep")
    before = (target.read_bytes(), target.stat().st_mtime_ns)
    q = ask(core, store, [YES, CHOICE, NO])
    answered = core.answer_gate(path, q, option)
    if option == "3":
        assert answered["status"] == "ROUTED" and answered["cancelled"]
    else:
        assert answered["status"] == "ANSWERED"
        assert complete(core, store)["status"] == "COMMITTED"
    node = current(core, store)
    calls = []
    if node == "Save":
        calls.append(node)
        target.write_bytes(b"new")
    assert node == {"1": "Save", "2": "Declined", "3": "Engine.execute-report"}[option]
    assert calls == (["Save"] if option == "1" else [])
    if option != "1":
        assert before == (target.read_bytes(), target.stat().st_mtime_ns)


def test_doubt_cannot_replace_a_single_confirmation(soulrun, agent):
    graph = {"Ask": {"next": ["Save"]}, "Save": {"next": ["End"]}, "End": {}}
    core, store = start(soulrun, agent, graph, {"Ask": CONFIRM, "Save": WORK["Save"]}, ["Ask", "Save"])
    path = store.cache_dir
    p = proposal(core.serve(path), 0, "Which file?", "continue")
    del p["gate"]
    p["hsaw_items"] = [deepcopy(DOUBT)]
    safety = open_menu(core, store, p)
    assert core.answer_gate(path, safety, "1")["status"] == "ANSWERED"
    frame = core.serve(path)
    before = store.evidence_path.read_bytes()
    denied = submit(core, store, final(frame))
    assert denied["status"] == "REJECTED" and denied["errors"][0]["code"] == "GATE_REQUIRED"
    assert store.evidence_path.read_bytes() == before
    assert frame["gate"]["required"] and "gate" in frame["payload_skeleton"]
    q = ask(core, store, [YES, NO])
    assert q != safety
    assert core.answer_gate(path, safety, "1")["status"] == "REJECTED"
    assert core.answer_gate(path, q, "1")["status"] == "ANSWERED"
    assert complete(core, store)["status"] == "COMMITTED"
    assert current(core, store) == "Save"


@pytest.mark.parametrize("same_words", [False, True])
def test_distinct_answer_rounds_at_same_millisecond(soulrun, agent, monkeypatch, same_words):
    from test_same_node_gate_sources import FIRST, SECOND, start as start_two

    core, store = start_two(soulrun, agent, conditional=True)
    path = store.cache_dir
    q = open_menu(core, store, proposal(core.serve(path), 0, FIRST, "local"))
    instant = core.now_iso()
    monkeypatch.setattr(core, "now_iso", lambda: instant)
    raw = "keep it brief"
    for i, ambiguity in enumerate(("needs_human", "clear")):
        if i:
            core.serve(path)
            core.mark_delivered(path, q)
            if not same_words:
                raw = "local, keep it brief"
        answer = core.answer_gate(path, q, raw)
        plan = {"question_id": q, "answer_sha256": answer["answer_sha256"], "choice_intent": "local",
                "selected_items": ["brief"], "rejected_items": [], "ambiguity": {"status": ambiguity, "reason": raw},
                "instructions": [{"id": "short", "requirement": raw, "method": "Short", "nodes": ["After"],
                                  "evidence": [{"start": 0, "end": len(raw), "quote": raw}]}]}
        assert core.interpret_human_reply(path, json.dumps(plan))["status"] == (
            "WAITING_USER" if not i else "INTERPRETATION_ACCEPTED")
    for _ in range(2):
        assert core.serve(path)["gate"]["prompt_text"] == SECOND
    events = core._read_ledger(store)
    rows = [e for e in events if e["kind"] == "gate_answer" and e["question_id"] == q]
    assert len(rows) == 2 and not core.ledger_errors(events)
    assert (rows[0]["answer_sha256"] == rows[1]["answer_sha256"]) == same_words


def test_branch_must_not_fall_through_on_unknown_intent(soulrun, agent):
    core, store = branch(soulrun, agent)
    p = proposal(core.serve(store.cache_dir), 0, "Save the note?", "approved")
    p["gate"]["options"] = [YES, dict(CHOICE, intent="other"), NO]
    result = submit(core, store, p)
    assert result["status"] == "REJECTED" and result["errors"][0]["code"] == "GATE_BRANCH_INVALID"
    assert not store.read_index()["tickets"]


def test_changed_safety_source_cannot_release_business(soulrun, agent):
    from conftest import write_json
    core, store = branch(soulrun, agent)
    p = proposal(core.serve(store.cache_dir), 0, "Which file?", "continue")
    del p["gate"]
    p["hsaw_items"] = [deepcopy(DOUBT)]
    q = open_menu(core, store, p)
    assert core.answer_gate(store.cache_dir, q, "1")["status"] == "ANSWERED"
    rec = store.read_json(store.gate_path(q))
    rec.update(source="sys_io_call", kind="confirm", prompt_text="Save the note?")
    write_json(store.gate_path(q), rec)
    with pytest.raises(core.EngineError, match="HUMAN_REPLY_BINDING_INVALID"):
        core.serve(store.cache_dir)
    assert not store.read_index()["nodes"].get("Save", {}).get("serves")
