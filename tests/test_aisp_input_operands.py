"""Preserve the authored input stop and the exact data checked before a confirmation."""
from copy import deepcopy

import pytest

from helpers import HOST, commit
from soulrun import host
from test_literal_input_authority import TEXT
from test_same_node_gate_sources import proposal
from test_scoped_assertions import start, work


@pytest.mark.parametrize("fault", ["question", "early", "late", "reversed", "second"])
def test_refuse_wrong_stop_before_opening_input(soulrun, agent, fault):
    title = "Which text?"
    fn = {"step1": "Prepare.", "step2": f"sys.io.input('{title}') -> note", "step3": "Read."}
    if fault == "second":
        fn["step1"] = f"sys.io.confirm('{title}')"
    graph = {"main": "graph TD\n    Ask[Ask] --> End((End))"}
    ctx, core = start(soulrun, agent, graph, {"Ask": fn}, ["Ask"])
    path = ctx.cache_dir
    store = core.RunStore(path)
    prior = []
    if fault == "second":
        first = proposal(core.serve(path), 0, title, "proceed")
        one = commit(soulrun, ctx, first, "Ask")["gate"]["question_id"]
        old_menu = (store.public_dir / f"menu.{one}.txt").read_text(encoding="utf-8")
        host.after_turn(path, old_menu)
        assert core.answer_gate(path, one, "1")["status"] == "ANSWERED"
        prior.append(one)

    valid = proposal(core.serve(path), 1, title, "type")
    valid["gate"]["explanation"] = "请输入文字。"
    bad = deepcopy(valid)
    if fault == "question":
        bad["gate"]["question"] = "请输入文字。"
    elif fault == "early":
        bad["steps"].update(done=[], remaining=["step1", "step2", "step3"])
    elif fault == "late":
        bad["steps"].update(done=["step1", "step2"], remaining=["step3"])
    else:
        bad["steps"]["remaining"].reverse()
    tickets = store.read_index()["tickets"]
    result = commit(soulrun, ctx, bad, "Ask")
    assert result["status"] == "REJECTED"
    assert result["errors"][0]["code"] == "HUMAN_REPLY_BINDING_INVALID"
    assert store.read_index()["tickets"] == tickets
    result = commit(soulrun, ctx, valid, "Ask")
    assert result["status"] == "WAITING_USER", result.get("errors")
    q = result["gate"]["question_id"]
    if prior:
        assert q != one
        host.after_turn(path, old_menu)
        assert not store.read_json(store.gate_path(q))["delivered_at"]
        assert core.answer_gate(path, one, "1")["errors"][0]["code"] == "GATE_MISMATCH"
    menu = (store.public_dir / f"menu.{q}.txt").read_text(encoding="utf-8")
    assert title in menu and valid["gate"]["explanation"] in menu
    host.after_turn(path, menu)
    reply = soulrun(user_message=TEXT, session_id="test", aisp=agent / "aisp/demo_aisp",
                    agent_dir=agent, soulrun_cache_dir=agent.parent / "cache", **HOST)
    assert reply.entry_mode == "resume"
    assert store.read_json(store.gate_path(q))["answered_by"] == "host:chat"
    assert core.serve(path)["input_authority"]["node_local_bindings"] == {"note": TEXT}
    assert [e["question_id"] for e in core._read_ledger(store) if e["kind"] == "gate_answer"] == prior + [q]


@pytest.mark.parametrize("size,case", [
    (299, "exact"), (300, "exact"), (499, "exact"), (500, "exact"), (4096, "exact"),
    (300, "whitespace"), (500, "invented"), (500, "reference"), (500, "bad-target"),
])
def test_confirmation_uses_exact_operands_not_summary_or_supplied_snapshot(soulrun, agent, size, case):
    expr = "facts.original == facts.shown"
    functions = {
        "Begin": {"step1": "Gather facts.", "output_mapping": "facts"},
        "Decide": {"step1": f"sys.assert(\"{expr}\", 'Mismatch')", "step2": "sys.io.confirm('Proceed?')",
                   "step3": "Report.", "on_error": {"assertion_error": "Decline"}},
        "Decline": {"step1": "Report without acting."},
    }
    graph = "graph TD\n    Begin[Begin] --> Decide[Decide] --> End((End))\n    Decline[Decline] --> End"
    ctx, core = start(soulrun, agent, {"main": graph}, functions, ["Begin", "Decide"])
    store = core.RunStore(ctx.cache_dir)
    raw = "A\r\n" + "字" * (size - 4) + "."
    assert len(raw) == size
    data = dict(original=raw, shown=raw, extra=raw)
    if case == "whitespace":
        data["shown"] = raw.replace("\r\n", "  ")
    elif case == "reference":
        data["shown"] = {"@ref": "host:report", "@value": raw}
    elif case == "bad-target":
        data["shown"] = {"@ref": "host:unknown", "@value": raw}
    payload = work(core.serve(ctx.cache_dir), deepcopy(data))
    payload["user_summary"] = raw
    result = commit(soulrun, ctx, payload, "Begin")
    if case == "bad-target":
        assert result["status"] == "REJECTED" and result["errors"][0]["code"] == "REF_TARGET_INVALID"
        assert not store.read_index()["tickets"]
        return
    assert result["status"] == "COMMITTED", result.get("errors")
    index = store.read_index()
    facts = index["context"]["facts"]
    assert facts["original"] == raw
    if case == "reference":
        assert facts["shown"]["@ref"] == "host:report"
    else:
        assert facts["shown"] == data["shown"]
    if size < 300:
        assert facts["extra"] == raw
    else:
        assert facts["extra"]["@ref"] == "host:report"
    cache = store.read_json(store.node_cache_path(index["program"]["name"], "Begin", 1))
    notes = cache["machine"]["engine_anomalies"]
    assert any(n["code"] == "OUTPUT_VALUE_INLINE_OVER_LIMIT" for n in notes) == (size >= 500)

    frame = core.serve(ctx.cache_dir)
    offer = proposal(frame, 1, "Proceed?", "go")
    claimed = raw[:-1] + "!" if case == "invented" else raw
    evidence = work(frame, None)["evidence"]
    evidence["sys_assert_results"] = [dict(step="step1", expression=expr, result=True,
                                           context_snapshot={"facts": {"original": claimed, "shown": claimed}})]
    evidence["tool_calls"] = [dict(step="step1", sys_call="sys.assert", tool="sys.assert", purpose="Check equality.")]
    offer["evidence"] = evidence
    result = commit(soulrun, ctx, offer, "Decide")
    if case == "exact":
        assert result["status"] == "WAITING_USER", result.get("errors")
        assert not store.read_json(store.gate_path(result["gate"]["question_id"]))["delivered_at"]
    else:
        assert result["status"] == "REJECTED"
        assert result["errors"][0]["code"] == "ASSERTION_RESULT_MISMATCH"
        assert not store.read_index()["tickets"]


@pytest.mark.parametrize("position", [1, 2])
def test_pending_confirmation_guidance(soulrun, agent, position):
    title = "Proceed?"
    fn = {"step1": "Prepare.", "step2": "Record.", "step3": "Finish."}
    fn[f"step{position}"] = f"sys.io.confirm('{title}')"
    ctx, core = start(soulrun, agent, {"main": "graph TD\n    Ask[Ask] --> End((End))"}, {"Ask": fn}, ["Ask"])
    frame = core.serve(ctx.cache_dir)
    assert frame["gate"]["required"] and frame["gate"]["kind"] == "confirm"
    assert any("pending confirmation" in rule and "steps.remaining" in rule and "steps.done" in rule
               for rule in frame["payload_rules"])
    offer = proposal(frame, position - 1, title, "continue")
    result = commit(soulrun, ctx, offer, "Ask")
    assert result["status"] == "WAITING_USER"
    q = result["gate"]["question_id"]
    store = core.RunStore(ctx.cache_dir)
    host.after_turn(ctx.cache_dir, (store.public_dir / f"menu.{q}.txt").read_text(encoding="utf-8"))
    assert core.answer_gate(ctx.cache_dir, q, "1")["status"] == "ANSWERED"
    assert not any("pending confirmation" in rule for rule in core.serve(ctx.cache_dir)["payload_rules"])
