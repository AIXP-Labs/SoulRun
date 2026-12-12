"""Existing AISOP document diagnostics at the original native call boundary."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path

import pytest

from conftest import AIAP_DOC, write_json
from helpers import HOST, QUESTION, route_payload
from soulrun import host


def _program(name, *, call=False, protocol="AISOP V1.0.0"):
    document = deepcopy(AIAP_DOC)
    document[0]["content"].update(protocol=protocol, flow_format="jsonflow", loading_mode="normal")
    graph = {name: {"next": ["End"]}, "End": {}}
    functions = {name: {"step1": "Read local work."}}
    if call:
        graph[name].update(delegate_to="child", error="Handled")
        graph["Handled"] = {"next": ["End"]}
        functions[name].update(step1="RUN aisop.child", on_error={"module_metadata_invalid": "Handled"})
        functions["Handled"] = {"step1": "Record the native failure."}
    document[1]["content"].update(instruction="RUN aisop.main", aisop={"main": graph}, functions=functions)
    return document


def _break(document, problem):
    system, user = (role["content"] for role in document)
    if problem == "SYSTEM_MISSING_NAME":
        system.pop("name")
    elif problem == "AXIOM_0_INVALID":
        system["axiom_0"] = "Other"
    elif problem == "FLOW_FORMAT_INVALID":
        system["flow_format"] = "unsupported"
    elif problem == "USER_MISSING_INSTRUCTION":
        user.pop("instruction")
    elif problem == "FUNCTIONS_NOT_OBJECT":
        user["functions"] = []
    elif problem == "TASK_TYPE_INVALID:unused":
        user["aisop"]["unused"] = None
    elif problem == "LOADING_MODE_TYPE_INVALID":
        system.update(loading_mode=None, axiom_0="Also invalid")
    else:
        raise ValueError(problem)
    return document


def _route(soulrun, folder, tmp_path):
    ctx = soulrun(user_message=QUESTION, aiap=folder, session_id="external-document-metadata",
                  soulrun_cache_dir=tmp_path / "cache", channel="cli", **HOST)
    core = host.engine("lib.engine_core")
    store = core.RunStore(Path(ctx.cache_dir))
    served = core.serve(store.cache_dir)
    assert served["node"]["name"] == "Router.match"
    routed = core.commit(store.cache_dir, "Router.match", json.dumps(route_payload(served, "demo_aiap")))
    assert routed["status"] == "COMMITTED", routed
    return core, store


def _plan(core, store, node):
    served = core.serve(store.cache_dir)
    assert served["node"]["name"] == "Router.cache-setup"
    proposal = served["payload_skeleton"]
    proposal.update(output=node, outer_nodes_in_path=[node], user_summary="Plan the original caller.")
    result = core.commit(store.cache_dir, "Router.cache-setup", json.dumps(proposal))
    assert result["status"] == "COMMITTED", result


def _failed_cache(store, state):
    return store.node_cache_path(state["program"]["name"], "Call", 1)


@pytest.mark.parametrize("problem", [
    "SYSTEM_MISSING_NAME", "AXIOM_0_INVALID", "FLOW_FORMAT_INVALID", "USER_MISSING_INSTRUCTION",
    "FUNCTIONS_NOT_OBJECT", "LOADING_MODE_TYPE_INVALID",
])
def test_first_reached_fatal_document_uses_existing_native_error(soulrun, agent, tmp_path, problem):
    folder = agent / "aiap/demo_aiap"
    write_json(folder / "main.aisop.json", _program("Call", call=True))
    target = folder / "child.aisop.json"
    write_json(target, _break(_program("Inside"), problem))
    core, store = _route(soulrun, folder, tmp_path)
    assert store.read_index()["run_state"] == "RUNNING"
    _plan(core, store, "Call")
    assert core.serve(store.cache_dir)["node"]["name"] == "Handled"
    state = store.read_index()
    assert state["current"] == {"name":"Handled", "visit":1}
    assert not state["call_stack"] and not state["context"]
    assert all(entry["name"] != "Call/child.Inside" for entry in state["catalog"])
    assert not (store.cache_dir / "_Call").exists()
    row = store.read_json(_failed_cache(store, state))
    assert row["payload"]["status"] == "FAIL" and row["payload"]["error_type"] == "module_metadata_invalid"
    assert row["payload"]["output"] == {} and row["payload"]["steps"]["done"] == []
    assert row["machine"]["module_load_failure"] == {
        "diagnostic":problem, "document":target.name, "source_sha256":sha256(target.read_bytes()).hexdigest(),
        "task":"main", "caller_document":"main.aisop.json", "caller_task":"main", "caller_node":"Call",
        "caller_visit":1, "caller_step":"step1",
    }
    before = _failed_cache(store, state).read_bytes()
    rejected = core.commit(store.cache_dir, "Call", json.dumps(row["payload"]))
    assert rejected["status"] == "REJECTED"
    assert _failed_cache(store, state).read_bytes() == before


@pytest.mark.parametrize("problem", ["AXIOM_0_INVALID", "TASK_TYPE_INVALID:unused"])
def test_same_diagnostic_remains_fatal_for_direct_entry(soulrun, agent, tmp_path, problem):
    folder = agent / "aiap/demo_aiap"
    write_json(folder / "main.aisop.json", _break(_program("Work"), problem))
    core, store = _route(soulrun, folder, tmp_path)
    state = store.read_index()
    assert state["run_state"] in core.TERMINAL_STATES
    assert any(row["severity"] == "FATAL" and problem in row["detail"]
               for row in state["program"]["checks"])
    assert "Work" not in state["nodes"] and not state["call_stack"]


def test_unreached_fatal_side_document_does_not_enter(soulrun, agent, tmp_path):
    folder = agent / "aiap/demo_aiap"
    root = _program("Work")
    root[1]["content"]["aisop"]["main"]["Call"] = {"delegate_to":"child", "next":["End"]}
    root[1]["content"]["functions"]["Call"] = {"step1":"RUN aisop.child"}
    write_json(folder / "main.aisop.json", root)
    write_json(folder / "child.aisop.json", _break(_program("Inside"), "AXIOM_0_INVALID"))
    core, store = _route(soulrun, folder, tmp_path)
    _plan(core, store, "Work")
    assert core.serve(store.cache_dir)["node"]["name"] == "Work"
    state = store.read_index()
    assert not state["call_stack"] and "Call" not in state["nodes"]


@pytest.mark.parametrize("variant", ["valid", "soft-mode", "soft-format", "older-caller",
                                     "foreign-target", "label-only", "unreached-task"])
def test_existing_supported_or_outside_scope_target_still_opens(soulrun, agent, tmp_path, variant):
    folder = agent / "aiap/demo_aiap"
    caller = _program("Call", call=True, protocol="AISOP V0.9.0" if variant == "older-caller" else "AISOP V1.0.0")
    target = _program("Inside", protocol="AIAP V1.0.0" if variant == "foreign-target" else "AISOP V1.0.0")
    if variant == "soft-mode":
        target[0]["content"]["loading_mode"] = "future-mode"
    if variant == "soft-format":
        target[0]["content"].pop("flow_format")
    if variant == "label-only":
        caller[1]["content"]["functions"]["Call"]["step1"] = "Observe local work."
    if variant in ("older-caller", "foreign-target", "label-only"):
        _break(target, "AXIOM_0_INVALID")
    elif variant == "unreached-task":
        _break(target, "TASK_TYPE_INVALID:unused")
    write_json(folder / "main.aisop.json", caller)
    write_json(folder / "child.aisop.json", target)
    core, store = _route(soulrun, folder, tmp_path)
    _plan(core, store, "Call")
    served = core.serve(store.cache_dir)
    assert served["node"]["name"] == "Call/child.Inside"
    assert store.read_index()["call_stack"][-1]["doc"] == "child.aisop.json"


def test_interrupted_document_failure_keeps_original_diagnostic_and_bytes(soulrun, agent, tmp_path, monkeypatch):
    folder = agent / "aiap/demo_aiap"
    write_json(folder / "main.aisop.json", _program("Call", call=True))
    write_json(folder / "child.aisop.json", _break(_program("Inside"), "SYSTEM_MISSING_NAME"))
    core, store = _route(soulrun, folder, tmp_path)
    _plan(core, store, "Call")
    previous = core._write_index

    def interrupted(active_store, index):
        if index["nodes"]["Call"]["status"] == "FAILED":
            raise OSError("synthetic interruption after native document failure")
        return previous(active_store, index)

    with monkeypatch.context() as m:
        m.setattr(core, "_write_index", interrupted)
        with pytest.raises(OSError, match="after native document failure"):
            core.serve(store.cache_dir)
    index = store.read_index()
    cache_path = _failed_cache(store, index)
    original = cache_path.read_bytes()
    partial = host.engine("lib.partial_commit")
    intent = partial.original_intent(store, index)
    assert partial.proof(store.cache_dir, index, intent) is not None
    with pytest.raises(core.EngineError, match="Original CLI ended") as refusal:
        core.serve(store.cache_dir)
    assert refusal.value.code == "ENGINE_ORPHAN_COMMIT_INTERRUPTED"
    assert store.read_index()["current"] == {"name":"Call", "visit":1}
    monkeypatch.setenv("SOULBOT_RESUME_INTERRUPTED_RUNS", "1")
    for _ in range(2):
        assert core.serve(store.cache_dir)["node"]["name"] == "Handled"
    accepted = store.read_index()
    assert accepted["completed"].count({"name":"Call", "visit":1}) == 1
    assert cache_path.read_bytes() == original and not (store.cache_dir / "_Call").exists()
