from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path

import pytest

from conftest import write_json
from helpers import HOST, route_payload
from soulrun import SoulRunError, host
from test_external_document_metadata import _program


def _tree(soulrun, agent, tmp_path, value, *, read_step=None):
    folder = agent / "aiap/demo_aiap"
    document = _program("Produce")
    user = document[1]["content"]
    user["aisop"]["main"].update(Produce={"next": ["Read"]},
                              Read={"next": ["End"]})
    user["functions"]["Produce"]["output_mapping"] = "selected"
    user["functions"]["Read"] = {"step1": read_step or "sys.state.get('selected') -> state_copy",
                                "step2": "Use the verified original state."}
    path = folder / "main.aisop.json"
    write_json(path, document)
    ctx = soulrun(user_message="Exercise a locally verified read.", aiap=folder,
                  session_id="state932", soulrun_cache_dir=tmp_path / "cache", channel="cli", **HOST)
    core = host.engine("lib.engine_core")
    store = core.RunStore(Path(ctx.cache_dir))
    routed = core.serve(store.cache_dir)
    assert core.commit(store.cache_dir, "Router.match", json.dumps(route_payload(routed, "demo_aiap")))["status"] == "COMMITTED"
    setup = core.serve(store.cache_dir)["payload_skeleton"]
    setup.update(output="Produce > Read", outer_nodes_in_path=["Produce", "Read"], user_summary="Plan a read.")
    assert core.commit(store.cache_dir, "Router.cache-setup", json.dumps(setup))["status"] == "COMMITTED"
    source = core.serve(store.cache_dir)["payload_skeleton"]
    _done(source, value)
    result = core.commit(store.cache_dir, "Produce", json.dumps(source))
    assert result["status"] == "COMMITTED", result
    assert store.read_index()["context"]["selected"] == value
    return ctx, core, store, path


def _done(skeleton, output, *steps):
    skeleton.update(output=output, user_summary="Records this local result.",
                    steps={"done": list(steps or ("step1",)), "remaining": [], "not_applicable": []},
                    user_message={"has": False, "items": [], "none_reason": "Local fixture.", "not_applicable": []})
    return skeleton


def test_ordinary_state_get_preserves_a_legitimate_report(soulrun, agent, tmp_path):
    value = {"id": "actual", "missing": None}
    _, core, store, _ = _tree(soulrun, agent, tmp_path, value)
    served = core.serve(store.cache_dir)
    assert served["input_authority"]["context"]["selected"] == value
    assert not served["input_authority"].get("node_local_bindings")
    candidate = _done(deepcopy(served["payload_skeleton"]), {"consumed": "actual"}, "step1", "step2")
    candidate["vars"] = {"state_copy": value}
    candidate["evidence"]["tool_calls"] = [{"tool": "state", "purpose": "report state read",
                                            "step": "step1", "sys_call": "sys.state.get"}]
    emission = core.commit(store.cache_dir, "Read", json.dumps(candidate))
    assert emission["status"] == "COMMITTED", emission
    index = store.read_index()
    cache = store.node_cache_path(index["program"]["name"], "Read", 1)
    assert store.read_json(cache)["payload"]["vars"] == {"state_copy": value}
    assert index["context"] == {"selected": value}



def _entry(ctx, path):
    return host.bind_state_get(ctx, entry_path=path, node="Read", visit=1)


def _read_payload(reply, value):
    payload = _done(deepcopy(reply["payload_skeleton"]), {"consumed": True}, "step1", "step2")
    payload["vars"] = {"state_copy": value}
    return payload


def test_original_state_read_is_node_local_and_machine_observed(soulrun, agent, tmp_path):
    value = {"nested": [None, False, 0, "", [], {}], "name": "current"}
    ctx, core, store, path = _tree(soulrun, agent, tmp_path, value)
    before = store.index_path.read_bytes()
    reader = _entry(ctx, path)
    assert store.index_path.read_bytes() == before
    with pytest.raises(SoulRunError, match="STATE_GET_SCOPE"):
        reader.commit({})
    assert store.index_path.read_bytes() == before
    served = reader.serve()
    assert served["input_authority"]["node_local_bindings"] == {"state_copy": value}
    witness = served["input_authority"]["native_state_get"]
    assert witness["producer"]["node"] == "Produce" and witness["producer"]["visit"] == 1
    assert witness["trace_id"] == store.read_index()["trace_id"]
    before_rejection = store.index_path.read_bytes()
    mismatch = reader.commit(_read_payload(served, {"nested": [None, 0, 0, "", [], {}]}))
    assert mismatch["status"] == "REJECTED" and mismatch["errors"][0]["code"] == "STATE_GET_BINDING_MISMATCH", mismatch
    assert store.index_path.read_bytes() == before_rejection
    noncanonical = reader.commit(_read_payload(served, "\ud800"))
    assert noncanonical["errors"][0]["code"] == "STATE_GET_BINDING_MISMATCH", noncanonical
    assert store.index_path.read_bytes() == before_rejection
    duplicate = _read_payload(served, value)
    duplicate["evidence"]["tool_calls"] = [{"tool":"state","purpose":"duplicate reported read","step":"step1"}]
    rejected = reader.commit(duplicate)
    assert rejected["errors"][0]["code"] == "STATE_GET_BINDING_MISMATCH", rejected
    assert store.index_path.read_bytes() == before_rejection
    accepted = reader.commit(_read_payload(served, value))
    assert accepted["status"] == "COMMITTED", accepted
    current = store.read_index()
    cache = store.read_json(store.node_cache_path(current["program"]["name"], "Read", 1))
    assert cache["machine"]["native_state_get"] == witness
    assert cache["payload"]["vars"] == {"state_copy": value}
    assert cache["payload"]["evidence"]["tool_calls"] == []
    assert current["context"] == {"selected": value}
    after = store.index_path.read_bytes()
    with pytest.raises(SoulRunError, match="STATE_GET_SCOPE"):
        reader.commit(_read_payload(served, value))
    assert store.index_path.read_bytes() == after


@pytest.mark.parametrize(("read_step", "code"), [
    ("sys.state.get('absent') -> state_copy", "STATE_GET_MISSING"),
    ("sys.state.get('selected', 'other') -> state_copy", "STATE_GET_UNSUPPORTED"),
    ("sys.state.get(selected) -> state_copy", "STATE_GET_UNSUPPORTED"),
])
def test_unsupported_or_absent_read_keeps_original_index(soulrun, agent, tmp_path, read_step, code):
    ctx, _, store, path = _tree(soulrun, agent, tmp_path, {"state": "actual"}, read_step=read_step)
    before = store.index_path.read_bytes()
    with pytest.raises(SoulRunError, match=code):
        _entry(ctx, path)
    assert store.index_path.read_bytes() == before


def test_wrong_scope_and_later_stop_cannot_expose_state(soulrun, agent, tmp_path):
    ctx, _, store, path = _tree(soulrun, agent, tmp_path, {"state": "actual"})
    before = store.index_path.read_bytes()
    with pytest.raises(SoulRunError, match="STATE_GET_CONTEXT_MISMATCH"):
        _entry(replace(ctx, session_id="unrelated"), path)
    with pytest.raises(SoulRunError, match="STATE_GET_SCOPE"):
        host.bind_state_get(ctx, entry_path=path, node="Read", visit=2)
    assert store.index_path.read_bytes() == before
    reader = _entry(ctx, path)
    served = reader.serve()
    stop = host.stop(store.cache_dir, "state-get-stop")
    assert stop["run_state"] == "RUNNING" and host.engine("lib.stop_state").stop_fence(store.cache_dir)
    before_stop = store.index_path.read_bytes()
    with pytest.raises(SoulRunError, match="STATE_GET_STOPPED"):
        reader.commit(_read_payload(served, {"state": "actual"}))
    assert store.index_path.read_bytes() == before_stop


def test_rechecks_native_producer_before_state_release(soulrun, agent, tmp_path):
    ctx, _, store, path = _tree(soulrun, agent, tmp_path, {"state": "actual"})
    reader = _entry(ctx, path)
    index = store.read_index()
    producer = store.node_cache_path(index["program"]["name"], "Produce", 1)
    producer.write_bytes(producer.read_bytes() + b" ")
    before = store.index_path.read_bytes()
    with pytest.raises(SoulRunError, match="STATE_GET_PROOF_CHANGED"):
        reader.serve()
    assert store.index_path.read_bytes() == before



@pytest.mark.parametrize("value", [None, [], "literal"])
def test_present_state_values_do_not_become_missing(soulrun, agent, tmp_path, value):
    ctx, _, store, path = _tree(soulrun, agent, tmp_path, value)
    reader = _entry(ctx, path)
    served = reader.serve()
    assert served["input_authority"]["node_local_bindings"] == {"state_copy": value}
    assert reader.commit(_read_payload(served, value))["status"] == "COMMITTED"
    assert "state_copy" not in store.read_index()["context"]


def test_fresh_wrong_sdk_cache_is_not_current_original_occurrence(soulrun, agent, tmp_path):
    ctx, _, store, path = _tree(soulrun, agent, tmp_path / "original", {"state": "a"})
    peer, _, peer_store, _ = _tree(soulrun, agent, tmp_path / "peer", {"state": "b"})
    original = {run.cache_dir: run.index_path.read_bytes() for run in (store, peer_store)}
    assert ctx.session_id == peer.session_id and ctx.turn_id == peer.turn_id
    assert ctx.data["trace_id"] != peer.data["trace_id"]
    with pytest.raises(SoulRunError, match="STATE_GET_CONTEXT_MISMATCH"):
        _entry(replace(ctx, cache_dir=peer.cache_dir), path)
    assert {run.cache_dir: run.index_path.read_bytes() for run in (store, peer_store)} == original
