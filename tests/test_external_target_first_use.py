"""First-use target failures through actual SoulRun cursor, stores and intents."""
from copy import deepcopy
from hashlib import sha256
import os
import json
from pathlib import Path

import pytest

from conftest import AIAP_DOC, write_json
from helpers import HOST, QUESTION, route_payload
from soulrun import host


MISSING = object()


def _program(mode, *, node="Work", delegate=None, protocol="AISOP V1.0.0"):
    doc = deepcopy(AIAP_DOC)
    meta = doc[0]["content"]
    meta.update(protocol=protocol, flow_format="jsonflow")
    if mode is MISSING:
        del meta["loading_mode"]
    else:
        meta["loading_mode"] = mode
    current = {"next": ["End"]}
    if delegate:
        current["delegate_to"] = delegate
    doc[1]["content"].update(instruction="RUN aisop.main",
                              aisop={"main": {node: current, "End": {}}},
                              functions={node: {"step1": f"RUN aisop.{delegate}" if delegate
                                                else "Record synthetic work."}})
    return doc


PREFIX = {"done": ["step1"], "remaining": ["step2", "step3"], "not_applicable": []}
EVIDENCE = {"step": "step1", "context_snapshot": {"x": 1}, "result": True}


def submit_prefix(core, store, plan):
    payload = deepcopy(plan["payload_skeleton"])
    assert payload["steps"] == PREFIX
    source = store.cache_dir / "prefix-source.txt"
    source.write_bytes(b"Synthetic local prefix source.\n")
    if plan["steps"][0].get("sys", {}).get("name") == "sys.assert":
        payload["evidence"]["sys_assert_results"] = [EVIDENCE]
    payload["evidence"]["sources"] = [{"path": source.as_posix()}]
    payload.update(output={"prefix": "accepted"}, user_summary="Recorded pre-work.",
                   user_messages=[], user_message={"has": False, "items": [], "none_reason": "Synthetic observation.",
                                                   "not_applicable": []})
    result = core.commit(store.cache_dir, "Call", json.dumps(payload))
    assert result["status"] == "COMMITTED", result
    assert result["module_execution"]["phase"] == "PRE_WORK_ACCEPTED"
    index = store.read_index()
    path = store.node_cache_path(index["program"]["name"], "Call", 1)
    assert index["current"] == {"name": "Call", "visit": 1}
    assert index["nodes"]["Call"]["sources_count"] == 1
    assert index["nodes"]["Call"]["cache_sha256"] == sha256(path.read_bytes()).hexdigest()
    return path, path.read_bytes(), payload




@pytest.fixture
def caller(soulrun, agent, tmp_path):
    def start(shape, *, route="Exact", prefix=False, call=True, protocol="AISOP V1.0.0",
              post=False, local=False):
        folder = agent / "aiap/demo_aiap"
        name = "Call" if call else "Work"
        root = _program("normal", node=name, delegate="child" if call else None, protocol=protocol)
        body = root[1]["content"]
        graph = body["aisop"]["main"]
        functions = body["functions"]
        for followup in ("Exact", "Fallback", "Edge"):
            graph[followup] = {"next": ["End"]}
            functions[followup] = {"step1": "Record error route."}
        if route:
            graph[name]["error"] = "Edge"
        if route in ("Exact", "Fallback"):
            functions[name]["on_error"] = {"default": "Fallback"}
        if route == "Exact":
            functions[name]["on_error"].update(subgraph_not_found="Exact", module_metadata_invalid="Exact")
        if prefix:
            functions[name].update(step1="sys.assert('x == 1')", step2="RUN aisop.child", step3="Post-work.")
        elif post:
            functions[name]["step2"] = "Post-work."
        if local:
            body["aisop"]["child"] = {"Inside": {"next": ["End"]}, "End": {}}
            functions["Inside"] = {"step1": "Local work."}
        write_json(folder / "main.aisop.json", root)
        child_path = folder / "child.aisop.json"
        if shape == "json":
            child_path.write_bytes(b"[invalid\n")
        elif shape == "utf8":
            child_path.write_bytes(b"\xff\xff\n")
        elif shape == "roles":
            write_json(child_path, [{"role": "invalid"}, {"role": "user"}])
        elif shape == "case-alias":
            write_json(folder / "child.AISOP.JSON", _program("normal", node="Inside"))
        elif shape in ("map", "main", "empty", "valid"):
            child = _program("normal", node="Inside")
            value = child[1]["content"]
            if shape == "map":
                value["aisop"] = [1]
            elif shape == "main":
                value["aisop"]["main"] = False
            elif shape == "empty":
                value["aisop"]["main"] = {}
            write_json(child_path, child)
        run = soulrun(user_message=QUESTION, aiap=folder, session_id="external-770",
                      soulrun_cache_dir=tmp_path / "cache", channel="cli", **HOST)
        core = host.engine("lib.engine_core")
        store = core.RunStore(Path(run.cache_dir))
        first = core.serve(store.cache_dir)
        result = core.commit(store.cache_dir, "Router.match", json.dumps(route_payload(first, "demo_aiap")))
        assert result["status"] == "COMMITTED", result
        setup = core.serve(store.cache_dir)
        proposal = setup["payload_skeleton"]
        proposal.update(output=name, outer_nodes_in_path=[name], user_summary="Plan the caller.")
        result = core.commit(store.cache_dir, "Router.cache-setup", json.dumps(proposal))
        assert result["status"] == "COMMITTED", result
        return core, store, child_path
    return start


@pytest.mark.parametrize("shape,diagnostic,route", [
    ("absent", "EXTERNAL_TARGET_ABSENT", "Exact"),
    ("absent", "EXTERNAL_TARGET_ABSENT", "Fallback"),
    ("absent", "EXTERNAL_TARGET_ABSENT", "Edge"),
    ("absent", "EXTERNAL_TARGET_ABSENT", None),
    ("json", "EXTERNAL_JSON_INVALID", "Exact"),
    ("utf8", "EXTERNAL_JSON_INVALID", "Exact"),
    ("roles", "EXTERNAL_DOCUMENT_INVALID", "Exact"),
    ("map", "EXTERNAL_MAIN_INVALID", "Fallback"),
    ("main", "EXTERNAL_MAIN_INVALID", "Edge"),
    ("empty", "EXTERNAL_MAIN_INVALID", "Exact"),
])
def test_first_use_matches_its_original_bound_target(caller, shape, diagnostic, route):
    core, store, source = caller(shape, route=route)
    forged, _ = core._payload_skeleton("Call", [{"key": "step1", "text": "RUN aisop.child"}])
    forged.update(output={"bad": True}, user_summary="Unverified success.")
    rejected = core.commit(store.cache_dir, "Call", json.dumps(forged))
    assert rejected["errors"][0]["code"] == "MODULE_METADATA_EVIDENCE_REQUIRED"
    offered = core.serve(store.cache_dir)
    state = store.read_index()
    if route:
        assert offered["node"]["name"] == route
    else:
        assert state["run_state"] in core.TERMINAL_STATES
    assert not state["call_stack"] and not state["context"]
    assert all("Inside" not in entry["name"] for entry in state["catalog"])
    assert not (store.cache_dir / "_Call").exists()
    path = store.node_cache_path(state["program"]["name"], "Call", 1)
    row = store.read_json(path)
    assert row["payload"]["status"] == "FAIL" and row["payload"]["output"] == {}
    assert row["payload"]["evidence"] == {"artifacts": [], "sources": [], "tool_calls": []}
    assert row["payload"]["error_type"] == ("subgraph_not_found" if shape == "absent" else "module_metadata_invalid")
    marker = row["machine"]["module_load_failure"]
    assert marker["diagnostic"] == diagnostic and marker["document"] == "child.aisop.json"
    assert marker["source_sha256"] == (None if shape == "absent" else sha256(source.read_bytes()).hexdigest())
    assert marker["caller_step"] == "step1" and marker["caller_visit"] == 1
    sealed = path.read_bytes()
    assert core.commit(store.cache_dir, "Call", json.dumps(row["payload"]))["status"] == "REJECTED"
    assert path.read_bytes() == sealed


def test_unreached_still_unopened(caller):
    core, store, _ = caller("json", call=False)
    assert core.serve(store.cache_dir)["node"]["name"] == "Work"
    assert not store.read_index()["call_stack"]


def test_local_graph_resolution_precedes_external_failure(caller):
    core, store, _ = caller("roles", local=True)
    assert core.serve(store.cache_dir)["node"]["name"] == "Call/child.Inside"
    assert store.read_index()["call_stack"][-1]["doc"] == "main.aisop.json"


def test_legacy_protocol_preserves_unresolved_behaviour(caller):
    core, store, _ = caller("absent", protocol="AISOP V0.9.0")
    assert core.serve(store.cache_dir)["node"]["name"] == "Call"
    assert {row["code"] for row in store.read_index()["anomalies_summary"]} >= {"MODULE_UNRESOLVED_INLINE"}


def test_prior_prefix_and_source_survive_when_entire_target_is_absent(caller, monkeypatch):
    core, store, source = caller("absent", prefix=True)
    plan = core.serve(store.cache_dir)
    assert plan["module_execution"]["phase"] == "PRE_WORK"
    path, first, _ = submit_prefix(core, store, plan)
    write = core._write_index

    def interrupt(active_store, index):
        if index["nodes"]["Call"]["status"] == "FAILED":
            raise OSError("synthetic interrupt after writing the native failure")
        return write(active_store, index)

    with monkeypatch.context() as patch:
        patch.setattr(core, "_write_index", interrupt)
        with pytest.raises(OSError, match="native failure"):
            core.serve(store.cache_dir)
    row = store.read_json(path)
    native = row["continuations"][0]
    assert native["payload"]["error_type"] == "subgraph_not_found"
    assert core.dumps(dict(row, continuations=[])).encode() == first
    assert native["machine"]["module_load_failure"]["prefix_cache_sha256"] == sha256(first).hexdigest()
    partial = host.engine("lib.partial_commit")
    intent = partial.original_intent(store, store.read_index())
    assert partial.proof(store.cache_dir, store.read_index(), intent) is not None
    write_json(source, _program("normal", node="New"))
    assert partial.proof(store.cache_dir, store.read_index(), intent) is None
    assert not (store.cache_dir / "_Call").exists()

def test_ordinary_postwork_is_not_served_after_unresolved_call(caller):
    core, store, _ = caller("absent", post=True)
    assert core.serve(store.cache_dir)["node"]["name"] == "Exact"
    state = store.read_index()
    row = store.read_json(store.node_cache_path(state["program"]["name"], "Call", 1))
    assert row["payload"]["steps"] == {"done": [], "remaining": ["step1", "step2"], "not_applicable": []}


def test_unresolved_prefix_rejects_a_claimed_cache_skip(caller):
    core, store, _ = caller("absent", prefix=True)
    plan = core.serve(store.cache_dir)
    proposal = plan["payload_skeleton"]
    proposal.update(status="PASS", output={"unexpected": 1}, user_summary="Attempt a cache skip.",
                    module_control={"action": "skip", "cache_ref": "cache.json"},
                    steps={"done": ["step1", "step3"], "remaining": [], "not_applicable": ["step2"]})
    result = core.commit(store.cache_dir, "Call", json.dumps(proposal))
    assert result["errors"][0]["code"] == "MODULE_SKIP_INVALID", result
    assert store.read_index()["current"] == {"name": "Call", "visit": 1}


@pytest.mark.skipif(os.name != "nt", reason="Windows directory glob includes case aliases")
def test_bound_mixed_case_file_does_not_prove_absence(caller):
    core, store, path = caller("case-alias")
    original = path.parent / "child.AISOP.JSON"
    assert original.is_file()
    assert core.serve(store.cache_dir)["node"]["name"] == "Call"
    state = store.read_index()
    assert state["current"] == {"name": "Call", "visit": 1}
    assert state["nodes"]["Call"]["status"] not in ("FAILED", "DONE")
    assert not state["call_stack"] and not (store.cache_dir / "_Call").exists()
