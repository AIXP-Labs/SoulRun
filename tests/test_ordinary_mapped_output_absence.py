"""Author-declared output mapping fails before success when output is absent."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path

import pytest

from conftest import AIAP_DOC, write_json
from helpers import HOST, QUESTION, route_payload
from soulrun import host


def _setup(soulrun, agent, tmp_path, *, protocol="AISOP V1.0.0", mapping=True,
           preserve=False, assertion=False, exact=True, with_gate=False):
    folder = agent / "aiap/demo_aiap"
    doc = deepcopy(AIAP_DOC)
    doc[0]["content"].update(protocol=protocol, flow_format="jsonflow", loading_mode="normal")
    graph = {"Work": {"next": ["Success"], "error": "Fallback"},
             "Success": {"next": ["End"]}, "Fallback": {"next": ["End"]},
             "Recover": {"next": ["End"]}, "End": {}}
    functions = {name: {"step1": "Observe local fixture state."} for name in ("Work", "Success", "Fallback", "Recover")}
    if preserve:
        graph = {"Seed": {"next": ["Work"]}, **graph}
        functions["Seed"] = {"step1": "Accept a local fixture value.", "output_mapping": "result"}
    if mapping:
        functions["Work"]["output_mapping"] = "result"
    if exact:
        functions["Work"]["on_error"] = {"output_mapping_error": "Recover"}
    if assertion:
        functions["Work"]["step1"] = "sys.assert('1 == 0')"
    if with_gate:
        functions["Work"]["step1"] = "sys.io.confirm('Wait for input?')"
    doc[1]["content"].update(instruction="RUN aisop.main", aisop={"main": graph}, functions=functions)
    author = folder / "main.aisop.json"
    write_json(author, doc)
    ctx = soulrun(user_message=QUESTION, aiap=folder, agent_dir=agent,
                  session_id="ordinary-map-absence", soulrun_cache_dir=tmp_path / "cache", channel="cli", **HOST)
    core = host.engine("lib.engine_core")
    store = core.RunStore(Path(ctx.cache_dir))
    route = core.serve(store.cache_dir)
    assert core.commit(store.cache_dir, "Router.match", json.dumps(route_payload(route, folder.name)))["status"] == "COMMITTED"
    setup = core.serve(store.cache_dir)["payload_skeleton"]
    path = ["Seed", "Work", "Success"] if preserve else ["Work", "Success"]
    setup.update(output=" > ".join(path), outer_nodes_in_path=path, user_summary="Plan the original local fixture.")
    assert core.commit(store.cache_dir, "Router.cache-setup", json.dumps(setup))["status"] == "COMMITTED"
    if preserve:
        seed = _proposal(core.serve(store.cache_dir))
        seed["output"] = {"old": True}
        assert core.commit(store.cache_dir, "Seed", json.dumps(seed))["status"] == "COMMITTED"
    frame = core.serve(store.cache_dir)
    assert frame["node"]["name"] == "Work"
    return core, store, frame


def _proposal(frame):
    payload = deepcopy(frame["payload_skeleton"])
    payload.update(user_summary="Record actual local inspection.",
                   user_message={"has": False, "items": [], "none_reason": "No user-facing action.", "not_applicable": []})
    return payload


def _work_cache(core, store):
    state = store.read_index()
    path = store.node_cache_path(state["program"]["name"], "Work", 1)
    raw = path.read_bytes()
    assert state["nodes"]["Work"]["cache_sha256"] == sha256(raw).hexdigest()
    return json.loads(raw)


@pytest.mark.parametrize(("preserve", "exact", "target"), [(False, True, "Recover"), (True, True, "Recover"), (True, False, "Fallback")])
def test_absence_routes_ordinary_native_failure(soulrun, agent, tmp_path, preserve, exact, target):
    core, store, frame = _setup(soulrun, agent, tmp_path, preserve=preserve, exact=exact)
    candidate = _proposal(frame)
    del candidate["output"]
    candidate["next_hint"] = "Success"
    committed = core.commit(store.cache_dir, "Work", json.dumps(candidate))
    assert committed["status"] == "COMMITTED", committed.get("errors")
    assert committed["next"]["node"] == target
    state = store.read_index()
    assert state["nodes"]["Work"]["status"] == "FAILED"
    assert state["context"] == ({"result": {"old": True}} if preserve else {})
    receipt = _work_cache(core, store)
    assert "output" not in receipt["payload"] and "next_hint" not in receipt["payload"]
    assert receipt["payload"]["error_type"] == "output_mapping_error"
    record = {"type": "output_mapping_error", "reason": "missing_output", "node": "Work", "visit": 1}
    assert receipt["machine"]["output_mapping_error"] == record
    observer = core.serve(store.cache_dir)
    source, = [row for row in observer["input_authority"]["input_refs"] if row["node"] == "Work"]
    ref = source["ref"]
    assert source["output_mapping_error_read"] == {"ref": ref, "field": "output_mapping_error"}
    assert not core.read_input(store.cache_dir, ref, field="output")["field_present"]
    assert core.read_input(store.cache_dir, ref, field="output_mapping_error")["value"] == record


@pytest.mark.parametrize("explicit", [{}, None, [], "explicit"])
def test_explicit_values_are_not_absence(soulrun, agent, tmp_path, explicit):
    core, store, frame = _setup(soulrun, agent, tmp_path)
    candidate = _proposal(frame)
    candidate["output"] = explicit
    assert core.commit(store.cache_dir, "Work", json.dumps(candidate))["next"]["node"] == "Success"
    assert store.read_index()["context"] == {"result": explicit}
    receipt = _work_cache(core, store)
    assert "output" in receipt["payload"] and "output_mapping_error" not in receipt["machine"]


@pytest.mark.parametrize("options", [{"protocol": "AIAP V1.0.0"}, {"mapping": False}, {"with_gate": True}, {}])
def test_absence_does_not_expand_legacy_or_invalid_commit(soulrun, agent, tmp_path, options):
    core, store, frame = _setup(soulrun, agent, tmp_path, **options)
    candidate = _proposal(frame)
    del candidate["output"]
    if not options:
        candidate.pop("user_summary")
    reply = core.commit(store.cache_dir, "Work", json.dumps(candidate))
    assert reply["status"] == "REJECTED" and reply["errors"][0]["code"] == "SCHEMA_INVALID"
    assert store.read_index()["current"]["name"] == "Work"


def test_assertion_failure_precedes_mapping_validation(soulrun, agent, tmp_path):
    core, store, frame = _setup(soulrun, agent, tmp_path, assertion=True, preserve=True)
    candidate = _proposal(frame)
    del candidate["output"]
    candidate["evidence"]["sys_assert_results"] = [{"step": "step1", "context_snapshot": {}, "result": False}]
    result = core.commit(store.cache_dir, "Work", json.dumps(candidate))
    assert result["status"] == "COMMITTED", result.get("errors")
    assert result["next"]["node"] == "Fallback"
    assert store.read_index()["context"] == {"result": {"old": True}}
    read = _work_cache(core, store)
    assert read["machine"]["assertion_failed"] and "output_mapping_error" not in read["machine"]
    assert "output" not in read["payload"]


@pytest.mark.parametrize("lose_marker", [False, True])
def test_recovery_requires_original_omission_and_machine_failure(
        soulrun, agent, tmp_path, monkeypatch, lose_marker):
    core, store, frame = _setup(soulrun, agent, tmp_path, preserve=True)
    candidate = _proposal(frame)
    del candidate["output"]
    raw = json.dumps(candidate)
    write_index = core._write_index
    observations = host.engine("lib.write_observation")
    partial = host.engine("lib.partial_commit")
    prepare = partial.prepare

    def interrupted(active, index):
        if index["nodes"].get("Work", {}).get("status") == "FAILED":
            raise OSError("Cut before the original mapped failure index.")
        return write_index(active, index)

    def without_marker(active, index, entry, visit, last, **options):
        if entry["name"] == "Work":
            last["machine"].pop("output_mapping_error")
        return prepare(active, index, entry, visit, last, **options)

    with monkeypatch.context() as patch:
        patch.setattr(core, "_write_index", interrupted)
        if lose_marker:
            patch.setattr(partial, "prepare", without_marker)
        with observations.suboperation("node_commit", store.cache_dir):
            observations.bind_request(node="Work", agent_ticket=None, interpretation=False, payload_text=raw)
            with pytest.raises(OSError, match="Cut before"):
                core.commit(store.cache_dir, "Work", raw)
    index = store.read_index()
    assert index["current"]["name"] == "Work" and index["context"] == {"result": {"old": True}}
    intent = partial.original_intent(store, index)
    assert intent
    cache = store.node_cache_path(index["program"]["name"], "Work", 1)
    cache_raw = cache.read_bytes()
    request = intent["write_observation"]["request"]
    path = store.cache_dir / request["payload_ref"]
    assert path.read_bytes() == raw.encode("utf-8")
    if lose_marker:
        assert not partial.proof(store.cache_dir, index, intent)
        assert store.read_index() == index and cache.read_bytes() == cache_raw
        return
    assert partial.proof(store.cache_dir, index, intent)
    altered = dict(candidate, output={})
    path.write_bytes(json.dumps(altered).encode("utf-8"))
    assert not partial.proof(store.cache_dir, index, intent)
    path.write_bytes(raw.encode("utf-8"))
    monkeypatch.setenv("SOULBOT_RESUME_INTERRUPTED_RUNS", "1")
    recovered = core.serve(store.cache_dir)
    assert recovered["node"]["name"] == "Recover"
    assert store.read_index()["context"] == {"result": {"old": True}}
    assert cache.read_bytes() == cache_raw
    ledger = core._read_ledger(store)
    assert sum(e["kind"] == "commit" and e["node"] == "Work" for e in ledger) == 1


def test_cli_handler_reads_engine_failure_and_original_output_stays_absent(
        soulrun, agent, tmp_path, subprocess_env):
    import subprocess
    import sys

    core, store, frame = _setup(soulrun, agent, tmp_path)
    candidate = _proposal(frame)
    del candidate["output"]
    engine = Path(soulrun.__file__).parent / "soulrun_aiap/python_tools"
    base = [sys.executable, "-B", "-X", "utf8"]
    commit = subprocess.run([*base, str(engine / "node_commit.py"), "--cache-dir",
                              str(store.cache_dir), "--node", "Work", "--payload-stdin"],
                             input=json.dumps(candidate).encode("utf-8"), capture_output=True,
                             env=subprocess_env, timeout=30)
    assert commit.returncode == 0, (commit.stdout, commit.stderr)
    assert json.loads(commit.stdout)["next"]["node"] == "Recover"
    handler = core.serve(store.cache_dir)
    ref, = [row["ref"] for row in handler["input_authority"]["input_refs"] if row["node"] == "Work"]
    read = subprocess.run([*base, str(engine / "next_node.py"), "--cache-dir", str(store.cache_dir),
                            "--read-input-ref", ref, "--input-field", "output_mapping_error"],
                          capture_output=True, env=subprocess_env, timeout=30)
    assert read.returncode == 0, (read.stdout, read.stderr)
    result = json.loads(read.stdout)
    assert result["field_present"] and result["value"]["reason"] == "missing_output"
    assert not core.read_input(store.cache_dir, ref, field="output")["field_present"]
    for name, completed in (("commit", commit), ("read", read)):
        (tmp_path / f"{name}.stdout").write_bytes(completed.stdout)
        (tmp_path / f"{name}.stderr").write_bytes(completed.stderr)
        (tmp_path / f"{name}.exit").write_text(str(completed.returncode), encoding="ascii")


def test_invalid_wire_and_explicit_failure_keep_original_admission(soulrun, agent, tmp_path):
    core, store, frame = _setup(soulrun, agent, tmp_path)
    candidate = _proposal(frame)
    del candidate["output"]
    raw = json.dumps(candidate)
    ambiguous = raw[:-1] + ', "output": null, "output": []}'
    result = core.commit(store.cache_dir, "Work", ambiguous)
    assert result["status"] == "REJECTED" and result["errors"][0]["code"] == "JSON_INVALID"
    failure = dict(candidate, status="FAIL", error_type="io_error")
    result = core.commit(store.cache_dir, "Work", json.dumps(failure))
    assert result["status"] == "REJECTED" and result["errors"][0]["field"] == "output"
    failure["output"] = {}
    assert core.commit(store.cache_dir, "Work", json.dumps(failure))["next"]["node"] == "Fallback"
    assert _work_cache(core, store)["payload"]["error_type"] == "io_error"
