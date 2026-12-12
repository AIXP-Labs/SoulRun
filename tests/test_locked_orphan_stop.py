"""The public orphan recovery honours the native Stop fence under its run lock."""

import json
from pathlib import Path

import pytest

from conftest import write_json
from helpers import HOST, route_payload
from soulrun import host
from test_external_document_metadata import _program


def _stranded(soulrun, agent, tmp_path, monkeypatch):
    document = _program("Collect")
    user = document[1]["content"]
    user["aisop"]["main"].update(Collect={"next": ["After"]}, After={"next": ["End"]})
    user["functions"]["After"] = {"step1": "Record the original successor."}
    folder = agent / "aiap" / "demo_aiap"
    write_json(folder / "main.aisop.json", document)
    ctx = soulrun(user_message="Record the original result.", aiap=folder, session_id="locked-orphan",
                  soulrun_cache_dir=tmp_path / "cache", channel="cli", **HOST)
    core = host.engine("lib.engine_core")
    store = core.RunStore(ctx.cache_dir)
    routing = core.serve(store.cache_dir)
    assert core.commit(store.cache_dir, "Router.match", json.dumps(route_payload(routing, "demo_aiap")))["status"] == "COMMITTED"
    setup = core.serve(store.cache_dir)["payload_skeleton"]
    setup.update(output="Collect > After", outer_nodes_in_path=["Collect", "After"], user_summary="Plan the original graph.")
    assert core.commit(store.cache_dir, "Router.cache-setup", json.dumps(setup))["status"] == "COMMITTED"
    proposal = core.serve(store.cache_dir)["payload_skeleton"]
    proposal.update(
        output={"original": True}, user_summary="Record this isolated value.",
        steps={"done": ["step1"], "remaining": [], "not_applicable": []},
        user_message={"has": False, "items": [], "not_applicable": [], "none_reason": "Local fixture."},
    )
    text = json.dumps(proposal)
    original = core._write_index

    def interrupted(target, index):
        if target.cache_dir == store.cache_dir and index["current"] == {"name": "After", "visit": 1}:
            raise OSError("Fixture stopped before index replacement.")
        return original(target, index)

    observation = host.engine("lib.write_observation")
    with monkeypatch.context() as cut:
        cut.setattr(core, "_write_index", interrupted)
        with observation.suboperation("node_commit", store.cache_dir):
            observation.bind_request(node="Collect", agent_ticket=None, interpretation=False, payload_text=text)
            with pytest.raises(OSError, match="before index replacement"):
                core.commit(store.cache_dir, "Collect", text)
    index = store.read_index()
    partial = host.engine("lib.partial_commit")
    assert partial.proof(store.cache_dir, index, partial.original_intent(store, index))
    assert index["current"] == {"name": "Collect", "visit": 1}
    return core, store


@pytest.mark.parametrize("case", ["normal", "stop_wins", "changed_proof"])
def test_public_next_node_obeys_stop_during_orphan_recovery(soulrun, agent, tmp_path, monkeypatch, capsys, case):
    monkeypatch.setenv("SOULBOT_RESUME_INTERRUPTED_RUNS", "1")
    core, store = _stranded(soulrun, agent, tmp_path, monkeypatch)
    ledger = store.evidence_path.read_bytes()
    tools_dir = Path(core.__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(tools_dir))
    import next_node

    stop_state = host.engine("lib.stop_state")
    if case == "stop_wins":
        first = True
        stop_fence = stop_state.stop_fence

        def stop_after_first_check(cache_dir):
            nonlocal first
            result = stop_fence(cache_dir)
            if first:
                first = False
                assert result is None
                assert host.stop(store.cache_dir, "test-stop-before-orphan-recovery")["action"] == "STOPPED"
            return result

        monkeypatch.setattr(stop_state, "stop_fence", stop_after_first_check)
    if case == "changed_proof":
        index = store.read_index()
        path = core._cache_path_for(store, index, core._catalog_entry(index, "Collect"), 1)
        path.write_bytes(path.read_bytes() + b" ")
    capsys.readouterr()
    actual = next_node.main(["--cache-dir", str(store.cache_dir), "--json"])
    reply = json.loads(capsys.readouterr().out)
    assert store.evidence_path.read_bytes() == ledger
    final = store.read_index()
    stopped = case != "normal"
    assert actual == (2 if stopped else 0), reply
    assert final["current"] == {"name": "Collect" if stopped else "After", "visit": 1}
    assert sum(item["name"] == "Collect" for item in final["completed"]) == int(not stopped)
    assert (final["nodes"].get("After") or {}).get("serves", 0) == int(not stopped)
    if stopped:
        code = "RUN_STOPPED_BY_HUMAN" if case == "stop_wins" else "ENGINE_ORPHAN_WRITE_SET_UNPROVEN"
        assert reply["errors"][0]["code"] == code
        assert not list((store.cache_dir / "_orphan_recoveries").glob("*.json"))
