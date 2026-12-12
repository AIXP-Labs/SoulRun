"""Exercise effective node for named-graph and reached function first-use."""
from hashlib import sha256
import json

import pytest

from conftest import write_json
from soulrun import host
from test_external_document_metadata import _failed_cache, _plan
from test_external_function_first_use import accept, scenario
from test_external_named_task import arrange
from test_native_node_inline_loading import route_with_host, write_run


def _route(soulrun, folder, tmp_path, active_node, available, *, declared="node"):
    source = folder / "main.aisop.json"
    doc = json.loads(source.read_bytes())
    doc[0]["content"]["loading_mode"] = declared
    write_json(source, doc)
    core, store = route_with_host(soulrun, folder, tmp_path, available)
    _plan(core, store, active_node)
    assert store.read_index()["program"]["execution_loading_mode"] == ("node" if available else "normal")
    return core, store


@pytest.mark.parametrize("available", [False, True])
@pytest.mark.parametrize("shape,diagnostic,error_type,expected", [
    ("malformed", "TASK_TYPE_INVALID:task_extra", "module_metadata_invalid", "Handled"),
    ("absent", "EXTERNAL_TASK_ABSENT", "subgraph_not_found", "Handled"),
    ("empty", "TASK_EMPTY:task_extra", "module_metadata_invalid", "Handled"),
    ("valid", None, None, "Call/child.task_extra.InsideTask"),
    ("unused-bad", None, None, "Call/child.task_extra.InsideTask"),
    ("unreached", None, None, "Work"),
])
def test_original_named_call_first_use(soulrun, agent, tmp_path, available, shape, diagnostic, error_type, expected):
    folder, target = arrange(agent, "malformed" if shape == "unreached" else shape, call=shape != "unreached")
    core, store = _route(soulrun, folder, tmp_path, "Work" if shape == "unreached" else "Call", available)
    output = core.serve(store.cache_dir)
    assert output.get("node", {}).get("name") == expected, output
    index = store.read_index()
    if diagnostic:
        assert not index["call_stack"] and not index["context"] and not index["gate"]["history"]
        assert not [entry for entry in index["catalog"] if entry["name"].startswith("Call/")]
        path = _failed_cache(store, index)
        receipt = store.read_json(path)
        failure = receipt["machine"]["module_load_failure"]
        assert failure["diagnostic"] == diagnostic and failure["source_sha256"] == sha256(target.read_bytes()).hexdigest()
        assert failure["task"] == "task_extra" and failure["caller_visit"] == 1
        assert receipt["payload"]["status"] == "FAIL" and receipt["payload"]["error_type"] == error_type
        assert receipt["payload"]["output"] == {} and not receipt["payload"].get("vars")
        assert ("original_inline" in failure) is available
        event, = [entry for entry in core._read_ledger(store) if entry["kind"] == "commit" and entry["node"] == "Call"]
        assert event["cache_sha256"] == sha256(path.read_bytes()).hexdigest()
        write_run(tmp_path, "native-named-fail.json", {"index":index, "receipt":receipt, "event":event})
    else:
        assert [frame["task"] for frame in index["call_stack"]] == ([] if shape == "unreached" else ["task_extra"])
        assert not any(entry["kind"] == "commit" and entry["node"] == "Call" for entry in core._read_ledger(store))


@pytest.mark.parametrize("available", [False, True])
@pytest.mark.parametrize("shape", ["reached", "valid", "skip"])
def test_original_function_first_use_keeps_child_and_caller(soulrun, agent, tmp_path, available, shape):
    folder = scenario(agent, shape)
    core, store = _route(soulrun, folder, tmp_path, "Work" if shape == "skip" else "Call", available,
                         declared="node" if available else "normal")
    entered = core.serve(store.cache_dir)
    assert entered.get("node", {}).get("name") == ("Work" if shape == "skip" else "Call/child.Before"), entered
    if shape == "skip":
        assert not store.read_index()["call_stack"]
        return
    accept(core, store, entered, {"accepted": True})
    index = store.read_index()
    prefix = core._cache_path_for(store, index, core._catalog_entry(index, "Call/child.Before"), 1)
    original = prefix.read_bytes()
    if shape == "reached":
        before = (store.index_path.read_bytes(), store.evidence_path.read_bytes())
        proposal, _ = core._payload_skeleton("Call/child.Bad", [])
        proposal.update(output={"unexpected": True}, user_summary="Attempt an ordinary child result.")
        rejected = core.commit(store.cache_dir, "Call/child.Bad", json.dumps(proposal))
        assert rejected["errors"][0]["code"] == "EXTERNAL_FUNCTION_FIRST_USE_UNAVAILABLE"
        assert (store.index_path.read_bytes(), store.evidence_path.read_bytes()) == before
    next_frame = core.serve(store.cache_dir)
    assert next_frame.get("node", {}).get("name") == ("Call/child.Bad" if shape == "valid" else "Handled"), next_frame
    assert prefix.read_bytes() == original
    if shape == "valid":
        assert store.read_index()["call_stack"]
        return
    index = store.read_index()
    fault_path = core._cache_path_for(store, index, core._catalog_entry(index, "Call/child.Bad"), 1)
    child = store.read_json(fault_path)
    caller = store.read_json(_failed_cache(store, index))
    failure = caller["machine"]["module_load_failure"]
    assert child["machine"]["function_use_failure"]["source_sha256"] == sha256((folder / "child.aisop.json").read_bytes()).hexdigest()
    assert failure["function_use"]["cache_sha256"] == sha256(fault_path.read_bytes()).hexdigest()
    assert ("original_inline" in child["machine"]["function_use_failure"]) is available
    assert ("original_inline" in failure) is available
    assert child["payload"]["status"] == caller["payload"]["status"] == "FAIL"
    assert caller["payload"]["output"] == {} and not caller["payload"].get("vars")
    assert not index["call_stack"] and not index["context"] and not index["gate"]["history"]
    commits = [entry for entry in core._read_ledger(store) if entry["kind"] == "commit"]
    assert [entry["node"] for entry in commits[-3:]] == ["Call/child.Before", "Call/child.Bad", "Call"]
    write_run(tmp_path, "native-function-fail.json", {"index":index, "child":child, "caller":caller, "commits":commits[-3:]})


@pytest.mark.parametrize("cut_node", ["Call/child.Bad", "Call", "named.Call"])
def test_actual_node_recovery_at_each_original_first_use(soulrun, agent, tmp_path, monkeypatch, cut_node):
    if cut_node == "named.Call":
        folder, target = arrange(agent, "malformed")
        failure_node = "Call"
    else:
        folder = scenario(agent, "reached")
        target = folder / "child.aisop.json"
        failure_node = cut_node
    core, store = _route(soulrun, folder, tmp_path, "Call", True)
    if cut_node != "named.Call":
        entered = core.serve(store.cache_dir)
        accept(core, store, entered, {"original": True})
    write = core._write_index

    def interrupt(active, state):
        if (state["nodes"].get(failure_node) or {}).get("status") == "FAILED":
            raise OSError("original native first-use index interrupted")
        return write(active, state)

    with monkeypatch.context() as patch:
        patch.setattr(core, "_write_index", interrupt)
        with pytest.raises(OSError, match="original native first-use index interrupted"):
            core.serve(store.cache_dir)
    original = store.read_index()
    assert original["current"]["name"] == failure_node
    partial = host.engine("lib.partial_commit")
    intent = partial.original_intent(store, original)
    assert intent and partial.proof(store.cache_dir, original, intent)
    raw = target.read_bytes()
    target.write_bytes(raw + b"\n")
    assert partial.proof(store.cache_dir, original, intent) is None
    target.write_bytes(raw)
    monkeypatch.setenv("SOULBOT_RESUME_INTERRUPTED_RUNS", "1")
    assert core.serve(store.cache_dir)["node"]["name"] == "Handled"
    assert core.serve(store.cache_dir)["node"]["name"] == "Handled"
    committed = [entry for entry in core._read_ledger(store) if entry["kind"] == "commit"]
    assert sum(entry["node"] == failure_node for entry in committed) == 1
    assert not store.read_index()["context"]


@pytest.mark.parametrize("same_main_node", [False, True])
def test_named_first_use_retains_target_priority(soulrun, agent, tmp_path, same_main_node):
    from test_external_document_metadata import _program

    folder, target = arrange(agent, "malformed")
    document = _program("task_extra" if same_main_node else "OtherMain")
    selected = target if same_main_node else target.with_name(f"{target.name}.aisop.json")
    if not same_main_node:
        body = document[1]["content"]
        body["aisop"]["task_extra"] = {"Preferred": {"next": ["End"]}, "End": {}}
        body["functions"]["Preferred"] = {"step1": "Record the originally preferred task."}
    write_json(selected, document)
    core, store = _route(soulrun, folder, tmp_path, "Call", True)
    reply = core.serve(store.cache_dir)
    state = store.read_index()
    frame, = state["call_stack"]
    current = core._catalog_entry(state, reply["node"]["name"])
    expected = ("main", "task_extra") if same_main_node else ("task_extra", "Preferred")
    assert (frame["task"], core._bare(current)) == expected and frame["doc"] == selected.name
    assert not any(row["node"] == "Call" and row["kind"] == "commit" for row in core._read_ledger(store))
