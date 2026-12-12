"""Real native first-item settlement through the registered original host."""

import json
from pathlib import Path

import pytest

from conftest import write_json
from helpers import HOST, route_payload
from soulrun import SoulRunError, host
from test_external_document_metadata import _program


def _launch(soulrun, agent, tmp_path, *, source=None, structured_value=False, limit_on_error=False):
    package = agent / "aiap/demo_aiap"
    path = package / "main.aisop.json"
    fixture = _program("Produce")
    user = fixture[1]["content"]
    user["aisop"]["main"] = {
        "Produce": {"next": ["Batch"]}, "Batch": {"next": ["End"], "error": "Report"},
        "Report": {"next": ["End"]}, "End": {},
    }
    user["functions"] = {
        "Produce": {"step1": "Provide the local fixture.", "output_mapping": "state"},
        "Batch": {"map": {"items_path": "state.items", "iterator": "Check", "max_items": 1}},
        "Check": {"step1": source or "sys.assert('current_item == 2')"},
        "Report": {"step1": "Record the original failure."},
    }
    if structured_value:
        user["functions"]["Check"]["step2"] = "Return the original structured item and a JSON null."
    if limit_on_error:
        user["functions"]["Batch"]["on_error"] = {"map_item_limit":"Limit"}
        user["functions"]["Limit"] = {"step1":"Record the original pre-dispatch limit."}
        user["aisop"]["main"]["Limit"] = {"next":["End"]}
    write_json(path, fixture)
    ctx = soulrun(user_message="Check the original local fixture.", aiap=package,
                  session_id="map-899-native", soulrun_cache_dir=tmp_path / "cache", channel="cli", **HOST)
    core = host.engine("lib.engine_core")
    store = core.RunStore(Path(ctx.cache_dir))
    return ctx, core, store, path


def _land(owner, items):
    route = owner.serve()
    assert owner.commit("Router.match", route_payload(route, "demo_aiap"))["status"] == "COMMITTED"
    setup = owner.serve()["payload_skeleton"]
    setup.update(output="Produce > Batch", outer_nodes_in_path=["Produce","Batch"], user_summary="Original route.")
    assert owner.commit("Router.cache-setup", setup)["status"] == "COMMITTED"
    precursor = owner.serve()["payload_skeleton"]
    precursor.update(output={"items":items}, user_summary="Original collection.", steps={"done":["step1"],"remaining":[],"not_applicable":[]})
    precursor["user_message"] = {"has":False,"items":[],"none_reason":"Local fixture.","not_applicable":[]}
    assert owner.commit("Produce", precursor)["status"] == "COMMITTED"
    assert owner.serve()["map_first_use"] == {"state":"awaiting_host","position":0}


@pytest.mark.parametrize("items,expected,worker_exit", [([], "Engine.execute-report", None), ([2], "Engine.execute-report", 0), ([3], "Report", 3)])
def test_original_owner_runs_one_fixed_iterator(soulrun, agent, tmp_path, items, expected, worker_exit):
    ctx, core, store, path = _launch(soulrun, agent, tmp_path)
    owner = host.bind_bounded_map(ctx, entry_path=path)
    with pytest.raises(SoulRunError, match="MAP_OWNER_ALREADY_BOUND"):
        host.bind_bounded_map(ctx, entry_path=path)
    _land(owner, items)
    unowned = core.commit(store.cache_dir, "Batch", json.dumps({"node":"Batch","status":"PASS"}))
    assert unowned["errors"][0]["code"] == "MAP_ISOLATED_OWNER_REQUIRED"
    assert owner.settle_current()["status"] == "COMMITTED"
    index = store.read_index()
    assert index["current"]["name"] == expected
    receipts = list(store.cache_dir.glob("_map_first.*.result.json"))
    assert len(receipts) == (1 if items else 0)
    if receipts:
        assert store.read_json(receipts[0])["exit_code"] == worker_exit
    matching = [row for row in core._read_ledger(store) if row.get("kind") == "commit" and row.get("node") == "Batch"]
    assert len(matching) == 1
    owner.close()
    with pytest.raises(SoulRunError, match="MAP_OWNER_CLOSED"):
        owner.serve()


def test_default_root_still_rejects_without_fault_or_claim(soulrun, agent, tmp_path):
    _, core, store, _ = _launch(soulrun, agent, tmp_path)
    route = core.serve(store.cache_dir)
    core.commit(store.cache_dir, "Router.match", json.dumps(route_payload(route,"demo_aiap")))
    index = store.read_index()
    assert index["run_state"] == "FAILED" and "Batch" not in index["nodes"]
    assert "UNSUPPORTED_RESERVED_KEY" in json.dumps(index, ensure_ascii=False)
    assert not list(store.cache_dir.glob("_map_first.*"))


def test_owner_rejects_ineligible_identity_and_excess_before_claim(soulrun, agent, tmp_path):
    ctx, _, store, path = _launch(soulrun, agent, tmp_path)
    copy = tmp_path / "mismatch.aisop.json"
    copy.write_bytes(path.read_bytes())
    with pytest.raises(SoulRunError, match="MAP_SOURCE_NOT_OFFERED"):
        host.bind_bounded_map(ctx, entry_path=copy)
    owner = host.bind_bounded_map(ctx, entry_path=path)
    _land(owner,[2,2])
    assert owner.settle_current()["status"] == "COMMITTED"
    assert not list(store.cache_dir.glob("_map_first.*"))
    assert store.read_index()["current"]["name"] == "Report"


def test_original_parent_claim_launches_a_real_typed_ordinary_child(soulrun, agent, tmp_path):
    assertion = "sys.assert('current_item.enabled == true')"
    ctx, core, store, path = _launch(soulrun, agent, tmp_path, source=assertion)
    owner = host.bind_bounded_map(ctx, entry_path=path)
    item = {"enabled": True, "detail": {"none": None}, "labels": [7, None, "x"]}
    _land(owner,[item])
    child_agent = tmp_path / "a"
    package = child_agent / "aiap" / "iterator_aiap"
    (child_agent/"aisp").mkdir(parents=True)
    child_author = _program("Work")
    user = child_author[1]["content"]
    del user["user_input"]
    user["functions"]["Work"]["step1"] = assertion
    write_json(package/"main.aisop.json", child_author)
    child = owner.launch_structured_child(agent_dir=child_agent,package=package,
                                          cache_dir=tmp_path/"c",session_id="verified-child")
    child_store = core.RunStore(Path(child.cache_dir))
    bind = child_store.read_json(child_store.cache_dir/"_run_input.json")["map_item_launch"]
    claim, = (path for path in store.cache_dir.glob("_map_bounded_child.*.json") if not path.name.endswith(".launch.json"))
    launch, = store.cache_dir.glob("_map_bounded_child.*.launch.json")
    launch_record = store.read_json(launch)
    assert launch_record["claim_sha256"] == bind["origin"]["claim_sha256"]
    assert launch_record["child_trace"] == child_store.read_index()["trace_id"]
    assert launch_record["structured_input_sha256"] == child_store.read_index()["map_item_launch_sha256"]
    assert bind["origin"]["claim_sha256"] == host.engine("lib.run_store").sha256_bytes(claim.read_bytes())
    assert bind["origin"]["parent_trace"] == store.read_index()["trace_id"]
    assert bind["value"] == item and type(bind["value"]["enabled"]) is bool
    with pytest.raises(SoulRunError, match="MAP_FIRST_ALREADY_CLAIMED"):
        owner.launch_structured_child(agent_dir=child_agent,package=package,
                                       cache_dir=tmp_path/"repeat",session_id="other-child")
    assert not (tmp_path/"repeat").exists()

    def commit(name,payload):
        return core.commit(child_store.cache_dir,name,json.dumps(payload))

    route = core.serve(child_store.cache_dir)
    assert commit("Router.match",route_payload(route,"iterator_aiap"))["status"] == "COMMITTED"
    setup = core.serve(child_store.cache_dir)["payload_skeleton"]
    setup.update(output="Work",outer_nodes_in_path=["Work"],user_summary="Original child route.")
    assert commit("Router.cache-setup",setup)["status"] == "COMMITTED"
    work = core.serve(child_store.cache_dir)
    assert work["input_authority"]["context"]["current_item"] == item
    payload = work["payload_skeleton"]
    payload.update(output={"value":item}, user_summary="Read the original typed item.",
                   steps={"done":["step1"],"remaining":[],"not_applicable":[]})
    payload["user_message"] = {"has":False,"items":[],"none_reason":"Local fixture.","not_applicable":[]}
    false_item = {**item,"enabled":1}
    payload["evidence"]["sys_assert_results"] = [{"step":"step1","expression":"current_item.enabled == true",
                                                 "context_snapshot":{"current_item":false_item},"result":True}]
    snapshot = child_store.index_path.read_bytes(),child_store.evidence_path.read_bytes()
    assert commit("Work",payload)["errors"][0]["code"] == "ASSERTION_RESULT_MISMATCH"
    assert snapshot == (child_store.index_path.read_bytes(),child_store.evidence_path.read_bytes())
    payload["evidence"]["sys_assert_results"][0]["context_snapshot"] = {}
    assert commit("Work",payload)["status"] == "COMMITTED"
    entry = core._catalog_entry(child_store.read_index(),"Work")
    fact = child_store.read_json(core._cache_path_for(child_store,child_store.read_index(),entry,1))
    assert fact["payload"]["output"] == {"value":item} and fact["machine"]["map_item_launch"]["origin"] == bind["origin"]
    assert store.read_index()["current"]["name"] == "Batch"
    with pytest.raises(SoulRunError, match="MAP_ORIGINAL_CHILD_PENDING"):
        owner.settle_current()
    assert not list(store.cache_dir.glob("_map_first.*"))
