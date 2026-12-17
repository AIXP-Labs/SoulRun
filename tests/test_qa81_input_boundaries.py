"""Data, approval and a forced halt are distinct even on the same node."""
from copy import deepcopy
import hashlib
import json

import pytest

from test_literal_input_authority import PROMPT, TEXT, fixture
from test_ordered_module_boundaries import DELEGATE, INPUT, SECOND, module
from test_round7_line_f import DOUBT
from test_same_node_gate_sources import final, open_menu, proposal, submit


@pytest.mark.parametrize("raw", [" 2 ", " 02 ", "２", "  cancel  "])
def test_numbered_refusal_is_never_data(soulrun, agent, raw):
    core, store, qid = fixture(soulrun, agent, second=True)
    assert core.answer_gate(store.cache_dir, qid, raw)["status"] == "ROUTED"
    assert store.read_json(store.gate_path(qid))["resolution_kind"] == "cancel"
    assert not store.read_index()["nodes"].get("After", {}).get("serves")


@pytest.mark.parametrize("raw", ["+2", "-2", "1 and 2", "2, keep the original", "2\nextra", "000"])
def test_numeric_combinations_are_not_a_choice_or_literally_accepted(soulrun, agent, raw):
    core, store, q = fixture(soulrun, agent)
    original = store.read_json(store.gate_path(q))
    before = store.evidence_path.read_bytes()
    result = core.answer_gate(store.cache_dir, q, raw)
    assert result["status"] == "WAITING_USER" and result["reason"] == "INVALID_ANSWER"
    current = store.read_json(store.gate_path(q))
    retry = current["invalid_answers"][-1]
    assert retry["at"] and retry["text_original"] == raw and retry["text"] == raw.strip()
    assert current == dict(original, invalid_answers=[*original.get("invalid_answers", []), retry])
    assert store.read_index()["gate"]["history"][-1]["resolution_kind"] == "invalid_retry"
    assert before == store.evidence_path.read_bytes()
    assert store.read_index()["tickets"][0]["state"] == "READY"


def test_later_answer_does_not_replace_the_first_input(soulrun, agent):
    core, store, first = fixture(soulrun, agent, second=True)
    path = store.cache_dir
    assert core.answer_gate(path, first, TEXT)["status"] == "ANSWERED"
    frame = core.serve(path)
    assert frame["input_authority"]["node_local_bindings"] == {"note": TEXT}
    assert frame["gate"]["prompt_text"] == "Apply now?"
    second = open_menu(core, store, proposal(frame, 2, "Apply now?", "apply"))
    assert core.answer_gate(path, second, "1")["status"] == "ANSWERED"
    for _ in range(2):
        frame = core.serve(path)
        auth = frame["input_authority"]
        assert auth["gate_answer"]["question_id"] == second
        assert auth["gate_answer"]["chosen_intent"] == "apply"
        assert store.read_json(store.gate_path(first))["answer_text_original"] == TEXT
    assert submit(core, store, final(frame))["status"] == "COMMITTED"
    events = [e for e in core._read_ledger(store) if e["kind"] == "gate_answer"]
    assert [e["question_id"] for e in events] == [first, second]
    assert events[0]["answer_sha256"] == hashlib.sha256(TEXT.encode()).hexdigest()
    assert all(store.read_json(store.gate_path(q))["consumed_by_commit"] for q in (first, second))


def test_report_is_not_a_safety_pause(soulrun, agent):
    from test_refusal_and_typed_input import start

    graph = {"Ask": {"next": ["After"]}, "After": {"next": ["End"]}, "End": {}}
    fn = {"step1": f"sys.io.input('{PROMPT}') -> note", "step2": SECOND}
    core, store = start(soulrun, agent, graph, {"Ask": fn, "After": {"step1": "End."}}, ["Ask", "After"])
    path = store.cache_dir
    p = proposal(core.serve(path), 0, PROMPT, "local")
    p["hsaw_items"] = [dict(DOUBT, category="problem", disposition="REPORT", severity="low",
                            impact_classes=["cosmetic"], title="Spacing", description="Extra space.",
                            classification_rationale="Cosmetic only.")]
    qid = open_menu(core, store, p)
    assert store.read_json(store.gate_path(qid))["source"] == "sys_io_call"
    assert core.answer_gate(path, qid, TEXT)["status"] == "ANSWERED"
    fr = core.serve(path)
    assert fr["gate"]["prompt_text"] == "Second?"
    assert fr["input_authority"]["node_local_bindings"] == {"note": TEXT}
    assert submit(core, store, final(fr))["errors"][0]["code"] == "GATE_REQUIRED"
    q2 = open_menu(core, store, proposal(fr, 1, "Second?", "confirm"))
    assert core.answer_gate(path, q2, "1")["status"] == "ANSWERED"
    assert submit(core, store, final(core.serve(path)))["status"] == "COMMITTED"


def commit(core, store, name, p):
    return core.commit(store.cache_dir, name, json.dumps(p))


def enter(frame):
    p = final(frame)
    p.update(status="PARTIAL", module_control={"action": "enter"},
             steps={"done": ["step1"], "remaining": ["step2", "step3"], "not_applicable": []})
    return p


def test_module_doubt_before_one_question(soulrun, agent):
    core, store = module(soulrun, agent, (SECOND, DELEGATE, "Build."))
    path = store.cache_dir
    p = proposal(core.serve(path), 0, "Second?", "confirm")
    p.pop("gate")
    p["hsaw_items"] = [deepcopy(DOUBT)]
    result = commit(core, store, "Mod", p)
    assert result["status"] == "WAITING_USER", result.get("errors")
    q = result["gate"]["question_id"]
    assert store.read_json(store.gate_path(q))["source"] == "hsaw_doubt"
    assert core.mark_delivered(path, q)["status"] == "DELIVERED"
    assert core.answer_gate(path, q, "1")["status"] == "ANSWERED"
    frame = core.serve(path)
    assert frame["gate"]["prompt_text"] == "Second?"
    assert commit(core, store, "Mod", enter(frame))["errors"][0]["code"] == "GATE_REQUIRED"
    assert not store.manifest_path("Mod").exists()
    regular = proposal(frame, 0, "Second?", "confirm")
    result = commit(core, store, "Mod", regular)
    assert result["status"] == "WAITING_USER", result.get("errors")
    q2 = result["gate"]["question_id"]
    assert q != q2
    assert core.mark_delivered(path, q2)["status"] == "DELIVERED"
    assert core.answer_gate(path, q2, "1")["status"] == "ANSWERED"
    assert commit(core, store, "Mod", enter(core.serve(path)))["status"] == "COMMITTED"
    assert core.serve(path)["node"]["name"] == "Mod/child.C1"


@pytest.mark.parametrize("mode", ["ordinary", "hard", "error_route", "claimed", "invalid", "advisory"])
def test_after_module_failure(soulrun, agent, mode):
    core, store = module(soulrun, agent, (INPUT, DELEGATE, SECOND))
    path = store.cache_dir
    request = proposal(core.serve(path), 0, "First?", "local")
    pending = commit(core, store, "Mod", request)
    assert pending["status"] == "WAITING_USER"
    q = pending["gate"]["question_id"]
    assert core.mark_delivered(path, q)["status"] == "DELIVERED"
    assert core.answer_gate(path, q, "1")["status"] == "ANSWERED"
    assert commit(core, store, "Mod", enter(core.serve(path)))["status"] == "COMMITTED"
    assert commit(core, store, "Mod/child.C1", final(core.serve(path)))["status"] == "COMMITTED"
    fr = core.serve(path)
    assert fr["gate"]["prompt_text"] == "Second?"
    before = store.manifest_path("Mod").read_bytes()
    failure = final(fr)
    failure.update(status="FAIL", steps={"done": ["step1", "step2"], "remaining": [],
                                          "not_applicable": ["step3"]})
    if mode != "ordinary":
        failure["hsaw_items"] = [dict(DOUBT, disposition="HARD_FAIL", reversible=False)]
    if mode == "claimed":
        failure["steps"] = {"done": ["step1", "step2", "step3"], "remaining": [], "not_applicable": []}
    elif mode == "invalid":
        del failure["hsaw_items"][0]["category"]
    elif mode == "error_route":
        failure["error_type"] = "timeout"
    elif mode == "advisory":
        failure["hsaw_items"] = [dict(DOUBT, category="problem", severity="low", disposition="REPORT",
                                      impact_classes=["cosmetic"])]
    result = commit(core, store, "Mod", failure)
    if mode == "hard":
        assert result["status"] == "COMMITTED", result.get("errors")
        assert result["run_state"] == "FAILED"
        assert store.read_index()["run_termination"]["kind"] == "fatal"
        assert "HSAW HARD_FAIL" in store.read_index()["run_termination"]["reason"]
    else:
        expected = {"error_route": "HSAW_HARD_FAIL_STATUS", "invalid": "HSAW_ITEM_INVALID"}
        assert result["status"] == "REJECTED" and result["errors"][0]["code"] == expected.get(mode, "GATE_REQUIRED")
        assert core.serve(path)["gate"]["prompt_text"] == "Second?"
    assert len(store.read_index()["tickets"]) == 1
    assert not store.read_index()["nodes"].get("After", {}).get("serves")
    assert store.manifest_path("Mod").read_bytes() == before


@pytest.mark.parametrize("mode", ["none", "empty", "low"])
def test_pending_module_requires_gate_or_verified_freeze(soulrun, agent, mode):
    core, store = module(soulrun, agent, (SECOND, DELEGATE, "Build."))
    p = proposal(core.serve(store.cache_dir), 0, "Second?", "confirm")
    p.pop("gate")
    if mode == "empty":
        p["hsaw_items"] = []
    elif mode == "low":
        p["hsaw_items"] = [dict(DOUBT, category="problem", severity="low", disposition="REPORT",
                                impact_classes=["cosmetic"])]
    denied = commit(core, store, "Mod", p)
    assert denied["status"] == "REJECTED" and denied["errors"][0]["code"] == "MODULE_PREFIX_REQUIRED"
    assert not store.read_index()["tickets"] and not store.manifest_path("Mod").exists()


@pytest.mark.parametrize("done", [["step1", "step2", "step4"], ["step1"], ["step2"]])
def test_terminal_failure_retains_prefix_and_claims_nothing_after_gate(soulrun, agent, done):
    core, store = module(soulrun, agent, (INPUT, DELEGATE, SECOND, "Write the approved version."))
    path = store.cache_dir
    pending = commit(core, store, "Mod", proposal(core.serve(path), 0, "First?", "local"))
    assert pending["status"] == "WAITING_USER"
    q = pending["gate"]["question_id"]
    assert core.mark_delivered(path, q)["status"] == "DELIVERED"
    assert core.answer_gate(path, q, "1")["status"] == "ANSWERED"
    prefix = enter(core.serve(path))
    prefix["steps"]["remaining"].append("step4")
    assert commit(core, store, "Mod", prefix)["status"] == "COMMITTED"
    assert commit(core, store, "Mod/child.C1", final(core.serve(path)))["status"] == "COMMITTED"
    frame = core.serve(path)
    assert frame["gate"]["prompt_text"] == "Second?"
    before = store.manifest_path("Mod").read_bytes()
    payload = final(frame)
    payload.update(status="FAIL", hsaw_items=[dict(DOUBT, disposition="HARD_FAIL", reversible=False)])
    rest = [step for step in frame["node_facts"]["step_keys"] if step not in done]
    payload["steps"] = {"done": done, "not_applicable": rest, "remaining": []}
    result = commit(core, store, "Mod", payload)
    assert result["status"] == "REJECTED", result.get("run_state")
    assert result["errors"][0]["code"] == "GATE_REQUIRED"
    assert core.serve(path)["gate"]["prompt_text"] == "Second?"
    assert before == store.manifest_path("Mod").read_bytes()
    assert len(store.read_index()["tickets"]) == 1
