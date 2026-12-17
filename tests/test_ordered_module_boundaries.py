"""No question can stand in for a delegation or a separate authored stop."""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from conftest import AIAP_DOC, write_json
from helpers import QUESTION, route_payload
from soulrun import host
from test_refusal_and_typed_input import start
from test_same_node_gate_sources import final, open_menu, proposal, submit

INPUT = "sys.io.input('First?') -> text"
SECOND = "sys.io.confirm('Second?')"
THIRD = "sys.io.confirm('Third?')"
DELEGATE = "RUN aisop.child"


def module(soulrun, agent, steps):
    graph = {"Mod": {"next": ["After"], "delegate_to": "child"}, "After": {"next": ["End"]}, "End": {}}
    doc = deepcopy(AIAP_DOC)
    doc[0]["content"].update(protocol="AISOP V1.0.0", flow_format="jsonflow")
    doc[1]["content"].update(
        instruction="RUN aisop.main", aisop={"main": graph, "child": {"C1": {"next": ["CEnd"]}, "CEnd": {}}},
        functions={"Mod": {f"step{i}": s for i, s in enumerate(steps, 1)},
                   "C1": {"step1": "Work."}, "After": {"step1": "Report."}})
    pkg = agent / "aiap/demo_aiap"
    write_json(pkg / "main.aisop.json", doc)
    ctx = soulrun(user_message=QUESTION, agent_dir=agent, aiap=pkg, session_id="ordered", channel="cli",
                  model="offline", host_tools={"agent": False}, host_fences=(), soulrun_cache_dir=agent / "cache")
    c = host.engine("lib.engine_core")
    path = Path(ctx.cache_dir)
    assert c.commit(path, "Router.match", json.dumps(route_payload(c.serve(path), "demo_aiap")))["status"] == "COMMITTED"
    p = c.serve(path)["payload_skeleton"]
    p.update(output="Mod > After", outer_nodes_in_path=["Mod", "After"], user_summary="Plan.")
    assert c.commit(path, "Router.cache-setup", json.dumps(p))["status"] == "COMMITTED"
    return c, c.RunStore(path)


@pytest.mark.parametrize("steps", [(INPUT, SECOND, DELEGATE), (DELEGATE, INPUT, SECOND), (INPUT, DELEGATE, SECOND, THIRD), (INPUT, SECOND, DELEGATE, THIRD), (INPUT, DELEGATE, SECOND),
                                   (INPUT, "Compare.", SECOND), ("Check.", DELEGATE, INPUT, SECOND)])
def test_ordered_delegation(soulrun, agent, steps):
    core, store = module(soulrun, agent, steps)
    path = store.cache_dir
    split = steps.index(DELEGATE) if DELEGATE in steps else 0
    keys = [f"step{i}" for i in range(1, len(steps) + 1)]
    questions = []

    def enter(frame):
        p = final(frame)
        p.update(status="PARTIAL", module_control={"action": "enter"},
                 steps={"done": keys[:split], "remaining": keys[split:], "not_applicable": []})
        return core.commit(path, "Mod", json.dumps(p))

    def ask(i):
        frame = core.serve(path)
        text = steps[i].split("'")[1]
        assert frame["gate"]["prompt_text"] == text
        if i < split:
            assert frame["payload_skeleton"]["steps"]["remaining"] == keys[i:]
        p = proposal(frame, i, text, f"go{i}")
        p.pop("module_control", None)
        result = core.commit(path, "Mod", json.dumps(p))
        assert result["status"] == "WAITING_USER", result.get("errors")
        q = result["gate"]["question_id"]
        assert core.mark_delivered(path, q)["status"] == "DELIVERED"
        assert core.answer_gate(path, q, "1")["status"] == "ANSWERED"
        assert q not in questions
        questions.append(q)

    for i in range(split):
        if steps[i] in (INPUT, SECOND, THIRD):
            ask(i)
            if i + 1 < split:
                assert enter(core.serve(path))["status"] == "REJECTED"
                assert not store.manifest_path("Mod").exists()
    if split:
        result = enter(core.serve(path))
        assert result["status"] == "COMMITTED", result.get("errors")
    frame = core.serve(path)
    assert frame["node"]["name"] == "Mod/child.C1"
    assert core.commit(path, "Mod/child.C1", json.dumps(final(frame)))["status"] == "COMMITTED"
    assert core.serve(path)["node"]["name"] == "Mod"
    manifest = store.manifest_path("Mod")
    snapshot = manifest.read_bytes(), manifest.stat().st_mtime_ns
    for i in range(split, len(steps)):
        if steps[i] in (INPUT, SECOND, THIRD):
            assert core.serve(path)["node"]["name"] == "Mod"
            ask(i)
    assert snapshot == (manifest.read_bytes(), manifest.stat().st_mtime_ns)
    assert core.commit(path, "Mod", json.dumps(final(core.serve(path))))["status"] == "COMMITTED"
    assert core.serve(path)["node"]["name"] == "After"
    events = core._read_ledger(store)
    assert [e["question_id"] for e in events if e["kind"] == "gate_answer"] == questions
    assert sum(e["kind"] == "commit" and e["node"] == "Mod/child.C1" for e in events) == 1


@pytest.mark.parametrize("extra,stops", [({"user_gate": True}, (0, 2)),
                                          ({"step2": "Ask the user which format is preferred."}, (0, 1, 2)),
                                          ({"step1": "sys.io.input('请用户提供文件名') -> text"}, (0, 2))])
def test_distinct_steps_are_not_folded(soulrun, agent, extra, stops):
    graph = {"Ask": {"next": ["After"]}, "After": {"next": ["End"]}, "End": {}}
    func = {"step1": INPUT, "step2": "Compare.", "step3": SECOND, **extra}
    core, store = start(soulrun, agent, graph, {"Ask": func, "After": {"step1": "Report."}}, ["Ask", "After"])
    for i in stops:
        frame = core.serve(store.cache_dir)
        assert frame["gate"]["required"]
        if i == 1:
            assert frame["gate"]["source"] == "advisory_text"
            assert submit(core, store, proposal(frame, 2, "Second?", "skip"))["status"] == "REJECTED"
        else:
            assert frame["gate"]["prompt_text"] == func[f"step{i+1}"].split("'")[1]
        q = open_menu(core, store, proposal(frame, i, frame["gate"]["prompt_text"] or "Which format?", f"do{i}"))
        assert core.answer_gate(store.cache_dir, q, "1")["status"] == "ANSWERED"
    assert submit(core, store, final(core.serve(store.cache_dir)))["status"] == "COMMITTED"
    assert len(store.read_index()["tickets"]) == len(stops)
