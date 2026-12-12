"""The SDK reads the role-bearing contract only at the current native occurrence."""
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path

import pytest

from conftest import AISP_DOC, write_json
from helpers import HOST, commit, route_payload
from soulrun import SoulRunError, host


@pytest.fixture
def open_skill(soulrun, agent):
    def start(label, *, native=True, length=2, child=False):
        skill = agent / "aisp" / "demo_aisp"
        doc = deepcopy(AISP_DOC)
        doc[0]["content"]["axiom_0"] = "Human_Sovereignty_and_Wellbeing"
        user = doc[1]["content"]
        if native:
            user["instruction"] = "STRICTLY OBEY aisp_contract; its non_negotiable rules are inviolable; then RUN aisop.main"
        user["aisp_contract"].update(non_negotiable=[{"rule": "研" * length, "enforced_by": "aisop.main"}],
                                     resources=[{"id": "fact", "kind": "text", "path": "fact.txt", "mode": "read_only"}])
        path = ["s"]
        if child:
            path.append("Caller")
            user["functions"]["s"]["output_mapping"] = "sample"
            user["aisop"] = {
                "main": "graph TD\n    s[Start] --> Caller[Call] --> e((End))",
                "example": "graph TD\n    work[Work] --> finish((End))",
            }
            user["functions"].update(
                Caller={"step1": "RUN aisop.example -> answer"},
                work={"step1": "Read the explicit input."},
                finish={"step1": "Complete the isolated fixture."},
            )
        write_json(skill / "aisp.aisop.json", doc)
        resource = skill / "fact.txt"
        resource.write_bytes(b"checked resource")
        ctx = soulrun(user_message="Check the isolated program.", session_id=label, aisp=skill,
                      agent_dir=agent, soulrun_cache_dir=agent.parent / label, **HOST)
        core = host.engine("lib.engine_core")
        first = core.serve(ctx.cache_dir)
        assert host.aisp_user_message(ctx, first) is None
        assert commit(soulrun, ctx, route_payload(first, "demo_aisp"))["status"] == "COMMITTED"
        setup = core.serve(ctx.cache_dir)
        assert setup["node"]["name"] == "Router.cache-setup", setup
        payload = setup["payload_skeleton"]
        payload.update(output=" > ".join(path), outer_nodes_in_path=path, user_summary="Planned the business steps.")
        assert commit(soulrun, ctx, payload, "Router.cache-setup")["status"] == "COMMITTED"
        return ctx, core.serve(ctx.cache_dir), user, resource
    return start


def contract_row(frame):
    return next(row for row in frame["input_authority"]["program_contracts"]["items"]
                if row["field"] == "user.aisp_contract")


def snapshot(folder):
    return {p.relative_to(folder): sha256(p.read_bytes()).hexdigest()
            for p in folder.rglob("*") if p.is_file()}


@pytest.mark.parametrize("length", [2, 3000])
def test_actual_native_read_preserves_exact_message_without_writing(open_skill, length):
    ctx, frame, user, _ = open_skill(f"current-{length}", length=length)
    cache = Path(ctx.cache_dir)
    before = snapshot(cache)
    value = host.aisp_user_message(ctx, frame)
    assert isinstance(value, host.AispUserMessage)
    assert (value.session_id, value.node, value.visit) == (ctx.session_id, "s", 1)
    assert json.loads(value.text) == {"role": "user", "content": {
        "instruction": user["instruction"], "aisp_contract": user["aisp_contract"],
    }}
    row = contract_row(frame)
    assert value.value_sha256 == row["value_sha256"]
    assert value.source_sha256 == row["source_sha256"]
    assert row["complete"] is (length == 2)
    assert row["ref"] not in value.text
    assert snapshot(cache) == before


def test_legacy_node_without_native_message_has_no_attachment(open_skill):
    ctx, frame, _, _ = open_skill("legacy", native=False)
    assert host.aisp_user_message(ctx, frame) is None


@pytest.mark.parametrize("mutation", ["content", "omit", "repeat"])
def test_current_frame_cannot_replace_or_suppress_native_contract(open_skill, mutation):
    ctx, frame, _, _ = open_skill(f"shape-{mutation}")
    row = contract_row(frame)
    if mutation == "content":
        row["model_user_message"]["content"]["instruction"] = "altered"
    elif mutation == "omit":
        frame["input_authority"]["program_contracts"]["items"].remove(row)
    else:
        frame["input_authority"]["program_contracts"]["items"].append(row)
    with pytest.raises(SoulRunError, match="AISP_HOST_CONTEXT_INVALID"):
        host.aisp_user_message(ctx, frame)


def test_wrong_session_foreign_run_and_stale_occurrence_are_refused(open_skill, soulrun):
    one, first, _, _ = open_skill("first")
    other, _, _, _ = open_skill("other")
    with pytest.raises(SoulRunError, match="AISP_HOST_CONTEXT_INVALID"):
        host.aisp_user_message(replace(one, session_id="other"), first)
    with pytest.raises(SoulRunError, match="AISP_HOST_CONTEXT_INVALID"):
        host.aisp_user_message(other, first)
    payload = first["payload_skeleton"]
    payload.update(output="Existing request", user_summary="Completed the isolated business step.",
                   user_message={"has": False, "items": [], "not_applicable": [],
                                 "none_reason": "Carry the returned value to the report."})
    assert commit(soulrun, one, payload, "s")["status"] == "COMMITTED"
    with pytest.raises(SoulRunError, match="AISP_HOST_CONTEXT_INVALID"):
        host.aisp_user_message(one, first)


def test_resource_drift_refuses_before_returning_message(open_skill):
    ctx, frame, _, resource = open_skill("resource")
    resource.write_bytes(b"changed")
    with pytest.raises(SoulRunError, match="PROGRAM_DRIFT_DETECTED"):
        host.aisp_user_message(ctx, frame)


def test_contract_attachment_byte_limit(open_skill):
    ctx, frame, _, _ = open_skill("bounded", length=90_000)
    with pytest.raises(SoulRunError, match="AISP_HOST_MESSAGE_TOO_LARGE"):
        host.aisp_user_message(ctx, frame)


def test_wrong_dispatch_ticket_cannot_read_inline_occurrence(open_skill):
    ctx, frame, _, _ = open_skill("ticket")
    with pytest.raises(SoulRunError):
        host.aisp_user_message(ctx, frame, agent_ticket="unrelated-ticket")


def test_same_number_of_a_different_engine_build_is_refused(open_skill):
    ctx, frame, _, _ = open_skill("engine-build")
    directory = Path(ctx.places["soulrun_cache_dir"])
    record = directory / ".soulrun" / "runs" / f"{ctx.turn_id}.json"
    data = json.loads(record.read_bytes())
    data["engine_digest"] = "0" * 64
    write_json(record, data)
    with pytest.raises(SoulRunError, match="ENGINE_BUILD_MISMATCH"):
        host.aisp_user_message(ctx, frame)


def replace_sdk_turn(soulrun, ctx):
    cache = Path(ctx.cache_dir)
    core = host.engine("lib.engine_core")
    occurrence = core.RunStore(cache).read_index()["current"]
    host.mark_interrupted(cache, reason="Local trusted host turn replacement.")
    current = soulrun(
        user_message="继续", session_id=ctx.session_id, host_turn_id="replacement",
        agent_dir=ctx.places["agent_dir"], soulrun_cache_dir=ctx.places["soulrun_cache_dir"], **HOST,
    )
    assert current.kind == "program" and current.data["trace_id"] == ctx.data["trace_id"]
    assert current.cache_dir == ctx.cache_dir and core.RunStore(cache).read_index()["current"] == occurrence
    return current


def test_older_sdk_turn_cannot_project_the_same_native_occurrence(open_skill, soulrun):
    ctx, frame, _, _ = open_skill("current-turn-authority")
    old_value = host.aisp_user_message(ctx, frame)
    current = replace_sdk_turn(soulrun, ctx)
    cache = Path(ctx.cache_dir)
    before = snapshot(cache)
    with pytest.raises(SoulRunError, match="AISP_HOST_CONTEXT_INVALID"):
        host.aisp_user_message(ctx, frame)
    assert snapshot(cache) == before
    assert host.aisp_user_message(current, frame) == old_value
    assert host.aisp_user_message(current, frame) == old_value
    assert snapshot(cache) == before


@pytest.mark.parametrize("case", ["explicit-input", "wrong-child-visit", "old-sdk-turn"])
def test_module_inputs_are_bound_to_one_current_child_serve(open_skill, soulrun, case):
    ctx, start, _, resource = open_skill("prepared-input", child=True)
    core = host.engine("lib.engine_core")
    cache = Path(ctx.cache_dir)
    producer = {"sample": [0, None, False]}
    payload = start["payload_skeleton"]
    payload.update(output=producer, user_summary="Prepared the local sample.",
                   user_message={"has": False, "items": [], "not_applicable": [],
                                 "none_reason": "The child consumes local input."})
    assert commit(soulrun, ctx, payload, "s")["status"] == "COMMITTED"
    index = core.RunStore(cache).read_index()
    entry = resource.with_name("aisp.aisop.json")
    source_digest = sha256(entry.read_bytes()).hexdigest()
    manifest = json.loads(Path(soulrun.__file__).with_name("engine_manifest.json").read_bytes())
    files = manifest["files"]
    carriers = [files[f"python_tools/lib/{name}.py"] for name in ("module_input_context", "module_inputs")]
    carrier_digest = sha256(json.dumps(carriers, separators=(",", ":")).encode()).hexdigest()
    policy = {
        "run": {"cache_dir": str(cache), "trace_id": index["trace_id"], "started_at": index["started_at"]},
        "engine": {"version": soulrun.ENGINE_VERSION, "sha256": files["python_tools/lib/engine_core.py"],
                   "transport_sha256": carrier_digest},
        "entry": {"path": str(entry), "sha256": source_digest},
        "call": {"parent": "Caller", "parent_visit": 1, "doc": "aisp.aisop.json", "task": "example",
                 "ns": "example", "step": "step1", "callee": "Caller/example.work",
                 "callee_visit": 2 if case == "wrong-child-visit" else 1, "receiver": "answer", "source_sha256": source_digest},
        "views": {"sample": {"node": "s", "visit": 1, "sha256": index["nodes"]["s"]["cache_sha256"],
                             "type": "object"}},
        "caller_filter": {"include": ["sample"]},
        "callee_filter": {"exclude": []},
    }
    if case == "old-sdk-turn":
        current = replace_sdk_turn(soulrun, ctx)
        before = snapshot(cache)
        with pytest.raises(SoulRunError, match="AISP_HOST_CONTEXT_INVALID"):
            host.serve_with_module_inputs(ctx, policy=policy)
        assert snapshot(cache) == before
        ctx = current
    if case == "wrong-child-visit":
        before = snapshot(cache)
        with pytest.raises(SoulRunError, match="HOST_MODULE_INPUTS_SCOPE"):
            host.serve_with_module_inputs(ctx, policy=policy)
        assert snapshot(cache) == before
    else:
        reply = host.serve_with_module_inputs(ctx, policy=policy)
        assert reply["node"]["name"] == "Caller/example.work"
        authority = reply["input_authority"]
        assert authority["module_inputs"] == {"sample": producer}
        assert authority["context"] == {} and authority["user_message"] is None

    ordinary = core.serve(cache)
    assert ordinary["node"]["name"] == "Caller/example.work"
    assert "module_inputs" not in ordinary["input_authority"]
