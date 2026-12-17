"""Accepted inputs, assertion order and scoped calls, using only synthetic programs."""
from copy import deepcopy
import json

import pytest

from conftest import AISP_DOC, write_json
from helpers import HOST, commit, index, route_payload
from soulrun import host


@pytest.mark.parametrize(("expression", "expected"), [
    ("false && missing", False), ("true || missing", True), ("1 == true", False),
    ("0 != false", True), ("!false == true", True), ("n == 1.0 && n <= 1e1", True),
    ("false && missing || n == 1", True), ("value != null", True),
    ("text == 'a\\nb'", True), ("True == false", True),
])
def test_condition(expression, expected):
    parser = host.engine("lib.aisop_parse")
    data = {"n": 1, "value": [], "text": "a\nb", "True": False}
    assert parser.eval_expression(expression, data) is expected


@pytest.mark.parametrize("expression", [
    "true && missing", "true || (false && )", "1 && true", "!null", "missing",
    "n", "n.ok", "a == a", "obj != obj", "'a' < 'b'", "1 < false",
    "true || 9007199254740992 == 1", r"true || '\q' == 'q'", "false && 01 == 1",
])
def test_invalid_condition(expression):
    parser = host.engine("lib.aisop_parse")
    with pytest.raises(parser.ExpressionError):
        parser.eval_expression(expression, {"n": 1, "a": [], "obj": {}})


def start(soulrun, agent, graphs, functions, path):
    skill = agent / "aisp" / "demo_aisp"
    doc = deepcopy(AISP_DOC)
    doc[0]["content"]["axiom_0"] = "Human_Sovereignty_and_Wellbeing"
    doc[1]["content"].update(
        instruction="STRICTLY OBEY aisp_contract; its non_negotiable rules are inviolable; then RUN aisop.main",
        aisop=graphs, functions=functions,
    )
    write_json(skill / "aisp.aisop.json", doc)
    ctx = soulrun(user_message="Run the example.", session_id="test", aisp=skill, agent_dir=agent,
                  soulrun_cache_dir=agent.parent / "cache", **HOST)
    core = host.engine("lib.engine_core")
    assert commit(soulrun, ctx, route_payload(core.serve(ctx.cache_dir), "demo_aisp"))["status"] == "COMMITTED"
    setup = core.serve(ctx.cache_dir)
    if (setup.get("node") or {}).get("name") == "Router.cache-setup":
        payload = setup["payload_skeleton"]
        payload.update(output=" > ".join(path), outer_nodes_in_path=path, user_summary="Planned the synthetic steps.")
        assert commit(soulrun, ctx, payload, "Router.cache-setup")["status"] == "COMMITTED"
    return ctx, core


def work(frame, output):
    payload = frame["payload_skeleton"]
    payload.pop("gate", None)
    payload.pop("next_hint", None)
    payload.update(status="PASS", output=output, user_summary="Synthetic step completed.",
                   steps=dict(done=frame["node_facts"]["step_keys"], remaining=[], not_applicable=[]),
                   user_messages=[], user_message=dict(has=False, items=[], not_applicable=[], none_reason="Internal work."),
                   evidence=dict(tool_calls=[], sys_assert_results=[], sources=[], artifacts=[]))
    return payload


@pytest.mark.parametrize("mode", [
    "short", "false", "true", "claimed", "missing", "false-menu", "forged", "unknown",
    "trailing", "wrong-error", "unbound", "numeric", "missing-gate", "plain",
    "omit-assertion", "duplicate", "skip-call", "partial-snapshot", "empty-snapshot", "interrupted",
    "unbound-menu", "numeric-denied",
])
def test_precondition(soulrun, agent, mode, monkeypatch):
    expr = "other" if mode in ("unbound", "unbound-menu") else "checks.active && checks.ok == true"
    operation = {"step1": f"sys.assert(\"{expr}\", 'Not ready')", "step2": "sys.io.confirm('Proceed?')",
                 "step3": "Report the decision.", "on_error": {"assertion_error": "Decline"},
                 "output_mapping": "checks"}
    if mode == "plain":
        operation["step2"] = "Record the result."
    functions = {"Begin": {"step1": "Gather the facts.", "output_mapping": "checks"},
                 "Decide": operation, "Decline": {"step1": "Report without acting."}}
    graph = "graph TD\n    Begin[Begin] --> Decide[Decide] --> End((End))\n    Decline[Decline] --> End"
    ctx, core = start(soulrun, agent, {"main": graph}, functions, ["Begin", "Decide"])
    data = {"active": mode != "short"}
    if mode not in ("short", "missing"):
        data["ok"] = mode in ("true", "missing-gate", "partial-snapshot", "skip-call")
    if mode == "partial-snapshot":
        data["unrelated"] = "not needed"
    if mode in ("numeric", "numeric-denied"):
        data["ok"] = 1
    assert commit(soulrun, ctx, work(core.serve(ctx.cache_dir), data), "Begin")["status"] == "COMMITTED"
    frame = core.serve(ctx.cache_dir)
    assert frame["node"]["name"] == "Decide"
    p = work(frame, {"invalid": True})
    p.update(status="FAIL", error_type="assertion_error",
             steps=dict(done=["step1"], remaining=["step2", "step3"], not_applicable=[]))
    snapshot = {"checks": dict(data)}
    if mode == "partial-snapshot":
        del snapshot["checks"]["unrelated"]
    if mode == "empty-snapshot":
        snapshot = {}
    if mode == "forged":
        snapshot["checks"]["ok"] = True
    if mode == "unknown":
        snapshot["checks"]["ok"] = False
        snapshot["checks"]["active"] = False
    if mode in ("unbound", "unbound-menu"):
        snapshot["other"] = mode == "unbound-menu"
    if mode == "trailing":
        p["steps"].update(done=["step1", "step2"], remaining=["step3"])
    if mode == "wrong-error":
        p["error_type"] = "command_error"
    menu = mode in ("true", "false-menu", "forged", "numeric", "omit-assertion", "skip-call", "partial-snapshot",
                    "unbound-menu")
    result = mode in ("true", "claimed", "forged", "numeric", "missing-gate", "partial-snapshot", "skip-call",
                      "unbound-menu")
    p["evidence"]["sys_assert_results"] = [
        dict(step="step1", expression=expr, result=result, context_snapshot=snapshot)]
    p["evidence"]["tool_calls"] = [dict(step="step1", sys_call="sys.assert", tool="sys.assert", purpose="Check.")]
    if mode == "duplicate":
        p["evidence"]["sys_assert_results"].insert(0, dict(p["evidence"]["sys_assert_results"][0], result=True))
    if mode == "omit-assertion":
        p["steps"].update(done=[], not_applicable=["step1"])
        p["evidence"].update(tool_calls=[], sys_assert_results=[])
    if mode == "skip-call":
        p["steps"].update(done=["step1", "step2"], remaining=["step3"])
    if menu:
        p.pop("error_type")
        p.update(status="PARTIAL", gate=dict(question="Proceed?", closing="Choose.", recommendation="go",
                 advice="Only if intended.", explanation="Synthetic operation.",
                 options=[dict(kind="execute", intent="go", label="Continue"),
                          dict(kind="cancel", intent="cancel", label="Cancel")]))
    if mode == "interrupted":
        store = core.RunStore(ctx.cache_dir)
        original = core._write_index
        observation = host.engine("lib.write_observation")
        raw = json.dumps(p)

        def stop(active, state):
            if state["nodes"].get("Decide", {}).get("status") == "FAILED":
                raise OSError("Synthetic precondition interruption.")
            return original(active, state)

        with monkeypatch.context() as patch, observation.suboperation("node_commit", store.cache_dir):
            patch.setattr(core, "_write_index", stop)
            observation.bind_request(node="Decide", agent_ticket=None, interpretation=False, payload_text=raw)
            with pytest.raises(OSError, match="precondition interruption"):
                core.commit(ctx.cache_dir, "Decide", raw)
        before = store.read_index()
        cache = store.node_cache_path(before["program"]["name"], "Decide", 1)
        original_cache = cache.read_bytes()
        assert before["current"]["name"] == "Decide"
        monkeypatch.setenv("SOULBOT_RESUME_INTERRUPTED_RUNS", "1")
        for _ in range(2):
            assert core.serve(ctx.cache_dir)["node"]["name"] == "Decline"
        after = store.read_index()
        assert after["completed"].count({"name": "Decide", "visit": 1}) == 1
        assert not after["gate"]["history"] and after["context"]["checks"] == data
        assert cache.read_bytes() == original_cache
        return
    reply = commit(soulrun, ctx, p, "Decide")
    state = index(ctx.cache_dir)
    if mode in ("true", "partial-snapshot"):
        assert state["gate"]["history"] and reply["status"] == "WAITING_USER", reply
    else:
        assert not state["gate"]["history"]
        if mode in ("short", "false", "plain", "numeric-denied"):
            assert reply["status"] == "COMMITTED", reply
            assert core.serve(ctx.cache_dir)["node"]["name"] == "Decline"
            assert state["context"]["checks"] == data
        elif mode == "unbound-menu":
            assert reply["status"] == "REJECTED"
            assert reply["errors"][0]["code"] == "ASSERTION_RESULT_MISMATCH"
            assert state["current"]["name"] == "Decide"
        else:
            assert reply["status"] != "COMMITTED" and reply["errors"], reply
            assert state["current"]["name"] == "Decide"


def scoped_program(soulrun, agent, caller, child, *, retry=False):
    graphs = {"main": "graph TD\n    Seed[Seed] --> Older[Old] --> Fresh[New] --> Call[Call] --> After[After] --> E((End))",
              "detail": "graph TD\n    Inspect[Inspect] --> Finish((Done))"}
    functions = {
        "Seed": {"step1": "Keep an unrelated value.", "output_mapping": "outside"},
        "Older": {"step1": "First assignment.", "output_mapping": "item"},
        "Fresh": {"step1": "Latest assignment.", "output_mapping": "item"},
        "Call": {"step1": "RUN aisop.detail -> answer", "context_filter": caller},
        "Inspect": {"step1": "Use only the selected item.", "context_filter": child},
        "After": {"step1": "Summarize."},
    }
    if retry:
        graphs["main"] = ("graph TD\n    Seed[Seed] --> Older[Old] --> Call[Call] --> After[After]"
                          "\n    After -->|again| Fresh[New] --> Call\n    After -->|done| E((End))")
        return start(soulrun, agent, graphs, functions, ["Seed", "Older", "Call", "After"])
    return start(soulrun, agent, graphs, functions, ["Seed", "Older", "Fresh", "Call", "After"])


def test_revised_mapping_is_local_to_each_parent_visit(soulrun, agent):
    ctx, core = scoped_program(soulrun, agent, {"include": ["item"]}, {"include": ["item"]}, retry=True)
    path = ctx.cache_dir

    def step(name, output, hint=None):
        frame = core.serve(path)
        assert frame["node"]["name"] == name
        payload = work(frame, output)
        if hint:
            payload["next_hint"] = hint
        reply = core.commit(path, name, json.dumps(payload))
        assert reply["status"] == "COMMITTED", reply.get("errors")

    step("Seed", "Excluded.")
    for number, producer in enumerate(["Older", "Fresh"], 1):
        step(producer, {"round": number})
        frame = core.serve(path)
        assert frame["frame"]["parent_visit"] == number
        assert frame["input_authority"]["module_inputs"] == {"item": {"round": number}}
        assert frame["frame"]["module_input_source"]["producers"]["item"]["node"] == producer
        step("Call/detail.Inspect", "Checked.")
        step("Call", "Done.")
        step("After", "Next.", "Fresh" if number == 1 else "E")


@pytest.mark.parametrize("case", ["newest", "narrow", "exclude", "null", "missing", "bad-source",
                                  "no-intersection", "forbidden-ref", "partial", "wrong-index", "changed-after-serve"])
def test_filtered_call(soulrun, agent, case):
    caller = {"include": ["item"]}
    if case in ("narrow", "exclude"):
        caller["include"].append("outside")
    if case == "partial":
        caller["include"].append("optional")
    child = {"include": ["item"]}
    if case == "exclude":
        child = {"exclude": ["outside"]}
    if case == "partial":
        child = {"include": ["item", "optional"]}
    if case == "missing":
        caller = child = {"include": ["unavailable"]}
    if case == "no-intersection":
        child = {"include": ["outside"]}
    ctx, core = scoped_program(soulrun, agent, caller, child)
    path = ctx.cache_dir
    value = None if case == "null" else {"n": [0, False, "current"]}
    for name, output in [("Seed", "outside-only"), ("Older", "superseded"), ("Fresh", value)]:
        frame = core.serve(path)
        assert frame["node"]["name"] == name, frame.get("run")
        payload = work(frame, output)
        payload["user_summary"] = "Unfiltered summary."
        assert core.commit(path, name, json.dumps(payload))["status"] == "COMMITTED"
    store = core.RunStore(path)
    if case == "bad-source":
        source = next(store.cache_dir.glob("*.Fresh.json"))
        source.write_bytes(source.read_bytes() + b" ")
    if case == "wrong-index":
        data = index(path)
        data["context"]["item"] = {"n": "superseded"}
        write_json(store.cache_dir / "_index.json", data)
    if case in ("missing", "no-intersection", "bad-source", "wrong-index"):
        with pytest.raises(core.EngineError) as exc:
            core.serve(path)
        assert exc.value.code == ("HOST_MODULE_INPUTS_SOURCE" if case in ("bad-source", "wrong-index")
                                  else "HOST_MODULE_INPUTS_FILTERED")
        assert not store.manifest_path("Call").exists()
        return
    for _ in range(2):
        frame = core.serve(path)
        assert frame["node"]["name"] == "Call/detail.Inspect"
        auth = frame["input_authority"]
        assert auth["module_inputs"] == {"item": value}
        assert auth["context"] == {} and not auth["input_refs"]
        assert auth["user_message"] is None and auth["prev_node_summary"] is None
        assert "outside-only" not in str(frame) and "superseded" not in str(frame)
        assert core.list_inputs(path)["total"] == 0
        with pytest.raises(core.EngineError):
            core.read_input(path, "Seed@1")
    if case == "changed-after-serve":
        source = next(store.cache_dir.glob("*.Fresh.json"))
        source.write_bytes(source.read_bytes() + b" ")
        with pytest.raises(core.EngineError) as exc:
            core.serve(path)
        assert exc.value.code == "HOST_MODULE_INPUTS_SOURCE"
        rejected = core.commit(path, frame["node"]["name"], json.dumps(work(frame, "Cannot accept.")))
        assert rejected["errors"][0]["code"] == "HOST_MODULE_INPUTS_SOURCE"
        assert not index(path)["nodes"][frame["node"]["name"]]["cache_sha256"]
        return
    if case == "forbidden-ref":
        forged = work(frame, {"v": {"@ref": "input:Seed@1#output"}})
        refused = commit(soulrun, ctx, forged, frame["node"]["name"])
        assert refused["status"] == "REJECTED" and refused["errors"][0]["code"] == "REF_TARGET_INVALID"
    assert commit(soulrun, ctx, work(frame, "Inspected."), frame["node"]["name"])["status"] == "COMMITTED"
    parent = core.serve(path)
    assert parent["node"]["name"] == "Call"
    authority = parent["input_authority"]
    assert set(authority["context"]) == {"item", *({"outside"} if case in ("narrow", "exclude") else set())}
    assert not authority["input_refs"] and authority["prev_node_summary"] is None
    assert core.list_inputs(path)["total"] == 0
    assert commit(soulrun, ctx, work(parent, "Returned."), "Call")["status"] == "COMMITTED"
    assert core.serve(path)["input_authority"]["context"] == {"item": value, "outside": "outside-only"}


@pytest.mark.parametrize("bad", [None, {}, {"include": "item"}, {"include": [None]}, {"include": ["item", "item"]},
                                 {"include": ["item"], "exclude": []}, {"other": ["item"]}])
def test_invalid_filters_do_not_enable_the_program(soulrun, agent, bad):
    ctx, core = scoped_program(soulrun, agent, {"include": ["item"]}, bad)
    assert index(ctx.cache_dir)["run_state"] == "FAILED"
    assert any(r["code"] == "UNSUPPORTED_RESERVED_KEY" and r["severity"] == "FATAL"
               for r in index(ctx.cache_dir)["program"]["checks"])
