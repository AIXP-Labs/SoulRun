"""Numbered controls remain actions. Only an unambiguous input consumes data."""
import hashlib

import pytest

from conftest import write_json
from test_native_input_select import REFUSE, open_input as open_input
from test_refusal_and_typed_input import start
from test_same_node_gate_sources import final, open_menu, proposal, submit

PROMPT = "Which text?"
TEXT = '  改标题\r\nUse "Alpha".  '


def fixture(soulrun, agent, *, prompt=PROMPT, receiver=True, delivered=True, second=False):
    call = "sys.io.input('Which text?')" + (" -> note" if receiver else "")
    fn = {"step1": call, "step2": "Compare."}
    if second:
        fn["step3"] = "sys.io.confirm('Apply now?')"
    graph = {"Ask": {"next": ["After"]}, "After": {"next": ["End"]}, "End": {}}
    core, store = start(soulrun, agent, graph, {"Ask": fn, "After": {"step1": "Report."}}, ["Ask", "After"])
    p = proposal(core.serve(store.cache_dir), 0, prompt, "local")
    if delivered:
        q = open_menu(core, store, p)
    else:
        q = submit(core, store, p)["gate"]["question_id"]
    return core, store, q


@pytest.mark.parametrize("raw", ["1", "2", "", "cancel"])
def test_native_values_are_not_actions(open_input, raw):
    owner, _, store, result = open_input(kind="input", rows=(REFUSE,))
    q = result["gate"]["question_id"]
    owner.mark_input_ready(q)
    assert owner.submit_input(q, raw)["status"] == "ANSWERED"
    assert owner.serve()["input_authority"]["node_local_bindings"] == {"value": raw}
    assert store.read_json(store.gate_path(q))["chosen_intent"] is None


@pytest.mark.parametrize("raw,status", [("1", "ANSWERED"), ("2", "ROUTED"), ("cancel", "ROUTED"),
                                        ("Local", "ANSWERED"), ("99", "WAITING_USER"), ("", "WAITING_USER"),
                                        ("  ", "WAITING_USER"), ("1 or 2", "WAITING_USER"), ("stop", "TERMINATED")])
def test_existing_menu_actions(soulrun, agent, raw, status):
    core, store, q = fixture(soulrun, agent)
    result = core.answer_gate(store.cache_dir, q, raw)
    assert result["status"] == status
    rec = store.read_json(store.gate_path(q))
    assert rec.get("resolution_kind") != "free_text"
    if status == "ROUTED":
        assert rec["resolution_kind"] == "cancel" and not store.read_index()["nodes"].get("After", {}).get("serves")


@pytest.mark.parametrize("receiver,origin", [(True, "host"), (False, "host"), (True, "cli")])
def test_input_is_data_not_an_authorization(soulrun, agent, receiver, origin):
    core, store, q = fixture(soulrun, agent, receiver=receiver, second=True)
    path = store.cache_dir
    assert core.answer_gate(path, q, TEXT, by=origin)["status"] == "ANSWERED"
    events = [e for e in core._read_ledger(store) if e["kind"] == "gate_answer"]
    assert len(events) == 1 and events[0]["answer_sha256"] == hashlib.sha256(TEXT.encode()).hexdigest()
    for _ in range(2):
        frame = core.serve(path)
        auth = frame["input_authority"]
        assert auth["gate_answer"]["answer_text_original"] == TEXT
        assert auth["gate_answer"]["answered_by"] == origin
        assert auth["gate_answer"]["chosen_intent"] is None
        assert not auth["gate_answer"].get("native_confirmation_binding")
        assert auth.get("node_local_bindings", {}) == ({"note": TEXT} if receiver else {})
        assert frame["gate"]["prompt_text"] == "Apply now?"
        assert submit(core, store, final(frame))["errors"][0]["code"] == "GATE_REQUIRED"
    second = open_menu(core, store, proposal(frame, 2, "Apply now?", "apply"))
    assert core.answer_gate(path, q, TEXT)["status"] == "REJECTED"
    assert core.answer_gate(path, second, TEXT)["reason"] == "INVALID_ANSWER"
    assert core.answer_gate(path, second, "2")["cancelled"]


@pytest.mark.parametrize("prompt,delivered", [("Save?", True), (PROMPT, False)])
def test_wrong_or_undelivered_menu_keeps_ticket(soulrun, agent, prompt, delivered):
    core, store, q = fixture(soulrun, agent, prompt=prompt, delivered=delivered)
    assert core.answer_gate(store.cache_dir, q, TEXT)["status"] in ("REJECTED", "WAITING_USER")
    assert not store.read_json(store.gate_path(q)).get("answered_at")
    assert not any(e["kind"] == "gate_answer" for e in core._read_ledger(store))


@pytest.mark.parametrize("field", ["answer_text_original", "question", "kind"])
def test_original_input_evidence_required_on_resume(soulrun, agent, field):
    core, store, q = fixture(soulrun, agent)
    assert core.answer_gate(store.cache_dir, q, TEXT)["status"] == "ANSWERED"
    rec = store.read_json(store.gate_path(q))
    rec[field] = "confirm" if field == "kind" else "changed"
    write_json(store.gate_path(q), rec)
    with pytest.raises(core.EngineError, match="HUMAN_REPLY_BINDING_INVALID"):
        core.serve(store.cache_dir)


@pytest.mark.parametrize("point", ["record", "ledger"])
def test_recover_one_original_after_interruption(soulrun, agent, monkeypatch, point):
    core, store, q = fixture(soulrun, agent, second=True)
    path = store.cache_dir

    def stop(*args, **kwargs):
        raise OSError("injected interruption")

    with monkeypatch.context() as fault:
        fault.setattr(core, "_ledger_append" if point == "record" else "_write_index", stop)
        with pytest.raises(OSError, match="injected interruption"):
            core.answer_gate(path, q, TEXT)
    original = store.gate_path(q).read_bytes()
    assert store.read_json(store.gate_path(q))["answer_text_original"] == TEXT
    assert core.answer_gate(path, q, "2")["status"] == "REJECTED"
    assert original == store.gate_path(q).read_bytes()
    assert core.answer_gate(path, q, TEXT)["status"] == "ANSWERED"
    assert core.answer_gate(path, q, TEXT)["status"] == "REJECTED"
    assert core.serve(path)["gate"]["prompt_text"] == "Apply now?"
    assert len([e for e in core._read_ledger(store) if e["kind"] == "gate_answer"]) == 1
    assert len(store.read_index()["tickets"]) == 1


@pytest.mark.parametrize("invented", [False, True])
def test_assertion_uses_original_without_manual_output(soulrun, agent, invented):
    graph = {"Ask": {"next": ["After"]}, "After": {"next": ["End"]}, "End": {}}
    fn = {"step1": "sys.io.input('Which text?') -> note", "step2": """sys.assert('note == "brief"')"""}
    core, store = start(soulrun, agent, graph, {"Ask": fn, "After": {"step1": "Report."}}, ["Ask", "After"])
    path = store.cache_dir
    q = open_menu(core, store, proposal(core.serve(path), 0, PROMPT, "local"))
    assert core.answer_gate(path, q, "brief")["status"] == "ANSWERED"
    p = final(core.serve(path))
    p["evidence"]["sys_assert_results"] = [
        {"step": "step2", "result": True, "context_snapshot": {"note": "other"} if invented else {}}
    ]
    result = submit(core, store, p)
    if invented:
        assert result["status"] == "REJECTED" and result["errors"][0]["code"] == "ASSERTION_RESULT_MISMATCH"
    else:
        assert result["status"] == "COMMITTED", result.get("errors")
        assert core.serve(path)["node"]["name"] == "After"
