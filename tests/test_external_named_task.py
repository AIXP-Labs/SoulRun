"""Existing SoulRun named-selector spelling at the native first-use boundary."""
from hashlib import sha256

import pytest

from conftest import write_json
from soulrun import host
from test_external_document_metadata import _failed_cache, _plan, _program, _route


def arrange(agent, shape, *, call=True):
    folder = agent / "aiap/demo_aiap"
    root = _program("Call", call=True)
    user = root[1]["content"]
    user["aisop"]["main"]["Call"].pop("delegate_to")
    user["functions"]["Call"]["step1"] = (
        "RUN aisop.child.aisop.json::task_extra" if shape == "bare-run" else "Delegate to child.aisop.json::task_extra"
    )
    user["functions"]["Call"]["on_error"]["subgraph_not_found"] = "Handled"
    if not call:
        user["aisop"]["main"]["Work"] = {"next":["End"]}
        user["functions"]["Work"] = {"step1":"Record ordinary work."}
    target = _program("task_extra" if shape in ("collision", "main-node-only") else "InsideMain")
    external = target[1]["content"]
    if shape in ("valid", "unused-bad", "collision", "bare-run"):
        external["aisop"]["task_extra"] = {"InsideTask":{"next":["End"]},"End":{}}
        external["functions"]["InsideTask"] = {"step1":"Record the named task."}
    elif shape in ("malformed", "empty"):
        external["aisop"]["task_extra"] = None if shape == "malformed" else {}
    if shape == "unused-bad":
        external["aisop"]["task_unused"] = None
    write_json(folder / "main.aisop.json", root)
    child = folder / "child.aisop.json"
    write_json(child, target)
    return folder, child


@pytest.mark.parametrize("shape,diagnostic,error_type", [
    ("absent", "EXTERNAL_TASK_ABSENT", "subgraph_not_found"),
    ("malformed", "TASK_TYPE_INVALID:task_extra", "module_metadata_invalid"),
    ("empty", "TASK_EMPTY:task_extra", "module_metadata_invalid"),
])
def test_named_failure_uses_parent_error_without_entering_any_external_graph(soulrun, agent, tmp_path,
                                                                            shape, diagnostic, error_type):
    folder, child = arrange(agent, shape)
    core, store = _route(soulrun, folder, tmp_path)
    _plan(core, store, "Call")
    assert core.serve(store.cache_dir)["node"]["name"] == "Handled"
    index = store.read_index()
    assert index["current"] == {"name":"Handled", "visit":1}
    assert not index["call_stack"] and not index["context"]
    assert all(not entry["name"].startswith("Call/") for entry in index["catalog"])
    assert not (store.cache_dir / "_Call").exists()
    row = store.read_json(_failed_cache(store, index))
    assert row["payload"]["status"] == "FAIL" and row["payload"]["error_type"] == error_type
    assert row["payload"]["output"] == {}
    assert row["machine"]["module_load_failure"] == {
        "diagnostic":diagnostic,"document":child.name,"source_sha256":sha256(child.read_bytes()).hexdigest(),
        "task":"task_extra","caller_document":"main.aisop.json","caller_task":"main","caller_node":"Call",
        "caller_visit":1,"caller_step":"step1",
    }


@pytest.mark.parametrize("shape,expected,task", [
    ("valid","Call/child.task_extra.InsideTask","task_extra"),
    ("unused-bad","Call/child.task_extra.InsideTask","task_extra"),
    ("main-node-only","Call/child.task_extra","main"),
    ("collision","Call/child.task_extra","main"),
    ("bare-run","Call",None),
])
def test_existing_named_and_legacy_precedence_controls(soulrun, agent, tmp_path, shape, expected, task):
    folder, _ = arrange(agent, shape)
    core, store = _route(soulrun, folder, tmp_path)
    _plan(core, store, "Call")
    assert core.serve(store.cache_dir)["node"]["name"] == expected
    frames = store.read_index()["call_stack"]
    assert ([f["task"] for f in frames] if frames else []) == ([task] if task else [])


def test_unreached_exact_named_selector_does_not_block_root(soulrun, agent, tmp_path):
    folder, _ = arrange(agent, "malformed", call=False)
    core, store = _route(soulrun, folder, tmp_path)
    _plan(core, store, "Work")
    assert core.serve(store.cache_dir)["node"]["name"] == "Work"
    assert not store.read_index()["call_stack"]


def test_original_named_failure_can_forward_only_with_original_bytes(soulrun, agent, tmp_path, monkeypatch):
    folder, child = arrange(agent, "malformed")
    core, store = _route(soulrun, folder, tmp_path)
    _plan(core, store, "Call")
    before = core._write_index

    def interrupt(active, index):
        if index["nodes"]["Call"]["status"] == "FAILED":
            raise OSError("synthetic interruption after named graph failure")
        return before(active, index)

    with monkeypatch.context() as patch:
        patch.setattr(core, "_write_index", interrupt)
        with pytest.raises(OSError, match="after named graph failure"):
            core.serve(store.cache_dir)
    index = store.read_index()
    cache = _failed_cache(store, index)
    original = cache.read_bytes()
    proof = host.engine("lib.partial_commit")
    intent = proof.original_intent(store, index)
    assert proof.proof(store.cache_dir, index, intent) is not None
    with pytest.raises(core.EngineError) as pending:
        core.serve(store.cache_dir)
    assert pending.value.code == "ENGINE_ORPHAN_COMMIT_INTERRUPTED"
    bound = child.read_bytes()
    child.write_bytes(bound + b"\n")
    assert proof.proof(store.cache_dir, index, intent) is None
    child.write_bytes(bound)
    monkeypatch.setenv("SOULBOT_RESUME_INTERRUPTED_RUNS", "1")
    for _ in range(2):
        assert core.serve(store.cache_dir)["node"]["name"] == "Handled"
    assert store.read_index()["completed"].count({"name":"Call","visit":1}) == 1
    assert cache.read_bytes() == original and not (store.cache_dir / "_Call").exists()
