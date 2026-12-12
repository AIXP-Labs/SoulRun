import json

import pytest

from conftest import AIAP_DOC, write_json
from helpers import HOST, QUESTION, commit, index, route_payload


@pytest.mark.parametrize("target_type, syntax", [
    ("nested", "receiver"), ("nested", "run"), ("nested", "label"), ("nested", "after-label"),
    ("nested", "after-run"), ("local", "run"), ("undeclared", "run")
])
def test_unresolved_declared_nested_aiap_stops_before_business_dispatch(soulrun, agent, target_type, syntax):
    from soulrun import host

    program = agent / "aiap" / "demo_aiap"
    document = json.loads(json.dumps(AIAP_DOC))
    user = document[1]["content"]
    user["instruction"] = "RUN aisop.main"
    call_label = {"label": "[aisop.component]", "after-label": "[aisop.local]"}.get(syntax, "[Call]")
    user["aisop"]["main"] = f"graph TD\n Call{call_label} --> endNode((End))\n Call -.-> Recovery\n Recovery --> endNode"
    step = {"receiver": "RUN aisop.component -> child", "run": "RUN aisop.component",
            "label": "Prepare.", "after-label": "RUN aisop.component",
            "after-run": "RUN aisop.local"}[syntax]
    user["functions"] = {
        "Call": {"step1": step},
        "Recovery": {"step1": "Report a recovery."},
    }
    if syntax == "after-run":
        user["functions"]["Call"]["step2"] = "RUN aisop.component"
    if syntax in {"after-label", "after-run"}:
        write_json(program / "local.aisop.json", AIAP_DOC)
    write_json(program / "main.aisop.json", document)
    if target_type != "undeclared":
        (program / "AIAP.md").write_text(
            "---\nname: Demo\nsub_aiaps:\n  - name: component\n    path: ./component/\n"
            "    version: '1.2.3'\n    pipeline_position: 1\n---\n",
            encoding="utf-8",
        )
        write_json(program / "component" / "main.aisop.json", AIAP_DOC)
    if target_type == "local":
        write_json(program / "component.aisop.json", AIAP_DOC)

    core = host.engine("lib.engine_core")
    ctx = soulrun(user_message=QUESTION, aiap=program, **HOST)
    router = core.serve(ctx.cache_dir)
    response = commit(soulrun, ctx, route_payload(router, "demo_aiap"))
    assert response["status"] == "COMMITTED"
    setup = core.serve(ctx.cache_dir)
    payload = setup["payload_skeleton"]
    payload.update(output="Call", outer_nodes_in_path=["Call"], user_summary="Planned a single node.")
    assert commit(soulrun, ctx, payload, "Router.cache-setup")["status"] == "COMMITTED"
    reply = core.serve(ctx.cache_dir)
    after = index(ctx.cache_dir)
    if target_type == "nested":
        assert reply["run"]["state"] == "FAILED" and reply["node"] is None and reply["steps"] == []
        termination = after["run_termination"]
        assert termination["reason"] == "MODULE_CROSS_PROGRAM_UNSUPPORTED: Call requires nested AIAP 'component'"
        assert termination["resume_prohibited"]
        assert not after["call_stack"] and not any(row["name"] == "Call" for row in after["completed"])
        assert not any(row.get("serves") for key, row in after["nodes"].items() if key.startswith("Call"))
        if syntax in {"run", "label"}:
            assert any(c["code"] == "MODULE_TARGET_UNRESOLVED" and c["severity"] == "WARN"
                       for c in after["program"]["checks"])
    elif target_type == "local":
        assert reply["node"]["name"] == "Call/component.Start"
    else:
        assert reply["node"]["name"] == "Call"
        assert any(r["code"] == "MODULE_UNRESOLVED_INLINE" for r in after["anomalies_summary"])


def test_nested_stop_revokes_published_dispatch_tickets(soulrun, agent):
    from soulrun import host

    folder = agent / "aiap" / "demo_aiap"
    document = json.loads(json.dumps(AIAP_DOC))
    user = document[1]["content"]
    user["aisop"]["main"] = "graph TD\n Call[aisop.component] --> endNode((End))"
    user["functions"] = {"Call": {"step1": "Prepare."}}
    write_json(folder / "main.aisop.json", document)
    (folder / "AIAP.md").write_text(
        "---\nsub_aiaps:\n  - name: component\n    path: ./component/\n---\n", encoding="utf-8"
    )
    core = host.engine("lib.engine_core")
    loader = host.engine("lib.program_loader")
    ctx = soulrun(user_message=QUESTION, aiap=folder, **HOST)
    store = core.RunStore(ctx.cache_dir)
    state = store.read_index()
    state["catalog"] = [loader.business_entry("Call", 2)]
    state["current"] = {"name": "Call", "visit": 1}
    claimed = {"ticket": "d1-abcdef12", "state": "CLAIMED"}
    issued = {"ticket": "d2-abcdef12", "state": "ISSUED"}
    state["nodes"] = {
        core._node_key("Call", 1): dict(store.new_node_entry(1), dispatch=claimed),
        core._node_key("Earlier", 1): dict(store.new_node_entry(1), dispatch=issued),
    }
    for item in (claimed, issued):
        store.write_json_once(store.dispatch_path(item["ticket"]), item)

    assert core._open_frames(store, state, loader.load_program(folder))
    assert state["run_state"] == "FAILED"
    reason = state["run_termination"]["reason"]
    assert reason.startswith("MODULE_CROSS_PROGRAM_UNSUPPORTED:")
    for item in (claimed, issued):
        assert item["state"] == "ABANDONED" and item["closed_reason"] == reason
        assert store.read_json(store.dispatch_path(item["ticket"]))["state"] == "ABANDONED"
    assert state["call_stack"] == []
