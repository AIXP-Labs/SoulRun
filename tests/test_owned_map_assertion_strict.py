"""Strict boolean equality for an original SDK-owned structured map item."""
import hashlib
import json
from pathlib import Path

import pytest

from conftest import write_json
from helpers import route_payload
from soulrun import SoulRunError, _cmd, host
from test_bounded_map_owner import _land, _launch
from test_external_document_metadata import _program
from test_structured_map_terminal import _commit

EXPR = "current_item.enabled == true"
CASES = (
    ("boolean", {"enabled": True}, True, {}, "passed"),
    ("numeric-claim-true", {"enabled": 1}, True, {}, "mismatch"),
    ("numeric-claim-false", {"enabled": 1}, False, {}, "failed"),
    ("boolean-false", {"enabled": False}, False, {}, "failed"),
    ("null", {"enabled": None}, False, {}, "failed"),
    ("object", {"enabled": {"nested": True}}, False, {}, "failed"),
    ("string", {"enabled": "true"}, False, {}, "failed"),
    ("missing", {"detail": "no flag"}, True, {}, "undefined"),
    ("range", {"enabled": 9007199254740992}, False, {}, "range"),
    ("snapshot-spoof", {"enabled": 1}, True, {"current_item": {"enabled": True}}, "mismatch"),
)


def _hashes(store):
    return {
        "index": hashlib.sha256(store.index_path.read_bytes()).hexdigest(),
        "ledger": hashlib.sha256(store.evidence_path.read_bytes()).hexdigest(),
    }


def _route_work(core, store):
    _commit(store, "Router.match", route_payload(core.serve(store.cache_dir), "iterator_aiap"))
    setup = core.serve(store.cache_dir)["payload_skeleton"]
    setup.update(output="Work", outer_nodes_in_path=["Work"], user_summary="The authored local child.")
    _commit(store, "Router.cache-setup", setup)
    return core.serve(store.cache_dir)


def _proposal(work, expr, result, snapshot):
    request = work["payload_skeleton"]
    request.update(user_summary="Read the original input for this fixture.", output={},
                   steps={"done": ["step1"], "remaining": [], "not_applicable": []})
    request["user_message"] = {"has": False, "items": [], "none_reason": "Local fixture.", "not_applicable": []}
    request["evidence"]["sys_assert_results"] = [
        {"step": "step1", "expression": expr, "context_snapshot": snapshot, "result": result}
    ]
    return request


@pytest.mark.parametrize("item,result,snapshot,expected", [row[1:] for row in CASES], ids=[row[0] for row in CASES])
def test_original_value(soulrun, agent, tmp_path, item, result, snapshot, expected):
    assertion = "sys.assert('" + EXPR + "')"
    ctx, core, parent, source = _launch(soulrun, agent, tmp_path, source=assertion)
    owner = host.bind_bounded_map(ctx, entry_path=source)
    _land(owner, [item])
    child_agent = tmp_path / "a"
    (child_agent / "aisp").mkdir(parents=True)
    package = child_agent / "aiap" / "iterator_aiap"
    program = _program("Work")
    user = program[1]["content"]
    del user["user_input"]
    user["functions"]["Work"] = {"step1": assertion}
    write_json(package / "main.aisop.json", program)
    child_ctx = owner.launch_structured_child(agent_dir=child_agent, package=package,
                                              cache_dir=tmp_path / "c", session_id="owned")
    child = core.RunStore(Path(child_ctx.cache_dir))
    work = _route_work(core, child)
    authoritative = work["input_authority"]["context"]["current_item"]
    assert json.dumps(authoritative, sort_keys=True) == json.dumps(item, sort_keys=True)
    before, parent_before = _hashes(child), _hashes(parent)
    request = _proposal(work, "informational model expression", result, snapshot)
    reply = _cmd.run("node-commit", cache_dir=child.cache_dir, node="Work", payload=request, timeout=20)
    after = _hashes(child)
    output = reply.json()
    index = child.read_index()
    entry = core._catalog_entry(index, "Work")
    path = core._cache_path_for(child, index, entry, 1)
    recorded = child.read_json(path) if child.exists_path(path) else None
    error = (output.get("errors") or [{}])[0]
    if output["status"] == "COMMITTED":
        observed = "failed" if recorded["machine"]["assertion_failed"] else "passed"
    elif ("AISOP_E_EXPR_UNDEFINED" in json.dumps(error, ensure_ascii=False)
          or "Undefined variable" in json.dumps(error, ensure_ascii=False)):
        observed = "undefined"
    elif "AISOP_E_EXPR_RANGE" in json.dumps(error, ensure_ascii=False):
        observed = "range"
    else:
        assert error["code"] == "ASSERTION_RESULT_MISMATCH", output
        observed = "mismatch"
    with pytest.raises(SoulRunError, match="MAP_STRUCTURED_CHILD_NOT_COMPLETED"):
        owner.settle_structured_child()
    parent_after = _hashes(parent)
    assert observed == expected
    assert parent_before == parent_after and parent.read_index()["current"]["name"] == "Batch"
    assert not list(parent.cache_dir.glob("_map_bounded_child.*.terminal.json"))
    if observed in {"mismatch", "undefined", "range"}:
        assert before == after and index["current"]["name"] == "Work" and recorded is None
    elif observed == "failed":
        assert recorded["machine"]["assertion_failed"] is True
        assert index["run_state"] == "FAILED"
    else:
        assert recorded["machine"]["assertion_failed"] is False
        assert index["current"]["name"] == "Engine.execute-report"


@pytest.mark.parametrize(("expr", "has_anomaly"), [
    pytest.param("(selected == true)", False, id="legacy-parenthesized"),
    pytest.param("selected in values", True, id="legacy-outside-grammar"),
    pytest.param(EXPR, False, id="ordinary-unbound-map-shaped"),
])
def test_non_owned_behavior(soulrun, agent, tmp_path, expr, has_anomaly):
    source = agent / "aiap" / "iterator_aiap"
    program = _program("Work")
    program[1]["content"]["functions"]["Work"] = {"step1": "sys.assert('" + expr + "')"}
    write_json(source / "main.aisop.json", program)
    ctx = soulrun(user_message="A separate local control.", agent_dir=agent, aiap=source,
                  soulrun_cache_dir=tmp_path / "c", session_id="no-original-map", channel="cli")
    core = host.engine("lib.engine_core")
    store = core.RunStore(Path(ctx.cache_dir))
    work = _route_work(core, store)
    request = _proposal(work, expr, True, {"selected": 1, "values": [], "current_item": {"enabled": 1}})
    reply = _cmd.run("node-commit", cache_dir=store.cache_dir, node="Work", payload=request, timeout=20)
    index = store.read_index()
    entry = core._catalog_entry(index, "Work")
    path = core._cache_path_for(store, index, entry, 1)
    record = store.read_json(path) if store.exists_path(path) else None
    assert reply.ok and reply.json()["status"] == "COMMITTED"
    assert record["machine"]["assertion_failed"] is False and not record["machine"].get("map_item_launch")
    assert ("ASSERT_EXPRESSION_UNSUPPORTED" in json.dumps(record, ensure_ascii=False)) is has_anomaly
