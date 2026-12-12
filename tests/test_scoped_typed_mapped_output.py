"""Typed output is admitted only for one served, ordinary mapped AISOP occurrence."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path

import pytest

from conftest import AIAP_DOC, write_json
from helpers import HOST, QUESTION, route_payload
from soulrun import host


def _router(soulrun, tmp_path, agent, folder):
    ctx = soulrun(user_message=QUESTION, aiap=folder, session_id="explicit-output-826",
                  agent_dir=agent, soulrun_cache_dir=tmp_path / "cache", channel="cli", **HOST)
    core = host.engine("lib.engine_core")
    store = core.RunStore(Path(ctx.cache_dir))
    first = core.serve(store.cache_dir)
    result = core.commit(store.cache_dir, "Router.match", json.dumps(route_payload(first, folder.name)))
    assert result["status"] == "COMMITTED", result.get("errors")
    setup = core.serve(store.cache_dir)["payload_skeleton"]
    setup.update(output="Work", outer_nodes_in_path=["Work"], user_summary="Plan the original native fixture.")
    result = core.commit(store.cache_dir, "Router.cache-setup", json.dumps(setup))
    assert result["status"] == "COMMITTED", result.get("errors")
    return core, store


def _business(reply):
    payload = reply["payload_skeleton"]
    payload.update(user_summary="Record the native test occurrence.", user_messages=[],
                   user_message={"has":False,"items":[],"none_reason":"Internal fixture.","not_applicable":[]})
    return payload


def _mapped(soulrun, agent, tmp_path, *, protocol="AISOP V1.0.0", mapped=True, assert_step=None):
    folder = agent/"aiap/demo_aiap"
    document = deepcopy(AIAP_DOC)
    document[0]["content"].update(protocol=protocol, flow_format="jsonflow", loading_mode="normal")
    user = document[1]["content"]
    flow = {"Work":{"next":["Observe"],"error":"Observe"},"Observe":{"next":["End"]},"End":{}}
    functions = {"Work":{"step1":"Read local work."},"Observe":{"step1":"Read the originally accepted output."}}
    user.update(instruction="RUN aisop.main", aisop={"main":flow}, functions=functions)
    if mapped:
        user["functions"]["Work"]["output_mapping"]="result"
    if assert_step:
        user["functions"]["Work"]["step1"] = assert_step
    path = folder/"main.aisop.json"
    write_json(path,document)
    core, store = _router(soulrun,tmp_path,agent,folder)
    return core, store, path


def _original_source(tmp_path, payload):
    source = tmp_path/"mapping-source.txt"
    source.write_bytes(b"Accepted typed output source.\n")
    payload["evidence"]["sources"] = [{"path":source.as_posix()}]
    return source


@pytest.mark.parametrize("value", [None, [], [17,None,{"sequence":[1,2]}]])
def test_scoped_native_typed_output_is_mapped_and_read_back(soulrun, agent, tmp_path, value):
    core, store, author = _mapped(soulrun,agent,tmp_path)
    frame = core.serve(store.cache_dir)
    assert any("explicit null or JSON array" in rule for rule in frame["payload_rules"])
    payload = _business(frame)
    payload["output"] = value
    source = _original_source(tmp_path,payload)
    assert core.commit(store.cache_dir,"Work",json.dumps(payload))["status"] == "COMMITTED"
    state=store.read_index()
    raw=store.node_cache_path(state["program"]["name"],"Work",1).read_bytes()
    receipt=json.loads(raw)
    assert type(state["context"]["result"]) is type(value) and state["context"]["result"] == value
    assert receipt["payload"]["output"] == value
    assert receipt["machine"]["typed_mapped_output"] == {
        "mapping":"result", "source_sha256":sha256(author.read_bytes()).hexdigest(),
        "value_type":"null" if value is None else "array", "value_sha256":sha256(core.dumps(value).encode("utf-8")).hexdigest(),
    }
    assert state["nodes"]["Work"]["cache_sha256"] == sha256(raw).hexdigest()
    original_evidence = receipt["payload"]["evidence"]["sources"][0]
    assert original_evidence["sha256"] == sha256(source.read_bytes()).hexdigest() and original_evidence["bytes"] == source.stat().st_size
    observer = core.serve(store.cache_dir)
    assert observer["node"]["name"] == "Observe" and observer["input_authority"]["context"]["result"] == value
    ref, = [row["ref"] for row in observer["input_authority"]["input_refs"] if row["node"] == "Work"]
    read = core.read_input(store.cache_dir,ref,field="output")
    assert read["complete"] and read["field_present"] and read["encoding"] == "json"
    assert type(read["value"]) is type(value) and read["value"] == value and read["cache_sha256"] == sha256(raw).hexdigest()
    assert core.commit_schema()["properties"]["output"]["type"] == ["string","object"]
    (tmp_path/"native-readback.json").write_text(json.dumps(read,indent=2),encoding="utf-8")


@pytest.mark.parametrize("protocol,mapped,status,value", [
    ("AIAP V1.0.0",True,"PASS",None), ("AISOP V1.0.0",False,"PASS",[]),
    ("AISOP V1.0.0",True,"FAIL",None), ("AISOP V1.0.0",True,"PASS",[{"@ref":"input:Work"}]),
])
def test_typed_output_does_not_widen_other_native_routes(soulrun, agent, tmp_path, protocol,mapped,status,value):
    core,store,_=_mapped(soulrun,agent,tmp_path,protocol=protocol,mapped=mapped)
    payload=_business(core.serve(store.cache_dir))
    payload.update(status=status,output=value)
    if status == "FAIL":
        payload.update(error_type="io_error",explain="Synthetic failure.")
    rejected = core.commit(store.cache_dir,"Work",json.dumps(payload))
    assert rejected["status"] == "REJECTED" and rejected["errors"][0]["code"] == "SCHEMA_INVALID"
    state = store.read_index()
    assert state["current"]["name"] == "Work" and not state["context"] and not state["nodes"]["Work"]["cache_sha256"]


def test_native_assertion_failure_cannot_publish_typed_output(soulrun, agent, tmp_path):
    core,store,_=_mapped(soulrun,agent,tmp_path,assert_step="sys.assert('1 == 0')")
    payload=_business(core.serve(store.cache_dir))
    payload["output"]=[17,None]
    payload["evidence"]["sys_assert_results"]=[{"step":"step1","context_snapshot":{},"result":False}]
    assert core.commit(store.cache_dir,"Work",json.dumps(payload))["status"] == "COMMITTED"
    state = store.read_index()
    assert state["nodes"]["Work"]["status"] == "FAILED" and "result" not in state["context"]
    cache=store.read_json(store.node_cache_path(state["program"]["name"],"Work",1))
    assert cache["payload"]["output"] == [17,None] and cache["machine"]["assertion_failed"]
    assert "typed_mapped_output" not in cache["machine"]


@pytest.mark.parametrize("missing_marker", [False, True])
def test_exact_typed_output_and_original_local_source_gate_forward_recovery(soulrun, agent, tmp_path, monkeypatch, missing_marker):
    core,store,_ = _mapped(soulrun,agent,tmp_path)
    payload = _business(core.serve(store.cache_dir))
    payload["output"] = None
    source = _original_source(tmp_path,payload)
    original_source = source.read_bytes()
    expected_write = core._write_index
    raw = json.dumps(payload)
    observation = host.engine("lib.write_observation")
    expected_evidence = core._typed_mapped_output_evidence

    def omit_cache_marker(scope, proposed):
        if proposed is parsed_payload:
            return None
        return expected_evidence(scope, proposed)

    original_parse = core._parse_payload

    def remember_parsed(*args, **kwargs):
        nonlocal parsed_payload
        parsed_payload = original_parse(*args, **kwargs)
        return parsed_payload

    parsed_payload = None

    def stop(active, state):
        if state["nodes"].get("Work",{}).get("status") == "COMMITTED":
            raise OSError("Synthetic typed-output interruption after cache write.")
        return expected_write(active,state)

    with monkeypatch.context() as patch:
        patch.setattr(core,"_write_index",stop)
        if missing_marker:
            patch.setattr(core,"_parse_payload",remember_parsed)
            patch.setattr(core,"_typed_mapped_output_evidence",omit_cache_marker)
        with observation.suboperation("node_commit", store.cache_dir):
            observation.bind_request(node="Work", agent_ticket=None, interpretation=False, payload_text=raw)
            with pytest.raises(OSError, match="typed-output interruption"):
                core.commit(store.cache_dir,"Work",raw)
    before = store.read_index()
    assert before["current"]["name"] == "Work" and "result" not in before["context"]
    pending = host.engine("lib.partial_commit")
    intent = pending.original_intent(store,before)
    assert intent
    cache = store.node_cache_path(before["program"]["name"],"Work",1)
    original_cache = cache.read_bytes()
    if missing_marker:
        assert "typed_mapped_output" not in json.loads(original_cache)["machine"]
        assert pending.proof(store.cache_dir,before,intent) is None
        assert store.read_index() == before and cache.read_bytes() == original_cache
        return

    assert pending.proof(store.cache_dir,before,intent)
    request = intent["write_observation"]["request"]
    original_path = store.cache_dir / request["payload_ref"]
    assert original_path.read_bytes() == raw.encode("utf-8")
    assert request["payload_sha256"] == sha256(raw.encode("utf-8")).hexdigest()
    original_path.write_bytes(raw.encode("utf-8") + b" ")
    assert pending.proof(store.cache_dir,before,intent) is None
    original_path.write_bytes(raw.encode("utf-8"))
    source.write_bytes(original_source+b"changed\n")
    assert pending.proof(store.cache_dir,before,intent) is None
    source.write_bytes(original_source)
    monkeypatch.setenv("SOULBOT_RESUME_INTERRUPTED_RUNS","1")
    assert core.serve(store.cache_dir)["node"]["name"] == "Observe"
    assert core.serve(store.cache_dir)["node"]["name"] == "Observe"
    index=store.read_index()
    assert index["context"] == {"result":None}
    assert index["completed"].count({"name":"Work","visit":1}) == 1 and cache.read_bytes() == original_cache
