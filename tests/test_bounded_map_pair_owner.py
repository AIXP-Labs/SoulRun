"""The original SDK owner binds and settles an exact two-item pure local map."""

import json
import os
from hashlib import sha256
from pathlib import Path
from threading import Barrier, Event, Lock

import pytest

from conftest import write_json
from helpers import HOST, route_payload
from soulrun import SoulRunError, host
from test_external_document_metadata import _program


NULL = {"status": "value", "value": None}
ARRAY = {"status": "value", "value": [3]}
ERROR = {"status": "error", "error": {"type": "assertion_error"}}


def _launch(soulrun, agent, tmp_path, *, asserted=False):
    package = agent / "aiap/demo_aiap"
    path = package / "main.aisop.json"
    fixture = _program("Produce")
    user = fixture[1]["content"]
    user["aisop"]["main"] = {
        "Produce": {"next": ["Batch"]},
        "Batch": {"next": ["Observe"], "error": "Report"},
        "Observe": {"next": ["End"]},
        "Report": {"next": ["End"]},
        "Limit": {"next": ["End"]},
        "End": {},
    }
    dispatch = host.engine("lib.map_first_dispatch")
    parent = host.engine("lib.map_parent_step")
    iterator = {"step1": dispatch._OUTPUT_STEP}
    if asserted:
        iterator = {"step1": "sys.assert('current_item == 2')", "step2": dispatch._OUTPUT_STEP}
    user["functions"] = {
        "Produce": {"step1": "Provide the local fixture.", "output_mapping": "state"},
        "Batch": {
            "map": {"items_path": "state.items", "iterator": "Check", "max_items": 2,
                    "concurrency": 2, "on_item_error": "collect"},
            "step1": "sys.assert('state.items != null')",
            "step2": parent._EXPLICIT_OUTPUT,
            "output_mapping": "batch_result",
            "on_error": {"map_item_limit": "Limit"},
        },
        "Observe": {"step1": "Observe the original aggregate."},
        "Limit": {"step1": "Record the original cap failure."},
        "Report": {"step1": "Record the original runtime failure."},
        "Check": iterator,
    }
    write_json(path, fixture)
    ctx = soulrun(user_message="Check the original local fixture.", aiap=package,
                  session_id="map-914-native", soulrun_cache_dir=tmp_path / "cache", channel="cli", **HOST)
    core = host.engine("lib.engine_core")
    return ctx, core, core.RunStore(Path(ctx.cache_dir)), path


def _land(owner, items):
    route = owner.serve()
    assert owner.commit("Router.match", route_payload(route, "demo_aiap"))["status"] == "COMMITTED"
    setup = owner.serve()["payload_skeleton"]
    setup.update(output="Produce > Batch > Observe", outer_nodes_in_path=["Produce", "Batch", "Observe"],
                 user_summary="Original route.")
    assert owner.commit("Router.cache-setup", setup)["status"] == "COMMITTED"
    precursor = owner.serve()["payload_skeleton"]
    precursor.update(output={"items": items}, user_summary="Original collection.",
                     steps={"done": ["step1"], "remaining": [], "not_applicable": []})
    precursor["user_message"] = {"has": False, "items": [], "none_reason": "Local fixture.", "not_applicable": []}
    assert owner.commit("Produce", precursor)["status"] == "COMMITTED"
    assert owner.serve()["node"]["name"] == "Batch"


def _cache(core, store):
    index = store.read_index()
    entry = core._catalog_entry(index, "Batch")
    path = core._cache_path_for(store, index, entry, 1)
    assert index["nodes"]["Batch"]["cache_sha256"] == sha256(path.read_bytes()).hexdigest()
    return store.read_json(path)


def _one_parent_commit(core, store):
    assert len([row for row in core._read_ledger(store)
                if row["kind"] == "commit" and row["node"] == "Batch"]) == 1


@pytest.mark.parametrize("first_position,items,asserted,expected,exits", [
    (0, [2, 3], False, [NULL, ARRAY], [0, 0]),
    (1, [2, 3], False, [NULL, ARRAY], [0, 0]),
    (1, [3, 2], True, [ERROR, NULL], [3, 0]),
])
def test_pair_completes_under_original_owner(soulrun, agent, tmp_path, monkeypatch,
                                            first_position, items, asserted, expected, exits):
    ctx, core, store, path = _launch(soulrun, agent, tmp_path, asserted=asserted)
    with pytest.raises(SoulRunError, match="MAP_OWNER_SCOPE_UNAVAILABLE"):
        host.bind_bounded_map(ctx, entry_path=path)
    owner = host.bind_bounded_map(ctx, entry_path=path, two_items=True)
    _land(owner, items)
    rejected = core.commit(store.cache_dir, "Batch", json.dumps({"node": "Batch", "status": "PASS"}))
    assert rejected["errors"][0]["code"] == "MAP_ISOLATED_OWNER_REQUIRED"
    dispatch = host.engine("lib.map_first_dispatch")
    actual = dispatch.subprocess.Popen
    started = Barrier(2)
    first_result = Event()
    observation_lock = Lock()
    process_by_position = {}
    arrivals = []
    parent_workers = []

    def capture(*args, **kwargs):
        child = actual(*args, **kwargs)
        command = args[0]
        if not any("lib.map_first_dispatch" in str(argument) for argument in command):
            if any("lib.map_parent_step" in str(argument) for argument in command):
                parent_workers.append(child)
            return child
        communicate = child.communicate

        def read(input=None, timeout=None):
            if input is None:
                return communicate(input=input, timeout=timeout)
            claims = {sha256(claim.read_bytes()).hexdigest(): json.loads(claim.read_bytes())["position"]
                      for claim in store.cache_dir.glob("_map_pair.*.claim.json")}
            assert len(claims) == 2
            position = claims[json.loads(input)["claim_sha256"]]
            with observation_lock:
                process_by_position[position] = child
            started.wait(timeout=10)
            if position == first_position:
                assert all(worker.poll() is None for worker in process_by_position.values())
            else:
                assert first_result.wait(timeout=10)
            result = communicate(input=input, timeout=timeout)
            with observation_lock:
                arrivals.append(position)
            if position == first_position:
                first_result.set()
            return result

        child.communicate = read
        return child

    monkeypatch.setattr(dispatch.subprocess, "Popen", capture)
    result = owner.settle_current()
    assert result["status"] == "COMMITTED" and result["next"]["node"] == "Observe", result
    assert arrivals == [first_position, 1 - first_position]
    pids = [process_by_position[i].pid for i in range(2)]
    assert len(set(pids + [os.getpid()])) == 3
    assert [process_by_position[i].returncode for i in range(2)] == exits
    original = _cache(core, store)
    proof = original["machine"]["map_first_settlement"]
    assert proof["private_cells"] == expected and proof["terminal_positions"] == [0, 1]
    assert original["payload"]["output"] == expected and original["payload"]["steps"]["done"] == ["step1", "step2"]
    plan, = store.cache_dir.glob("_map_pair.*.plan.json")
    assert sha256(plan.read_bytes()).hexdigest() == proof["paired_plan_sha256"]
    receipt_digests = [sha256(p.read_bytes()).hexdigest() for p in sorted(store.cache_dir.glob("_map_pair.*.result.json"))]
    assert receipt_digests == [proof["receipt_sha256"], proof["second_receipt_sha256"]]
    parent_receipt, = store.cache_dir.glob("_map_parent.*.result.json")
    parent_digest = sha256(parent_receipt.read_bytes()).hexdigest()
    assert parent_digest == proof["parent_step"]["result_sha256"]
    assert len(parent_workers) == 1 and parent_workers[0].returncode == 0
    observe = owner.serve()["input_authority"]
    reference, = [item["ref"] for item in observe["input_refs"] if item["node"] == "Batch"]
    assert observe["context"]["batch_result"] == expected
    assert core.read_input(store.cache_dir, reference, field="output")["value"] == expected
    _one_parent_commit(core, store)
    with pytest.raises(SoulRunError, match="MAP_ACTIVATION_UNAVAILABLE"):
        owner.settle_current()
    write_json(tmp_path / "observed-processes.json",
               {"arrival_order": arrivals, "pids_by_position": pids, "exit_codes_by_position": exits,
                "parent_pid": parent_workers[0].pid, "parent_exit": parent_workers[0].returncode,
                "plan_sha256": proof["paired_plan_sha256"], "parent_receipt_sha256": parent_digest,
                "worker_receipt_sha256": receipt_digests, "native_output": expected})


def test_over_limit_is_a_native_error_before_any_start(soulrun, agent, tmp_path, monkeypatch):
    ctx, core, store, path = _launch(soulrun, agent, tmp_path)
    owner = host.bind_bounded_map(ctx, entry_path=path, two_items=True)
    _land(owner, [2, 3, 4])

    def prohibited(*args, **kwargs):
        pytest.fail("Over-limit dispatch must not create a process")

    monkeypatch.setattr(host.engine("lib.map_first_dispatch").subprocess, "Popen", prohibited)
    assert owner.settle_current()["status"] == "COMMITTED"
    assert store.read_index()["current"]["name"] == "Limit"
    original = _cache(core, store)
    assert original["payload"]["status"] == "FAIL" and original["payload"]["error_type"] == "map_item_limit"
    assert original["payload"]["steps"] == {"done": [], "remaining": [], "not_applicable": ["step1", "step2"]}
    proof = original["machine"]["map_first_settlement"]
    assert proof["item_limit_failure"] == {"max_items": 2, "available": 3}
    assert proof["terminal_positions"] == [] and proof["private_cells"] is None and proof["claim_sha256"] is None
    assert not list(store.cache_dir.glob("_map*"))
    assert owner.serve()["node"]["name"] == "Limit"
    _one_parent_commit(core, store)


@pytest.mark.parametrize("items,code", [
    ([], "MAP_OWNER_SCOPE_UNAVAILABLE"),
    ([2], "MAP_OWNER_SCOPE_UNAVAILABLE"),
    ([2, True], "MAP_WORKER_ITEM_UNAVAILABLE"),
    ([2, {"enabled": True}], "MAP_WORKER_ITEM_UNAVAILABLE"),
])
def test_pair_unsupported_input_never_claims_or_starts(soulrun, agent, tmp_path, monkeypatch, items, code):
    ctx, core, store, path = _launch(soulrun, agent, tmp_path)
    owner = host.bind_bounded_map(ctx, entry_path=path, two_items=True)
    _land(owner, items)

    def prohibited(*args, **kwargs):
        pytest.fail("Unsupported input must not start a worker")

    monkeypatch.setattr(host.engine("lib.map_first_dispatch").subprocess, "Popen", prohibited)
    with pytest.raises(SoulRunError, match=code):
        owner.settle_current()
    assert store.read_index()["current"]["name"] == "Batch"
    assert not list(store.cache_dir.glob("_map*"))
    assert not [row for row in core._read_ledger(store) if row["kind"] == "commit" and row["node"] == "Batch"]


def test_default_route_remains_static_rejection(soulrun, agent, tmp_path):
    _, core, store, _ = _launch(soulrun, agent, tmp_path)
    route = core.serve(store.cache_dir)
    core.commit(store.cache_dir, "Router.match", json.dumps(route_payload(route, "demo_aiap")))
    index = store.read_index()
    assert index["run_state"] == "FAILED" and "Batch" not in index["nodes"]
    assert "UNSUPPORTED_RESERVED_KEY" in json.dumps(index)
    assert not list(store.cache_dir.glob("_map*"))


def test_partial_parent_commit_resumes_under_same_owner(soulrun, agent, tmp_path, monkeypatch):
    ctx, core, store, path = _launch(soulrun, agent, tmp_path)
    owner = host.bind_bounded_map(ctx, entry_path=path, two_items=True)
    _land(owner, [2, 3])
    write_index = core._write_index

    def cut(active_store, index):
        if index["current"]["name"] == "Observe":
            raise OSError("index interrupted")
        return write_index(active_store, index)

    with monkeypatch.context() as patch:
        patch.setattr(core, "_write_index", cut)
        with pytest.raises(OSError, match="index interrupted"):
            owner.settle_current()
    index = store.read_index()
    assert index["current"]["name"] == "Batch" and "batch_result" not in index["context"]
    partial = host.engine("lib.partial_commit")
    intent = partial.original_intent(store, index)
    assert intent and partial.proof(store.cache_dir, index, intent) is None
    with owner._scope():
        assert partial.proof(store.cache_dir, index, intent)
        for tail in ("plan", "0.result", "1.result"):
            evidence, = store.cache_dir.glob(f"_map_pair.*.{tail}.json")
            raw = evidence.read_bytes()
            try:
                evidence.write_bytes(raw + b" ")
                assert partial.proof(store.cache_dir, index, intent) is None
            finally:
                evidence.write_bytes(raw)
    monkeypatch.setenv("SOULBOT_RESUME_INTERRUPTED_RUNS", "1")

    def prohibited(*args, **kwargs):
        pytest.fail("Recovery must not restart any worker")

    monkeypatch.setattr(host.engine("lib.map_first_dispatch").subprocess, "Popen", prohibited)
    assert owner.serve()["node"]["name"] == "Observe"
    assert owner.serve()["node"]["name"] == "Observe"
    assert store.read_index()["context"]["batch_result"] == [NULL, ARRAY]
    assert _cache(core, store)["payload"]["output"] == [NULL, ARRAY]
    _one_parent_commit(core, store)
