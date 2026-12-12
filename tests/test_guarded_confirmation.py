"""Native opt-in confirmation cannot borrow a model proposal as host proof."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path

import pytest

from conftest import AIAP_DOC, write_json
from helpers import HOST, QUESTION, route_payload
from soulrun import SoulRunError, host


@pytest.fixture
def guarded(soulrun, agent):
    folder = agent / "aiap/demo_aiap"
    program = folder / "main.aisop.json"
    doc = deepcopy(AIAP_DOC)
    doc[0]["content"]["protocol"] = "AISOP V1.0.0"
    user = doc[1]["content"]
    user.update(instruction="RUN aisop.main", aisop={"main": "graph TD\n Confirm[Confirm] --> End((End))"},
                functions={"Confirm": {"step1": "sys.io.confirm('Accept the prepared record?')"}})
    write_json(program, doc)
    (folder / "AIAP.md").write_text(
        "---\nprotocol: 'AIAP V1.0.0'\nname: demo\nruntime:\n"
        "  host_guarded_confirmation: {file: main.aisop.json, task: main, node: Confirm, step: step1}\n---\n",
        encoding="utf-8",
    )
    return host.engine("lib.engine_core"), soulrun(user_message=QUESTION, aiap=folder, **HOST), program


def state(ctx):
    return json.loads((Path(ctx.cache_dir) / "_index.json").read_bytes())


def reject(result, code="CONFIRM_HOST_PROOF_REQUIRED"):
    assert result["status"] == "REJECTED", result
    assert result["errors"][0]["code"] == code, result


def test_guarded_program_requires_host_before_routing(guarded):
    native, ctx, _ = guarded
    route = route_payload(native.serve(ctx.cache_dir), "demo_aiap")
    reject(native.commit(ctx.cache_dir, "Router.match", json.dumps(route)))
    assert state(ctx)["current"] == {"name": "Router.match", "visit": 1}
    assert state(ctx)["gate"]["history"] == []


@pytest.mark.parametrize("case", [
    "approved", "expired", "expire-in-pause", "changed-qid", "integrity-recheck", "integrity-cancel",
])
def test_guarded_gate_checks_exact_host_menu_and_original_wait(guarded, monkeypatch, case):
    native, ctx, program = guarded
    clock = [10]
    session = host.bind_guarded_confirmation(ctx, entry_path=program, clock_ns=lambda: clock[0])
    route = route_payload(session.serve(), "demo_aiap")
    assert session.commit("Router.match", route)["status"] == "COMMITTED"
    plan = session.serve()["payload_skeleton"]
    plan.update(output="Confirm", outer_nodes_in_path=["Confirm"], user_summary="Plan one confirmation.")
    assert session.commit("Router.cache-setup", plan)["status"] == "COMMITTED"
    frame = session.serve()
    menu = {"question": "Accept the prepared record?", "options": [
        {"intent": "accept", "kind": "execute", "label": "Accept this record"},
        {"intent": "cancel", "kind": "cancel", "label": "Cancel"},
    ], "closing": "Choose by number.", "recommendation": "accept",
        "advice": "The prepared record is fixed.", "explanation": "The native menu covers the prepared record."}
    payload = frame["payload_skeleton"]
    payload.update(gate=menu, output="Prepared record.", user_summary="Confirm the prepared record.",
                   steps={"done": [], "not_applicable": [], "remaining": ["step1"]})
    reject(session.commit("Confirm", {**payload, "gate": {**menu, "question": "@host"}}))
    reject(session.commit("Confirm", payload))
    assert state(ctx)["gate"]["history"] == []
    assert not (Path(ctx.cache_dir) / "_gate_delivery.json").exists()
    session.authorize_current(node="Confirm", visit=1, input_sha256=sha256(QUESTION.encode()).hexdigest(),
                              plan_sha256=sha256(b"prepared fixture record").hexdigest(), menu=menu, valid_for_ns=5)
    reject(session.commit("Confirm", {**payload, "gate": {**menu, "explanation": "Altered record."}}))
    if case == "expire-in-pause":
        write_index = native._write_index

        def write_then_expire(store, index):
            result = write_index(store, index)
            if index["run_state"] == "WAITING_USER":
                clock[0] = 15
            return result

        monkeypatch.setattr(native, "_write_index", write_then_expire)
        reject(session.commit("Confirm", payload))
        assert state(ctx)["run_state"] == "WAITING_USER"
        assert not list((Path(ctx.cache_dir) / "_public").glob("menu.*.txt"))
        with pytest.raises(SoulRunError, match="CONFIRM_HOST_PROOF_REQUIRED"):
            session.serve()
        return
    waiting = session.commit("Confirm", payload)
    assert waiting["status"] == "WAITING_USER", waiting
    question_id = waiting["gate"]["question_id"]
    if case == "changed-qid":
        forged = "q001-deadbeef" if question_id != "q001-deadbeef" else "q001-cafefeed"
        cache = Path(ctx.cache_dir)
        gate = json.loads((cache / f"_gate.{question_id}.json").read_bytes())
        gate["question_id"] = gate["guarded_confirmation"]["question_id"] = forged
        write_json(cache / f"_gate.{forged}.json", gate)
        changed = json.loads(json.dumps(state(ctx)).replace(question_id, forged))
        write_json(cache / "_index.json", changed)
        with pytest.raises(SoulRunError, match="original process-owned native question"):
            session.serve()
        with pytest.raises(SoulRunError, match="original process-owned native question"):
            session.mark_delivered(forged)
        reject(session.answer_gate(forged, "1"))
        assert state(ctx)["gate"]["answered_at"] is None
        return
    if case.startswith("integrity-"):
        original = program.read_bytes()
        program.write_bytes(original + b"\n")
        stop = session.serve()
        stop_id = stop["gate"]["question_id"]
        assert stop["program_binding"]["status"] == "DRIFT" and stop_id != question_id
        assert session.mark_delivered(stop_id)["status"] == "DELIVERED"
        if case == "integrity-cancel":
            assert session.answer_gate(stop_id, "cancel")["run_state"] == "ABANDONED"
        else:
            program.write_bytes(original)
            assert session.answer_gate(stop_id, "1")["chosen"]["intent"] == "recheck_program"
            assert state(ctx)["gate"]["question_id"] == question_id
            assert state(ctx)["gate"]["answered_at"] is None
        return
    with pytest.raises(SoulRunError, match="GATE_MISMATCH"):
        session.answer_gate("q001-deadbeef" if question_id != "q001-deadbeef" else "q001-cafefeed", "1")
    reject(native.answer_gate(ctx.cache_dir, question_id, "1"))
    assert session.mark_delivered(question_id)["status"] == "DELIVERED"
    if case == "approved":
        approved = session.answer_gate(question_id, "1")
        assert approved["status"] == "ANSWERED" and approved["chosen"]["intent"] == "accept"
        return
    clock[0] = 15
    reject(session.answer_gate(question_id, "1"))
    assert state(ctx)["run_state"] == "WAITING_USER"
    assert state(ctx)["gate"]["answered_at"] is None
    assert session.close()["run_state"] == "FAILED"
