from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys

import pytest

from helpers import HOST, QUESTION, route_payload
from soulrun import host
from test_external_target_first_use import _program


def fixture(soulrun, agent, tmp_path, *, ancestor=False, prefix=False, shape="loading"):
    from conftest import write_json

    folder = agent / "aiap/demo_aiap"
    child = _program(None, node="Never")
    root = _program("node", node="Call", delegate="middle" if ancestor else "bad")
    caller = _program("normal", node="Inner", delegate="bad") if ancestor else root
    root[0]["content"]["dispatch_requirements"] = {
        "schema_version": 1, "post_fix_review": False,
        "independent_nodes": [{"file": "main.aisop.json", "node": "Call", "isolation": "fresh_agent"}],
    }
    root[1]["content"]["functions"]["Call"]["execute_mode"] = "agent"
    name = "Inner" if ancestor else "Call"
    body = caller[1]["content"]
    body["aisop"]["main"]["Handled"] = {"next": ["End"]}
    body["functions"]["Handled"] = {"step1": "Record the failure."}
    body["functions"][name]["on_error"] = {"module_metadata_invalid": "Handled", "subgraph_not_found": "Handled"}
    if prefix:
        body["functions"][name].update(step1="Prepare the claim.", step2="RUN aisop.bad")
    write_json(folder / "main.aisop.json", root)
    if shape == "loading":
        write_json(folder / "bad.aisop.json", child)
    elif shape == "json":
        (folder / "bad.aisop.json").write_bytes(b"[malformed\n")
    if ancestor:
        write_json(folder / "middle.aisop.json", caller)
    run = soulrun(user_message=QUESTION, aiap=folder, session_id="parent-767",
                  soulrun_cache_dir=tmp_path / "c", channel="cli", **(HOST | {"host_tools":{"agent":True}}))
    core = host.engine("lib.engine_core")
    store = core.RunStore(Path(run.cache_dir))
    first = core.serve(store.cache_dir)
    committed = core.commit(store.cache_dir, "Router.match", json.dumps(route_payload(first, "demo_aiap")))
    assert committed["status"] == "COMMITTED", committed
    setup = core.serve(store.cache_dir)
    plan = setup["payload_skeleton"]
    plan.update(output="Call", outer_nodes_in_path=["Call"], user_summary="Plan the independent call.")
    committed = core.commit(store.cache_dir, "Router.cache-setup", json.dumps(plan))
    assert committed["status"] == "COMMITTED", committed
    issued = core.serve(store.cache_dir)
    dispatch = issued["dispatch"]
    assert dispatch["required"] and not issued["steps"]
    ticket = dispatch["ticket"]
    state = store.read_index()
    original = state["nodes"]["Call"]["dispatch"]
    assert original["state"] == "ISSUED"
    assert original["pool"] == "independent" and original["scope_root"] == {"node": "Call", "visit": 1}
    return core, store, ticket, original["bootstrap_sha256"]


def start(core, store, ticket, digest):
    status = core.observe_dispatch_start(store.cache_dir, digest, session_id="parent-767",
                                         tool_call_id="agent-767", event_id="agent-start-767",
                                         at=core.now_iso())
    assert status == {"status":"START_BOUND", "ticket":ticket}
    return store.cache_dir / f"_dispatch_start.{ticket}.json"


def assert_no_child(store):
    assert not any("Never" in entry["name"] for entry in store.read_index()["catalog"])
    assert not list(store.cache_dir.rglob("*Never*"))
    assert not store.read_index()["context"]


@pytest.mark.parametrize("shape,error_type,diagnostic", [
    ("loading", "module_metadata_invalid", "LOADING_MODE_TYPE_INVALID"),
    ("absent", "subgraph_not_found", "EXTERNAL_TARGET_ABSENT"),
    ("json", "module_metadata_invalid", "EXTERNAL_JSON_INVALID"),
])
def test_independent_child_process_owns_direct_failure(soulrun, agent, tmp_path, shape, error_type, diagnostic):
    core, store, ticket, digest = fixture(soulrun, agent, tmp_path, shape=shape)
    proof = start(core, store, ticket, digest)
    frozen = store.index_path.read_bytes()
    with pytest.raises(core.EngineError) as error:
        core.serve(store.cache_dir, agent_ticket="foreign-ticket")
    assert error.value.code == "DISPATCH_TICKET_INVALID"
    assert frozen == store.index_path.read_bytes()
    request = {
        "source": str(Path(__file__).resolve().parents[1] / "src"),
        "cache": str(store.cache_dir),
        "ticket": ticket,
    }
    worker = """
import json, sys
r = json.load(sys.stdin)
sys.path.insert(0, r['source'])
from soulrun import host
core = host.engine('lib.engine_core')
print(json.dumps(core.serve(r['cache'], agent_ticket=r['ticket']), ensure_ascii=False))
"""
    actual = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", "-c", worker],
                            input=json.dumps(request), text=True, encoding="utf-8",
                            capture_output=True, timeout=25)
    (tmp_path / "subagent.stdout").write_text(actual.stdout, encoding="utf-8")
    (tmp_path / "subagent.stderr").write_text(actual.stderr, encoding="utf-8")
    (tmp_path / "subagent.exit").write_text(str(actual.returncode), encoding="utf-8")
    assert actual.returncode == 0, actual.stderr
    reply = json.loads(actual.stdout)
    assert reply["node"]["name"] == "Call" and reply["steps"] == []
    assert reply["dispatch"]["closed"] and reply["dispatch"]["ticket"] == ticket
    state = store.read_index()
    assert state["current"] == {"name":"Handled","visit":1}
    assert state["nodes"]["Call"]["dispatch"]["state"] == "COMMITTED"
    assert state["dispatch"]["independent_claimed"] == 1
    assert not state["nodes"]["Handled"].get("serves")
    path = store.node_cache_path(state["program"]["name"], "Call", 1)
    row = store.read_json(path)
    marker = row["machine"]["module_load_failure"]["original_agent"]
    assert marker["ticket"] == ticket and marker["start_sha256"] == sha256(proof.read_bytes()).hexdigest()
    assert marker["scope_root"] == {"node": "Call", "visit": 1}
    assert row["payload"]["status"] == "FAIL"
    assert row["payload"]["error_type"] == error_type
    assert row["machine"]["module_load_failure"]["diagnostic"] == diagnostic
    assert_no_child(store)
    returned = core.record_dispatch_return(store.cache_dir, ticket, session_id="parent-767",
                                           tool_call_id="agent-767", event_id="worker-actual-return-767",
                                           at=core.now_iso(), status="completed", agent_id="fixture_767")
    assert returned["status"] == "RETURN_OBSERVED"
    (tmp_path / "host-bound-return.json").write_text(json.dumps(returned), encoding="utf-8")
    assert store.read_index()["nodes"]["Call"]["dispatch"]["state"] == "COMMITTED"
    assert store.read_json(store.cache_dir / returned["evidence_ref"]["path"])["result"]["status"] == "completed"
    frozen = path.read_bytes()
    with pytest.raises(core.EngineError) as error:
        core.serve(store.cache_dir, agent_ticket=ticket)
    assert error.value.code == "DISPATCH_TICKET_STALE"
    assert core.commit(store.cache_dir,"Call",json.dumps(row["payload"]),agent_ticket=ticket)["status"] == "REJECTED"
    assert path.read_bytes() == frozen
    assert core.serve(store.cache_dir)["node"]["name"] == "Handled"


def test_owner_continues_only_same_ancestor_after_nested_loader_failure(soulrun, agent, tmp_path):
    core, store, ticket, digest = fixture(soulrun, agent, tmp_path, ancestor=True)
    start(core, store, ticket, digest)
    reply = core.serve(store.cache_dir, agent_ticket=ticket)
    assert reply["node"]["name"] == "Call/middle.Handled"
    assert not reply["dispatch"]["closed"]
    state = store.read_index()
    assert state["nodes"]["Call"]["dispatch"]["state"] == "CLAIMED"
    assert state["dispatch"]["independent_claimed"] == 1
    assert len(state["call_stack"]) == 1
    assert_no_child(store)
    inner = state["nodes"]["Call/middle.Inner"]
    assert inner["status"] == "FAILED"
    cache = next(store.cache_dir.rglob("middle.Inner.json"))
    marker = store.read_json(cache)["machine"]["module_load_failure"]
    assert marker["original_agent"]["ticket"] == ticket
    assert marker["original_agent"]["scope_root"] == {"node": "Call", "visit": 1}


def test_prefix_original_claim_prevents_parent_takeover(soulrun, agent, tmp_path):
    core, store, ticket, digest = fixture(soulrun, agent, tmp_path, prefix=True)
    start(core, store, ticket, digest)
    original = core.serve(store.cache_dir, agent_ticket=ticket)
    payload = deepcopy(original["payload_skeleton"])
    payload.update(output={"prefix":"immutable"},user_summary="The original agent accepted pre-work.",
                   user_messages=[],user_message={"has":False,"items":[],"none_reason":"Synthetic prefix.",
                                                  "not_applicable":[]})
    reply = core.commit(store.cache_dir,"Call",json.dumps(payload),agent_ticket=ticket)
    assert reply["status"] == "COMMITTED", reply
    assert reply["module_execution"]["phase"] == "PRE_WORK_ACCEPTED"
    state = store.read_index()
    path = store.node_cache_path(state["program"]["name"], "Call", 1)
    original_bytes = path.read_bytes()
    assert not core.serve(store.cache_dir)["steps"]
    assert path.read_bytes() == original_bytes
    settled = core.serve(store.cache_dir,agent_ticket=ticket)
    assert settled["dispatch"]["closed"]
    now = store.read_json(path)
    assert now["payload"] == json.loads(original_bytes)["payload"]
    tail, = now["continuations"]
    assert tail["machine"]["module_load_failure"]["prefix_cache_sha256"] == sha256(original_bytes).hexdigest()
    assert_no_child(store)


def test_precise_ticket_without_host_start_cannot_record_loader_failure(soulrun, agent, tmp_path):
    core, store, ticket, digest = fixture(soulrun, agent, tmp_path)
    state = store.read_index()
    with pytest.raises(core.EngineError) as denied:
        core.serve(store.cache_dir, agent_ticket=ticket)
    assert denied.value.code == "MODULE_METADATA_AGENT_UNVERIFIED"
    path = store.node_cache_path(state["program"]["name"], "Call", 1)
    assert not path.exists()
    assert_no_child(store)
    claim = store.read_index()
    assert claim["nodes"]["Call"]["dispatch"]["state"] == "CLAIMED"
    assert claim["dispatch"]["independent_claimed"] == 1
    assert store.read_json(store.dispatch_path(ticket))["state"] == "CLAIMED"
    start(core, store, ticket, digest)
    reply = core.serve(store.cache_dir, agent_ticket=ticket)
    assert reply["dispatch"]["closed"] and path.exists()
    assert store.read_index()["dispatch"]["independent_claimed"] == 1


def test_claimed_agent_with_terminal_return_does_not_settle(soulrun, agent, tmp_path):
    core, store, ticket, digest = fixture(soulrun, agent, tmp_path, prefix=True)
    start(core, store, ticket, digest)
    first = core.serve(store.cache_dir, agent_ticket=ticket)
    assert first["node"]["name"] == "Call"
    receipt = core.record_dispatch_return(store.cache_dir, ticket, session_id="parent-767",
                                          tool_call_id="agent-767", event_id="agent-end-767",
                                          at=core.now_iso(), status="failed", agent_id="fixture_767")
    (tmp_path / "host-return.json").write_text(json.dumps(receipt), encoding="utf-8")
    assert receipt["status"] == "RETURN_OBSERVED", receipt
    before = store.read_index()
    assert before["nodes"]["Call"]["dispatch"]["exit_evidence"]
    try:
        result = core.serve(store.cache_dir, agent_ticket=ticket)
    except core.EngineError as stopped:
        assert stopped.code in {"DISPATCH_TICKET_STALE", "MODULE_METADATA_AGENT_UNVERIFIED"}
    else:
        assert not result["steps"] and result.get("dispatch", {}).get("required") is not True
    assert not store.node_cache_path(before["program"]["name"], "Call", 1).exists()
    assert_no_child(store)


@pytest.mark.parametrize("change", [False, True], ids=["original", "changed-host-start"])
def test_interrupted_agent_failure_preserves_original_intent(soulrun, agent, tmp_path, monkeypatch, change):
    import os

    core, store, ticket, digest = fixture(soulrun, agent, tmp_path)
    receipt = start(core, store, ticket, digest)
    prior_write = core._write_index
    def interrupt(run_store, state):
        if state["nodes"]["Call"]["status"] == "FAILED":
            raise OSError("interrupted original dispatch before index")
        return prior_write(run_store, state)
    with monkeypatch.context() as patch:
        patch.setattr(core, "_write_index", interrupt)
        with pytest.raises(OSError, match="dispatch before index"):
            core.serve(store.cache_dir, agent_ticket=ticket)
    before = store.read_index()
    assert before["current"] == {"name":"Call","visit":1}
    assert before["nodes"]["Call"]["dispatch"]["state"] == "CLAIMED"
    cache = store.node_cache_path(before["program"]["name"], "Call", 1)
    raw = cache.read_bytes()
    partial = host.engine("lib.partial_commit")
    row = partial.original_intent(store, before)
    assert row is not None
    assert partial.proof(store.cache_dir,before,row) is not None
    if change:
        changed = json.loads(receipt.read_bytes())
        changed["event_id"] = "different-original-event"
        receipt.write_text(json.dumps(changed), encoding="utf-8")
        assert partial.proof(store.cache_dir,before,row) is None
        with pytest.raises(core.EngineError) as stopped:
            core.serve(store.cache_dir)
        assert stopped.value.code == "ENGINE_ORPHAN_WRITE_SET_UNPROVEN"
        assert cache.read_bytes() == raw
        return
    with pytest.raises(core.EngineError) as stopped:
        core.serve(store.cache_dir)
    assert stopped.value.code == "ENGINE_ORPHAN_COMMIT_INTERRUPTED"
    source = Path(__file__).resolve().parents[1] / "src"
    script = """import json, sys
sys.path.insert(0, sys.argv[1])
from soulrun import host
core = host.engine('lib.engine_core')
for _ in range(2):
    result = core.serve(sys.argv[2])
    print(json.dumps({'node':result['node']['name'], 'completed':core.RunStore(sys.argv[2]).read_index()['completed']}))
"""
    actual = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", "-c", script,
                             str(source), str(store.cache_dir)],
                            env=dict(os.environ, SOULBOT_RESUME_INTERRUPTED_RUNS="1"),
                            capture_output=True, timeout=25)
    (tmp_path / "reentry.stdout").write_bytes(actual.stdout)
    (tmp_path / "reentry.stderr").write_bytes(actual.stderr)
    (tmp_path / "reentry.exit").write_text(str(actual.returncode), encoding="ascii")
    assert actual.returncode == 0, actual.stderr
    assert all(line["node"] == "Handled" and line["completed"].count({"name":"Call","visit":1}) == 1
               for line in map(json.loads,actual.stdout.splitlines()))
    assert cache.read_bytes() == raw
    assert store.read_index()["nodes"]["Call"]["dispatch"]["state"] == "COMMITTED"
    assert_no_child(store)


@pytest.mark.parametrize("corruption", ["nonobject", "bad-json", "oversized", "directory"])
def test_original_start_must_be_bounded_regular_json(soulrun, agent, tmp_path, corruption):
    core, store, ticket, digest = fixture(soulrun, agent, tmp_path)
    proof = start(core, store, ticket, digest)
    if corruption == "directory":
        proof.unlink()
        proof.mkdir()
    else:
        proof.write_bytes({"nonobject": b"[]", "bad-json": b"{", "oversized": b" " * (64 * 1024 + 1)}[corruption])
    with pytest.raises(core.EngineError) as refusal:
        core.serve(store.cache_dir, agent_ticket=ticket)
    assert refusal.value.code == "MODULE_METADATA_AGENT_UNVERIFIED"
    state = store.read_index()
    assert state["current"] == {"name": "Call", "visit": 1}
    assert state["nodes"]["Call"]["dispatch"]["state"] == "CLAIMED"
    assert not store.node_cache_path(state["program"]["name"], "Call", 1).exists()
    assert_no_child(store)
