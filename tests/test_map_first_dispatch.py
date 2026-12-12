"""Original native map activation, one real bounded worker and preserved rejections."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from hashlib import sha256
import json
import os
from pathlib import Path
import sys

import pytest

from conftest import write_json
from helpers import HOST, route_payload
from soulrun import host
from test_accepted_map_collection import _land
from test_external_document_metadata import _program


@contextmanager
def run_fixture(soulrun, agent, tmp_path, *, items=None, iterator="sys.assert('current_item == 2')",
                limit=1, allow=True, configuration=None, failure_path=False, parent_step=None,
                output_step=None, mapping=None, before_mapping=None, next_observer=False, iterator_output_step=None):
    folder = agent / "aiap/demo_aiap"
    path = folder / "main.aisop.json"
    program = _program("Produce")
    user = program[1]["content"]
    user["aisop"]["main"] = {"Produce": {"next": ["Batch"]}, "Batch": {"next": ["End"]}, "End":{}}
    driver = {"items_path": "state.items", "iterator": "Check", "max_items":limit}
    if configuration:
        driver.update(configuration)
    user["functions"] = {
        "Produce":{"step1":"Produce the archived fixture.", "output_mapping":"state"},
        "Batch":{"map":driver},
        "Check":{"step1":iterator},
    }
    if parent_step is not None:
        user['functions']['Batch']['step1'] = parent_step
    if iterator_output_step is not None:
        user['functions']['Check']['step2'] = iterator_output_step
    if output_step is not None:
        user['functions']['Batch']['step2'] = output_step
    if mapping is not None:
        user['functions']['Batch']['output_mapping'] = mapping
    graph = user['aisop']['main']
    route = ['Produce', 'Batch']
    if before_mapping is not None:
        graph['Prime'] = {'next': ['Produce']}
        user['functions']['Prime'] = {'step1': 'Write an earlier original result.', 'output_mapping': mapping}
        route.insert(0, 'Prime')
    if next_observer:
        graph['Batch']['next'] = ['Observe']
        graph['Observe'] = {'next': ['End']}
        user['functions']['Observe'] = {'step1': 'Read the accepted mapped output.'}
        route.append('Observe')
    if failure_path:
        user["aisop"]["main"]["Batch"]["error"] = "Recover"
        user["aisop"]["main"]["Recover"] = {"next": ["End"]}
        user["functions"]["Recover"] = {"step1": "Record the native failure branch."}
    write_json(path, program)
    ctx = soulrun(user_message="Verify a bounded first item.", aiap=folder, session_id="map-810-native",
                  soulrun_cache_dir=tmp_path / "cache", channel="cli", **HOST)
    core = host.engine("lib.engine_core")
    dispatch = host.engine("lib.map_first_dispatch")
    collection = host.engine("lib.accepted_map_collection")
    store = core.RunStore(Path(ctx.cache_dir))
    trace = store.read_index()["trace_id"]
    program_sha = sha256(path.read_bytes()).hexdigest()
    with dispatch.permit_probe(store, trace, program_sha) if allow else nullcontext():
        router = core.serve(store.cache_dir)
        selected = core.commit(store.cache_dir, "Router.match", json.dumps(route_payload(router, "demo_aiap")))
        assert selected["status"] == "COMMITTED", selected
        if not allow:
            yield core, dispatch, store, path, None, program_sha
            return
        setup = core.serve(store.cache_dir)
        assert setup["node"]["name"] == "Router.cache-setup", setup
        payload = setup["payload_skeleton"]
        payload.update(output=' > '.join(route), outer_nodes_in_path=route, user_summary="Planned original native path.")
        assert core.commit(store.cache_dir, "Router.cache-setup", json.dumps(payload))["status"] == "COMMITTED"
        if before_mapping is not None:
            _land(core, store, before_mapping)
        _land(core, store, {"items": [2] if items is None else items})
        waiting = core.serve(store.cache_dir)
        assert waiting["map_first_use"] == {"state":"awaiting_host","position":0}
        assert waiting["steps"] == [] and waiting["node"]["name"] == "Batch"
        assert core.serve(store.cache_dir) == waiting
        index = store.read_index()
        assert index["nodes"]["Batch"]["status"] == "ACTIVE" and index["nodes"]["Batch"]["serves"] == 1
        assert index["current"] == {"name":"Batch","visit":1}
        yield core, dispatch, store, path, collection.CollectionConsumer(trace, "Batch", 1), program_sha


def test_map_worker_keeps_process_identity_and_python_environment():
    dispatch = host.engine("lib.map_first_dispatch")
    before = os.environ.get("__PYVENV_LAUNCHER__")
    code = (
        "import json, os, sys; sys.path.insert(0, sys.argv[1]); import soulrun; "
        "print(json.dumps([os.getpid(), sys.executable, sys.prefix, soulrun.__file__, sys.flags.isolated]))"
    )
    with dispatch._start_worker(code) as worker:
        out, err = worker.communicate(timeout=15)
        assert worker.returncode == 0 and not err
        pid, exe, prefix, source, isolated = json.loads(out)
        assert pid == worker.pid and isolated == 1
        assert Path(exe) == Path(sys.executable) and Path(prefix) == Path(sys.prefix)
        assert Path(source).parent == Path(host.__file__).parent
    assert os.environ.get("__PYVENV_LAUNCHER__") == before


@pytest.mark.parametrize("phase", ["iterator", "parent"])
def test_wrong_pid_cannot_authorize_map_result(tmp_path, monkeypatch, phase):
    dispatch = host.engine("lib.map_first_dispatch")
    parent = host.engine("lib.map_parent_step")
    real_start = dispatch._start_worker

    def changed_pid(code):
        child = real_start(code)
        communicate = child.communicate

        def receive(*args, **kwargs):
            out, err = communicate(*args, **kwargs)
            assert child.returncode == 0 and not err
            reply = json.loads(out)
            assert reply["pid"] == child.pid and reply["assertion"] is True
            reply["pid"] += 1
            return dispatch.dumps(reply).encode("utf-8"), err

        child.communicate = receive
        return child

    monkeypatch.setattr(dispatch, "_start_worker", changed_pid)
    path = tmp_path / "result.json"
    build = dispatch.program_guard.current_build_digest()
    pin = sha256(b"fixed claim").hexdigest()
    if phase == "iterator":
        result = dispatch._launch_once(path, pin, {"item": 2, "expression": "current_item == 2"}, build)
    else:
        operation = {"expression": "state.items != null", "context_snapshot": {"state": {"items": [2, 3]}}}
        result = parent._launch(path, {"engine_build_sha256": build, "operation": operation}, pin)
    assert result["state"] == "worker_unverified" and not result["responded"]
    assert result["assertion"] is None and json.loads(path.read_bytes()) == result


@pytest.mark.parametrize("item,expected,exit_code", [(2, "passed", 0), (3, "assertion_failed", 3)])
def test_exact_first_item_executes_in_real_new_process(soulrun, agent, tmp_path, item, expected, exit_code):
    with run_fixture(soulrun, agent, tmp_path, items=[item]) as (core, dispatch, store, _, consumer, _):
        before = store.index_path.read_bytes()
        prior_ledger = store.evidence_path.read_bytes()
        proposal = {"node": "Batch", "status": "PASS", "output": {"pretended": True}}
        forged = core.commit(store.cache_dir, "Batch", json.dumps(proposal))
        assert forged["errors"][0]["code"] == "MAP_ISOLATED_OWNER_REQUIRED"
        result = dispatch.dispatch_first(store, consumer)
        assert result["state"] == expected and result["exit_code"] == exit_code and result["launched"]
        assert result["assertion"] is (item == 2) and result["pid"] != os.getpid()
        claim, receipt = sorted(store.cache_dir.glob("_map_first.*"))
        q = json.loads(claim.read_bytes())
        assert q["consumer"] == {"trace_id":consumer.trace_id,"node":"Batch","visit":1}
        assert q["producer"]["node"] == "Produce" and q["position"] == 0
        assert q["source_path"] == "state.items" and q["iterator"] == "Check"
        assert result["claim_sha256"] == sha256(claim.read_bytes()).hexdigest()
        assert json.loads(receipt.read_bytes()) == result
        assert store.index_path.read_bytes() == before
        assert store.evidence_path.read_bytes() == prior_ledger
        with pytest.raises(dispatch.FirstDispatchError, match="MAP_FIRST_ALREADY_CLAIMED"):
            dispatch.dispatch_first(store, consumer)


@pytest.mark.parametrize("variant,items,step,result", [
    ("empty", [], "sys.assert('current_item == 2')", "no_items"),
    ("over", [2,3], "sys.assert('current_item == 2')", "MAP_MAX_ITEMS_EXCEEDED"),
    ("value", [True], "sys.assert('current_item == 2')", "MAP_WORKER_ITEM_UNAVAILABLE"),
    ("function", [2], "Return the input.", "MAP_WORKER_OPERATION_UNAVAILABLE"),
    ("binding", [2], "sys.assert('current_item == 2')", "MAP_COLLECTION_SOURCE_MISMATCH"),
])
def test_constraints_precede_any_worker(soulrun, agent, tmp_path, monkeypatch, variant, items, step, result):
    cfg = {"max_items":-1} if variant == "binding" else None
    with run_fixture(soulrun, agent, tmp_path, items=items, iterator=step, configuration=cfg) \
            as (_, dispatch, store, _, consumer, _):
        def refuse(*args, **kwargs):
            pytest.fail("Must not enter the OS process creation path")
        monkeypatch.setattr(dispatch.subprocess, "Popen", refuse)
        if variant == "empty":
            assert dispatch.dispatch_first(store, consumer) == {"state":"no_items","launched":False}
        else:
            expected = "MAP_DRIVER_SCOPE_UNAVAILABLE" if variant == "binding" else result
            with pytest.raises(dispatch.FirstDispatchError, match=expected):
                dispatch.dispatch_first(store, consumer)
        assert not list(store.cache_dir.glob("_map_first.*"))


def test_only_one_real_worker_when_two_host_requests_race(soulrun, agent, tmp_path):
    with run_fixture(soulrun, agent, tmp_path) as (_, dispatch, store, _, consumer, program_sha):
        def attempt():
            with dispatch.permit_probe(store, consumer.trace_id, program_sha):
                try:
                    return dispatch.dispatch_first(store, consumer)
                except dispatch.FirstDispatchError as error:
                    return str(error)
        with ThreadPoolExecutor(max_workers=2) as peers:
            left = peers.submit(attempt)
            right = peers.submit(attempt)
            results = [future.result(timeout=30) for future in (left,right)]
        assert results.count("MAP_FIRST_ALREADY_CLAIMED") == 1
        proof = next(row for row in results if isinstance(row, dict))
        assert proof["state"] == "passed" and proof["exit_code"] == 0
        assert len(list(store.cache_dir.glob("_map_first.*"))) == 2


def test_normal_entry_and_foreign_owner_do_not_get_driver(soulrun, agent, tmp_path):
    with run_fixture(soulrun, agent, tmp_path, allow=False) as (_, _, store, _, _, _):
        terminal = store.read_index()
        assert terminal["run_state"] == "FAILED"
        assert any(item["code"] == "UNSUPPORTED_RESERVED_KEY" for item in terminal["program"]["checks"])
        assert not list(store.cache_dir.glob("_map_first.*"))
    with run_fixture(soulrun, agent, tmp_path / "second") as (_, dispatch, store, _, consumer, _):
        with pytest.raises(dispatch.FirstDispatchError, match="MAP_ACTIVATION_UNAVAILABLE"):
            dispatch.dispatch_first(store, replace(consumer, visit=2))
        assert not list(store.cache_dir.glob("_map_first.*"))
    with pytest.raises(dispatch.FirstDispatchError, match="MAP_ACTIVATION_UNAVAILABLE"):
        dispatch.dispatch_first(store, consumer)
