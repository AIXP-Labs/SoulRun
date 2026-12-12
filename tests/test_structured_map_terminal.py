"""A real ordinary child terminal settles the original bounded parent once."""

from pathlib import Path

import pytest

from conftest import write_json
from helpers import route_payload
from soulrun import SoulRunError, host
from soulrun import _cmd
from test_bounded_map_owner import _land, _launch
from test_external_document_metadata import _program


_REPORT = (
    "The ordinary child inspected the original structured local input at its authored Work node. "
    "The assertion read the original current item binding retained by the local engine. "
    "Its stdout and native run evidence were recorded, and this report does not replace the "
    "original result. The local fixture used no external tools, network, or external account. "
    "The parent may verify this occurrence in the original independent cache and retain each "
    "result's distinction between explicitly mapped value and no authored value. "
    "The child launch retained the exact parent visit, item ordinal, accepted precursor digest, "
    "and original iteration document. The child Work receipt records its native assertion. "
    "The parent still owns final settlement, including all checks on the immutable original result."
)


def _commit(store, node, payload):
    answer = _cmd.run("node-commit",cache_dir=store.cache_dir,node=node,payload=payload,timeout=20)
    assert answer.ok and answer.json()["status"] == "COMMITTED", (answer.stderr,answer.stdout)
    return answer


def _finish_child(core, child, item, mapped):
    first = core.serve(child.cache_dir)
    _commit(child,"Router.match",route_payload(first,"iterator_aiap"))
    plan = core.serve(child.cache_dir)["payload_skeleton"]
    plan.update(output="Work",outer_nodes_in_path=["Work"],user_summary="The authored local child.")
    _commit(child,"Router.cache-setup",plan)
    work = core.serve(child.cache_dir)
    assert work["input_authority"]["context"]["current_item"] == item
    proposal = work["payload_skeleton"]
    steps = ["step1","step2"] if mapped else ["step1"]
    proposal.update(user_summary="Read the original structured value.", output=[item,None] if mapped else {},
                    steps={"done":steps,"remaining":[],"not_applicable":[]})
    proposal["user_message"] = {"has":False,"items":[],"none_reason":"Local fixture.","not_applicable":[]}
    proposal["evidence"]["sys_assert_results"] = [{"step":"step1","expression":"current_item.enabled == true",
                                                    "context_snapshot":{},"result":True}]
    _commit(child,"Work",proposal)
    report = core.serve(child.cache_dir)["payload_skeleton"]
    report.update(user_summary=_REPORT,explain="Account for the bounded original Work.")
    report["semantics"].update(intent="Check the original item.",result_summary="Committed the original Work.",functional_status="PASS")
    for row in report["semantics"]["per_node"]:
        row.update(material_action="Read the original current_item.",result="The original local assertion passed.")
    _commit(child,"Engine.execute-report",report)
    final = core.serve(child.cache_dir)["payload_skeleton"]
    final["semantics"]["final_answer"] = _REPORT
    _commit(child,"Engine.final-answer",final)
    assert child.read_index()["run_state"] == "COMPLETED"


@pytest.mark.parametrize("mapped,cut",[(False,False),(True,True)])
def test_actual_child_terminal_drives_native_parent_once(soulrun, agent, tmp_path, monkeypatch, mapped, cut):
    assertion = "sys.assert('current_item.enabled == true')"
    ctx, core, parent, path = _launch(soulrun,agent,tmp_path,source=assertion,structured_value=mapped)
    owner = host.bind_bounded_map(ctx,entry_path=path)
    item = {"enabled":True,"nested":{"null":None},"items":[7,None]}
    _land(owner,[item])
    child_agent = tmp_path / "a"
    package = child_agent / "aiap" / "iterator_aiap"
    (child_agent / "aisp").mkdir(parents=True)
    program = _program("Work")
    source = program[1]["content"]
    del source["user_input"]
    source["functions"]["Work"] = {"step1":assertion}
    if mapped:
        source["functions"]["Work"].update(step2="Return the original structured item and a JSON null.",
                                           output_mapping="iterator_result")
    write_json(package/"main.aisop.json",program)
    child_ctx = owner.launch_structured_child(agent_dir=child_agent,package=package,cache_dir=tmp_path/"c",session_id="owned")
    child = core.RunStore(Path(child_ctx.cache_dir))
    before = parent.index_path.read_bytes(),parent.evidence_path.read_bytes()
    with pytest.raises(SoulRunError,match="MAP_STRUCTURED_CHILD_NOT_COMPLETED"):
        owner.settle_structured_child()
    assert before == (parent.index_path.read_bytes(),parent.evidence_path.read_bytes())
    assert not list(parent.cache_dir.glob("_map_bounded_child.*.terminal.json"))
    _finish_child(core,child,item,mapped)
    work = core._cache_path_for(child,child.read_index(),core._catalog_entry(child.read_index(),"Work"),1)
    child_bytes = child.index_path.read_bytes(),child.evidence_path.read_bytes(),work.read_bytes()
    if cut:
        def interrupt(*args, **kwargs):
            raise OSError("Cut before parent index replacement")
        with monkeypatch.context() as patch:
            patch.setattr(core,"_write_index",interrupt)
            with pytest.raises(OSError,match="before parent index"):
                owner.settle_structured_child()
        assert parent.read_index()["current"]["name"] == "Batch"
        partial = host.engine("lib.partial_commit")
        index = parent.read_index()
        intent = partial.original_intent(parent,index)
        assert intent and partial.proof(parent.cache_dir,index,intent) is None
        final_text = child.cache_dir / "_final_user_answer.txt"
        final_bytes = final_text.read_bytes()
        with owner._scope():
            assert partial.proof(parent.cache_dir,index,intent)
            work.write_bytes(child_bytes[2]+b"\n")
            assert partial.proof(parent.cache_dir,index,intent) is None
            work.write_bytes(child_bytes[2])
            final_text.write_bytes(final_bytes+b"\n")
            assert partial.proof(parent.cache_dir,index,intent) is None
            final_text.write_bytes(final_bytes)
            assert partial.proof(parent.cache_dir,index,intent)
        monkeypatch.setenv("SOULBOT_RESUME_INTERRUPTED_RUNS","1")
        assert owner.serve()["node"]["name"] == "Engine.execute-report"
    else:
        assert owner.settle_structured_child()["status"] == "COMMITTED"
    assert parent.read_index()["current"]["name"] == "Engine.execute-report"
    with pytest.raises(SoulRunError,match="MAP_(?:ACTIVATION_UNAVAILABLE|STRUCTURED_CHILD_OWNER_REQUIRED)"):
        owner.settle_structured_child()
    end, = parent.cache_dir.glob("_map_bounded_child.*.terminal.json")
    expected = {"status":"value","value":[item,None]} if mapped else {"status":"no_value"}
    assert parent.read_json(end)["terminal"]["cell"] == expected
    index = parent.read_index()
    batch = core._cache_path_for(parent,index,core._catalog_entry(index,"Batch"),1)
    evidence = parent.read_json(batch)["machine"]["map_first_settlement"]
    assert evidence["private_cells"] == [expected] and evidence["terminal_positions"] == [0]
    assert len([row for row in core._read_ledger(parent) if row["kind"]=="commit" and row["node"]=="Batch"]) == 1
    assert child_bytes == (child.index_path.read_bytes(),child.evidence_path.read_bytes(),work.read_bytes())


def test_original_max_items_routes_explicit_error_and_has_no_worker(soulrun,agent,tmp_path,monkeypatch):
    ctx, core, store, path = _launch(soulrun,agent,tmp_path,limit_on_error=True)
    owner = host.bind_bounded_map(ctx,entry_path=path)
    _land(owner,[2,3])
    driver = host.engine("lib.map_first_dispatch")
    monkeypatch.setattr(driver,"_launch_once",lambda *a,**k: pytest.fail("The limit must refuse before worker startup"))
    assert owner.settle_current()["status"] == "COMMITTED"
    index = store.read_index()
    assert index["current"]["name"] == "Limit"
    entry = core._catalog_entry(index,"Batch")
    record = store.read_json(core._cache_path_for(store,index,entry,1))
    assert record["payload"]["status"] == "FAIL" and record["payload"]["error_type"] == "map_item_limit"
    proof = record["machine"]["map_first_settlement"]
    assert proof["item_limit_failure"] == {"max_items":1,"available":2}
    assert proof["terminal_positions"] == [] and proof["private_cells"] is None and proof["claim_sha256"] is None
    assert not list(store.cache_dir.glob("_map_first.*")) and not list(store.cache_dir.glob("_map_bounded_child.*"))
    assert owner.serve()["node"]["name"] == "Limit"
