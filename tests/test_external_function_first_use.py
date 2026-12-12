"""A reached external invalid function is settled by the existing caller route."""
from hashlib import sha256
import json
import sys
from pathlib import Path

import pytest

from conftest import write_json
from helpers import HOST, QUESTION, route_payload
from soulrun import host
from test_external_document_metadata import _plan, _program


def scenario(agent, shape):
    folder = agent / "aiap/demo_aiap"
    root = _program("Work" if shape == "skip" else "Call", call=shape != "skip")
    external = _program("Before")
    user = external[1]["content"]
    user["aisop"]["main"]["Before"]["next"] = ["Bad"]
    user["aisop"]["main"]["Bad"] = {"next": ["End"]}
    user["functions"]["Before"]["step1"] = "Record accepted local work."
    user["functions"]["Bad"] = {"step1": ("Record valid local work." if shape == "valid" else "sys.io.confirm('incomplete'")}
    write_json(folder / "main.aisop.json", external if shape == "direct" else root)
    if shape != "direct":
        write_json(folder / "child.aisop.json", external)
    return folder


def route(soulrun, folder, cache):
    scope = soulrun(user_message=QUESTION, aiap=folder, session_id="external-function-791",
                    soulrun_cache_dir=cache, channel="cli", **HOST)
    core = host.engine("lib.engine_core")
    store = core.RunStore(Path(scope.cache_dir))
    first = core.serve(store.cache_dir)
    assert first["node"]["name"] == "Router.match"
    reply = core.commit(store.cache_dir, "Router.match", json.dumps(route_payload(first, "demo_aiap")))
    return core, store, reply


def accept(core, store, view, result):
    payload = view["payload_skeleton"]
    payload.update(output=result, user_summary="Recorded isolated work.", user_messages=[],
                   user_message={"has": False, "items": [], "none_reason": "Internal occurrence.", "not_applicable": []},
                   steps={"done": ["step1"], "remaining": [], "not_applicable": []})
    reply = core.commit(store.cache_dir, view["node"]["name"], json.dumps(payload))
    assert reply["status"] == "COMMITTED", reply.get("errors")
    return reply


def test_skip_external_invalid_function(soulrun, agent, tmp_path):
    core, store, reply = route(soulrun, scenario(agent, "skip"), tmp_path / "cache")
    assert reply["status"] == "COMMITTED" and store.read_index()["run_state"] == "RUNNING"
    assert any(row["code"] == "HUMAN_IO_CALL_INVALID" and row["severity"] == "WARN"
               for row in store.read_index()["program"]["checks"])
    _plan(core, store, "Work")
    assert core.serve(store.cache_dir)["node"]["name"] == "Work"
    assert not store.read_index()["call_stack"]


def _advance_to_invalid(soulrun, agent, tmp_path):
    folder = scenario(agent, "reached")
    core, store, reply = route(soulrun, folder, tmp_path / "cache")
    assert reply["status"] == "COMMITTED"
    _plan(core, store, "Call")
    before = core.serve(store.cache_dir)
    assert before["node"]["name"] == "Call/child.Before"
    accept(core, store, before, {"before": "accepted"})
    state = store.read_index()
    assert state["current"] == {"name":"Call/child.Bad", "visit":1}
    child = core._catalog_entry(state, "Call/child.Before")
    path = core._cache_path_for(store, state, child, 1)
    return core, store, folder / "child.aisop.json", path, path.read_bytes()


def test_invalid_function_has_no_dispatch_or_return(soulrun, agent, tmp_path):
    core, store, target, before, original = _advance_to_invalid(soulrun, agent, tmp_path)
    proposed, _ = core._payload_skeleton("Call/child.Bad", [])
    proposed.update(output={"forged":True}, user_summary="Synthetic forged success.")
    false_commit = core.commit(store.cache_dir, "Call/child.Bad", json.dumps(proposed))
    assert false_commit["errors"][0]["code"] == "EXTERNAL_FUNCTION_FIRST_USE_UNAVAILABLE"
    reply = core.serve(store.cache_dir)
    assert reply["node"]["name"] == "Handled"
    state = store.read_index()
    assert not state["call_stack"] and not state["context"] and not state["gate"]["history"]
    assert before.read_bytes() == original
    node = core._catalog_entry(state, "Call/child.Bad")
    child_cache = core._cache_path_for(store, state, node, 1)
    mark = store.read_json(child_cache)
    assert mark["payload"]["status"] == "FAIL" and mark["payload"]["output"] == {}
    assert not any(mark["payload"]["steps"].values())
    fault = mark["machine"]["function_use_failure"]
    assert fault["diagnostic"] == "HUMAN_IO_CALL_INVALID"
    assert fault["source_sha256"] == sha256(target.read_bytes()).hexdigest()
    parent = store.read_json(store.node_cache_path(state["program"]["name"], "Call", 1))
    assert parent["payload"]["error_type"] == "module_metadata_invalid" and parent["payload"]["output"] == {}
    assert parent["machine"]["module_load_failure"]["function_use"]["cache_sha256"] == sha256(child_cache.read_bytes()).hexdigest()


@pytest.mark.parametrize("failed_node", ["Call/child.Bad", "Call"])
def test_unchanged_original_child_and_caller_receipts_recover_once(soulrun, agent, tmp_path, monkeypatch, failed_node):
    core, store, target, before, original = _advance_to_invalid(soulrun, agent, tmp_path)
    update = core._write_index

    def interrupt(active, state):
        if state["nodes"].get(failed_node, {}).get("status") == "FAILED":
            raise OSError("synthetic failure after writing the native failure receipt")
        return update(active, state)

    with monkeypatch.context() as patch:
        patch.setattr(core, "_write_index", interrupt)
        with pytest.raises(OSError, match="synthetic failure"):
            core.serve(store.cache_dir)
    state = store.read_index()
    assert state["current"]["name"] == failed_node
    from soulrun import host
    proof = host.engine("lib.partial_commit")
    intent = proof.original_intent(store, state)
    assert proof.proof(store.cache_dir, state, intent) is not None
    raw_target = target.read_bytes()
    target.write_bytes(raw_target + b"\n")
    assert proof.proof(store.cache_dir, state, intent) is None
    target.write_bytes(raw_target)
    with pytest.raises(core.EngineError) as pending:
        core.serve(store.cache_dir)
    assert pending.value.code == "ENGINE_ORPHAN_COMMIT_INTERRUPTED"
    monkeypatch.setenv("SOULBOT_RESUME_INTERRUPTED_RUNS", "1")
    for _ in range(2):
        assert core.serve(store.cache_dir)["node"]["name"] == "Handled"
    assert before.read_bytes() == original
    assert store.read_index()["completed"].count({"name":failed_node, "visit":1}) == 1


def test_invalid_function_does_not_dispatch_the_invalid_files_error_edge(soulrun, agent, tmp_path):
    folder = scenario(agent, "reached")
    child = folder / "child.aisop.json"
    document = json.loads(child.read_bytes())
    user = document[1]["content"]
    user["aisop"]["main"]["Bad"]["error"] = "LocalRecovery"
    user["aisop"]["main"]["LocalRecovery"] = {"next": ["End"]}
    user["functions"]["LocalRecovery"] = {"step1": "Record the local handler."}
    write_json(child, document)
    core, store, reply = route(soulrun, folder, tmp_path / "cache")
    assert reply["status"] == "COMMITTED"
    _plan(core, store, "Call")
    before = core.serve(store.cache_dir)
    assert before["node"]["name"] == "Call/child.Before"
    accept(core, store, before, {"before": "accepted"})
    served = core.serve(store.cache_dir)
    assert served["node"]["name"] == "Handled"
    state = store.read_index()
    assert not any("LocalRecovery" in name for name in state["nodes"])
    assert not state["context"] and not state["call_stack"]


@pytest.mark.parametrize("step", ("valid", "invalid"))
def test_program_without_parent_handler_keeps_native_failure_terminal(soulrun, agent, tmp_path, step):
    folder = scenario(agent, "valid" if step == "valid" else "reached")
    path = folder / "main.aisop.json"
    root = json.loads(path.read_bytes())
    user = root[1]["content"]
    user["aisop"]["main"]["Call"].pop("error")
    user["functions"]["Call"].pop("on_error")
    write_json(path, root)
    core, store, _ = route(soulrun, folder, tmp_path / "cache")
    _plan(core, store, "Call")
    start = core.serve(store.cache_dir)
    accept(core, store, start, {"before": "independent"})
    next_view = core.serve(store.cache_dir)
    state = store.read_index()
    if step == "invalid":
        assert state["run_state"] == "FAILED" and not state["gate"]["history"] and not state["context"]
    else:
        assert next_view["node"]["name"] == "Call/child.Bad" and state["run_state"] == "RUNNING"


def test_legacy_node_mode_keeps_admission_error(soulrun, agent, tmp_path):
    folder = scenario(agent, "reached")
    path = folder / "main.aisop.json"
    root = json.loads(path.read_bytes())
    root[0]["content"]["loading_mode"] = "node"
    write_json(path, root)
    core, store, _ = route(soulrun, folder, tmp_path / "cache")
    state = store.read_index()
    assert state["current"]["name"] == "Router.match" and state["run_state"] in core.TERMINAL_STATES
    assert any(check["code"] == "HUMAN_IO_CALL_INVALID" and check["severity"] == "FATAL"
               for check in state["program"]["checks"])


def test_direct_entry_keeps_fatal_confirmation_syntax(soulrun, agent, tmp_path):
    core, store, _ = route(soulrun, scenario(agent, "direct"), tmp_path / "cache")
    assert store.read_index()["run_state"] in core.TERMINAL_STATES
    assert any(row["code"] == "HUMAN_IO_CALL_INVALID" and row["severity"] == "FATAL"
               for row in store.read_index()["program"]["checks"])


@pytest.mark.skipif(sys.platform != "win32", reason="Windows native sharing conflict")
def test_initial_file_receipt_and_later_unusable_function_have_distinct_callers(soulrun, agent, tmp_path):
    from test_initial_sharing_first_use import hold_without_sharing

    folder = scenario(agent, "reached")
    locked = folder / "locked.aisop.json"
    write_json(locked, _program("Never"))
    main = folder / "main.aisop.json"
    document = json.loads(main.read_bytes())
    user = document[1]["content"]
    graph = user["aisop"]["main"]
    graph["Read"] = {"next": ["Call"], "delegate_to": "locked"}
    user["functions"]["Read"] = {"step1": "RUN aisop.locked", "on_error": {"module_target_unreadable": "Call"}}
    write_json(main, document)
    with hold_without_sharing(locked):
        core, store, reply = route(soulrun, folder, tmp_path / "cache")
        assert reply["status"] == "COMMITTED"
        _plan(core, store, "Read")
        before = core.serve(store.cache_dir)
        assert before["node"]["name"] == "Call/child.Before"
        state = store.read_index()
        cache = store.read_json(store.node_cache_path(state["program"]["name"], "Read", 1))
        assert cache["payload"]["error_type"] == "module_target_unreadable"
        assert cache["machine"]["module_load_failure"]["caller_node"] == "Read"
        accept(core, store, before, {"before": "independent accepted result"})
        assert core.serve(store.cache_dir)["node"]["name"] == "Handled"
        state = store.read_index()
        failure = store.read_json(store.node_cache_path(state["program"]["name"], "Call", 1))
        assert failure["payload"]["error_type"] == "module_metadata_invalid"
        assert failure["machine"]["module_load_failure"]["caller_node"] == "Call"
        assert not state["context"] and not state["call_stack"]


@pytest.mark.parametrize("reserved", ["join", "map", "context_filter", "retry_policy", "execute_mode"])
def test_invalid_confirmation_does_not_hide_other_capability_refusal(soulrun, agent, tmp_path, reserved):
    folder = scenario(agent, "reached")
    child = folder / "child.aisop.json"
    document = json.loads(child.read_bytes())
    function = document[1]["content"]["functions"]["Bad"]
    function[reserved] = "agent" if reserved == "execute_mode" else {}
    write_json(child, document)
    core, store, _ = route(soulrun, folder, tmp_path / "cache")
    state = store.read_index()
    assert state["run_state"] in core.TERMINAL_STATES
    assert state["current"]["name"] == "Router.match"
    assert any(row["code"] == "HUMAN_IO_CALL_INVALID" and row["severity"] == "FATAL"
               for row in state["program"]["checks"])
    assert not state["call_stack"]


def test_repeated_native_error_route_stops_before_redispatch(soulrun, agent, tmp_path):
    folder = agent / "aiap/demo_aiap"
    program = _program("Call", call=True)
    body = program[1]["content"]
    body["aisop"]["main"]["Handled"].update(delegate_to="other_missing")
    body["functions"]["Call"]["on_error"]["subgraph_not_found"] = "Handled"
    body["functions"]["Handled"] = {"step1": "RUN aisop.other_missing",
                                     "on_error": {"subgraph_not_found": "Call"}}
    write_json(folder / "main.aisop.json", program)
    core, store, reply = route(soulrun, folder, tmp_path / "cache")
    assert reply["status"] == "COMMITTED"
    _plan(core, store, "Call")
    with pytest.raises(core.EngineError) as error:
        core.serve(store.cache_dir)
    assert error.value.code == "MODULE_NATIVE_FAILURE_CYCLE"
    state = store.read_index()
    assert state["current"] == {"name": "Call", "visit": 2}
    assert state["nodes"]["Call"]["status"] == state["nodes"]["Handled"]["status"] == "FAILED"
    assert not state["call_stack"] and not state["context"]
