"""Exercise explicit §6.3 interactions through a real native run, without effects."""
from copy import deepcopy
from pathlib import Path

import pytest

from conftest import AIAP_DOC, write_json
from helpers import QUESTION, route_payload
from soulrun import SoulRunError, host


PROMPT = "Record the local input?"
KEEP = {"intent": "keep", "kind": "execute", "label": "Keep"}
CHANGE = {"intent": "change", "kind": "execute", "label": "Change"}
REFUSE = {"intent": "cancel", "kind": "cancel", "label": "Reject"}


@pytest.fixture
def open_input(soulrun, agent, tmp_path):
    owner = None

    def open_case(*, kind="select", labels=("Keep",), rows=(KEEP, REFUSE), enabled=True,
                  protocol="AISOP V1.0.0", route="exact", prompt=PROMPT):
        nonlocal owner
        package = agent / "aiap" / "demo_aiap"
        doc = deepcopy(AIAP_DOC)
        doc[0]["content"].update(protocol=protocol, flow_format="jsonflow")
        args = repr(PROMPT) if kind == "input" else f"{PROMPT!r}, options={list(labels)!r}"
        spec = {"step1": f"sys.io.{kind}({args}) -> value"}
        graph = {"Read": {"next": ["Protected"]}, "Protected": {"next": ["End"]}, "End": {}}
        functions = {"Read": spec, "Protected": {"step1": "Synthetic local observation."}}
        if route != "none":
            graph["Unavailable"] = {"next": ["End"]}
            functions["Unavailable"] = {"step1": "Synthetic local failure observation."}
            if route == "graph":
                graph["Read"]["error"] = "Unavailable"
            else:
                spec["on_error"] = {"default" if route == "default" else "input_unavailable": "Unavailable"}
        doc[1]["content"].update(instruction="RUN aisop.main", aisop={"main": graph}, functions=functions)
        write_json(package / "main.aisop.json", doc)
        ctx = soulrun.run(user_message=QUESTION, aiap=package, agent_dir=agent, aisp_dir=agent/"aisp",
                          session_id="input-fixture", channel="cli", model="fixture",
                          soulrun_cache_dir=tmp_path/"cache", host_tools={"agent": False})
        owner = host.bind_timed_confirmation(ctx, native_input=enabled)
        core = host.engine("lib.engine_core")
        store = core.RunStore(Path(ctx.cache_dir))
        assert owner.commit("Router.match", route_payload(owner.serve(), "demo_aiap"))["status"] == "COMMITTED"
        plan = owner.serve()["payload_skeleton"]
        plan.update(output="Read > Protected", outer_nodes_in_path=["Read", "Protected"], user_summary="Plan local input.")
        assert owner.commit("Router.cache-setup", plan)["status"] == "COMMITTED"
        pause = owner.serve()["payload_skeleton"]
        pause.update(status="PARTIAL", output="Wait for local input.", user_summary="Local fixture.",
                     steps={"done": [], "not_applicable": [], "remaining": ["step1"]},
                     gate={"question": prompt, "options": deepcopy(rows), "closing": "Submit local input.",
                           "recommendation": rows[0]["intent"], "advice": "Review the fixture.",
                           "explanation": "The synthetic fixture has no external operation."})
        return owner, core, store, owner.commit("Read", pause)

    yield open_case
    if owner is not None:
        owner.close()


def read_gate(store, qid):
    return store.read_json(store.gate_path(qid))


def failure_events(core, store, qid):
    ledger = core._read_ledger(store)
    assert not core.ledger_errors(ledger)
    return [item for item in ledger if item.get("question_id") == qid and item["kind"] == "native_input_failure"]


def test_plain_input_accepts_an_exact_empty_node_local_binding(open_input):
    owner, core, store, result = open_input(kind="input", rows=(REFUSE,))
    assert result["status"] == "WAITING_USER", result
    qid = result["gate"]["question_id"]
    assert read_gate(store, qid)["native_input"]["labels"] == []
    assert "native_input_ready_at" not in read_gate(store, qid)
    owner.mark_delivered(qid)
    with pytest.raises(SoulRunError, match="INPUT_NOT_READY"):
        owner.submit_input(qid, "")
    assert owner.answer_gate(qid, "")["errors"][0]["code"] == "INPUT_EXPLICIT_SUBMISSION_REQUIRED"
    prior = store.gate_path(qid).read_bytes()
    assert owner.answer_gate(qid, "local draft")["status"] == "REJECTED"
    assert store.gate_path(qid).read_bytes() == prior
    ready = owner.mark_input_ready(qid)
    assert owner.mark_input_ready(qid) == ready
    assert owner.submit_input(qid, "")["status"] == "ANSWERED"
    frame = owner.serve()
    assert frame["input_authority"]["node_local_bindings"]["value"] == ""
    assert frame["input_authority"]["gate_answer"]["answer_text_original"] == ""
    assert not any(row["kind"] == "gate_answer" and row.get("chosen_intent") for row in core._read_ledger(store))
    with pytest.raises(SoulRunError, match="INPUT_OCCURRENCE_MISMATCH"):
        owner.submit_input(qid, "second input")
    payload = frame["payload_skeleton"]
    payload.update(status="PASS", output={"value": ""}, user_summary="Record the local result.",
                   steps={"done": ["step1"], "not_applicable": [], "remaining": []},
                   user_message={"has": False, "items": [], "none_reason": "Local fixture.", "not_applicable": []})
    committed = owner.commit("Read", payload)
    assert committed["status"] == "COMMITTED", committed
    assert read_gate(store, qid)["consumed_by_commit"]
    assert not store.read_index()["nodes"]["Protected"]["serves"]


@pytest.mark.parametrize("value", ["  local Ω  ", "cancel"])
def test_literal_input_preserves_controls_as_data(open_input, value):
    owner, _, store, result = open_input(kind="input", rows=(REFUSE,))
    qid = result["gate"]["question_id"]
    owner.mark_input_ready(qid)
    assert owner.submit_input(qid, value)["status"] == "ANSWERED"
    assert owner.serve()["input_authority"]["node_local_bindings"]["value"] == value
    assert read_gate(store, qid)["chosen_intent"] is None


@pytest.mark.parametrize("labels,rows,value,route", [
    ((), (REFUSE,), "1", "exact"),
    ((), (REFUSE,), "", "default"),
    (("Keep",), (KEEP, REFUSE), "Change", "graph"),
    (("Keep",), (KEEP, REFUSE), "2", "none"),
])
def test_invalid_final_selection_settles_one_original_failure(open_input, labels, rows, value, route):
    owner, core, store, result = open_input(labels=labels, rows=rows, route=route)
    assert result["status"] == "WAITING_USER", result
    qid = result["gate"]["question_id"]
    gate = read_gate(store, qid)
    assert [row["label"] for row in gate["options"] if row["kind"] == "execute"] == list(labels)
    owner.mark_input_ready(qid)
    outcome = owner.submit_input(qid, value)
    assert outcome["status"] == "INPUT_UNAVAILABLE" and outcome["reason"] == "invalid_choice"
    assert outcome["error_type"] == "input_unavailable"
    assert read_gate(store, qid)["answered_at"] is None
    assert len(failure_events(core, store, qid)) == 1
    before = store.gate_path(qid).read_bytes()
    with pytest.raises(SoulRunError, match="INPUT_OCCURRENCE_MISMATCH"):
        owner.submit_input(qid, value)
    assert store.gate_path(qid).read_bytes() == before
    if route == "none":
        assert store.read_index()["run_state"] == "FAILED"
    else:
        assert outcome["next"]["node"] == owner.serve()["node"]["name"] == "Unavailable"
    assert not store.read_index()["context"]


@pytest.mark.parametrize("value", ["Change", "2"])
def test_final_selection_binds_one_author_value_without_approval(open_input, value):
    owner, _, store, result = open_input(labels=("Keep", "Change"), rows=(KEEP, CHANGE, REFUSE))
    qid = result["gate"]["question_id"]
    owner.mark_input_ready(qid)
    assert owner.submit_input(qid, value)["status"] == "ANSWERED"
    assert owner.serve()["input_authority"]["node_local_bindings"]["value"] == "Change"
    assert read_gate(store, qid)["chosen_intent"] is None


@pytest.mark.parametrize("reason", ["cancelled", "no_interface", "host_ended"])
def test_explicit_ending_reaches_the_original_error_path(open_input, reason):
    owner, core, store, result = open_input()
    qid = result["gate"]["question_id"]
    if reason == "cancelled":
        owner.mark_input_ready(qid)
    outcome = owner.end_input(qid, reason=reason)
    assert outcome["next"]["node"] == "Unavailable" and outcome["reason"] == reason
    assert failure_events(core, store, qid)[0]["submission_sha256"] is None
    assert not read_gate(store, qid).get("native_input_result")


@pytest.mark.parametrize("rows,prompt", [
    ((CHANGE, REFUSE), PROMPT),
    ((REFUSE, KEEP), PROMPT),
    ((KEEP, REFUSE), "Do another thing?"),
])
def test_authored_display_mismatch_creates_no_gate(open_input, rows, prompt):
    _, _, store, result = open_input(rows=rows, prompt=prompt)
    assert result["status"] == "REJECTED" and result["errors"][0]["code"] == "INPUT_ARGUMENT_ERROR"
    assert not store.read_index()["tickets"]


@pytest.mark.parametrize("protocol,enabled", [("AISOP V1.0.0", False), ("AIAP V1.0.0", True)])
def test_legacy_answer_behavior_is_unchanged(open_input, protocol, enabled):
    owner, _, store, result = open_input(protocol=protocol, enabled=enabled)
    assert result["status"] == "WAITING_USER", result
    qid = result["gate"]["question_id"]
    assert "native_input" not in read_gate(store, qid)
    assert owner.answer_gate(qid, "outside")["reason"] == "INVALID_ANSWER"


@pytest.mark.parametrize("answer,outcome,event_kind", [
    ("Keep", "ANSWERED", "gate_answer"),
    ("Outside", "INPUT_UNAVAILABLE", "native_input_failure"),
])
def test_original_submission_recovers_after_index_write_failure(open_input, monkeypatch, answer, outcome, event_kind):
    owner, core, store, result = open_input()
    qid = result["gate"]["question_id"]
    owner.mark_input_ready(qid)

    def interrupted(*_):
        raise OSError("simulated final index write interruption")

    with monkeypatch.context() as patch:
        patch.setattr(core, "_write_index", interrupted)
        with pytest.raises(OSError, match="simulated"):
            owner.submit_input(qid, answer)
    assert store.read_index()["run_state"] == "WAITING_USER"
    with pytest.raises(SoulRunError, match="INPUT_ALREADY_SETTLED"):
        owner.submit_input(qid, "A distinct second response")
    recovered = owner.submit_input(qid, answer)
    assert recovered["status"] == outcome
    rows = core._read_ledger(store)
    assert not core.ledger_errors(rows)
    assert len([row for row in rows if row["kind"] == event_kind and row.get("question_id") == qid]) == 1


def test_another_local_adapter_cannot_settle_the_original_wait(open_input):
    owner, core, store, result = open_input()
    qid = result["gate"]["question_id"]
    owner.mark_input_ready(qid)
    native = host.engine("lib.native_input")
    raw = store.gate_path(qid).read_bytes()
    with core.confirmation_adapter(store.cache_dir) as later:
        later.native_input = True
        with pytest.raises(core.EngineError, match="INPUT_HOST_REQUIRED"):
            native.submit(store.cache_dir, qid, "Keep")
    assert store.gate_path(qid).read_bytes() == raw
    assert owner.submit_input(qid, "Keep")["status"] == "ANSWERED"


def test_whole_stop_takes_precedence_over_native_input(open_input):
    owner, core, store, result = open_input()
    qid = result["gate"]["question_id"]
    owner.mark_input_ready(qid)
    write_json(store.cache_dir/"_host_lifecycle.json", {"stop": {"stop_id": "s-1", "state": "OPEN"}})
    before = store.gate_path(qid).read_bytes()
    with pytest.raises(SoulRunError, match="INPUT_WAIT_STOPPED"):
        owner.submit_input(qid, "Keep")
    with pytest.raises(SoulRunError, match="INPUT_WAIT_STOPPED"):
        owner.end_input(qid, reason="host_ended")
    assert store.gate_path(qid).read_bytes() == before
    assert not failure_events(core, store, qid)


def test_authored_pause_receipt_prevents_generic_answer_after_gate_marker_removed(open_input):
    owner, _, store, result = open_input()
    qid = result["gate"]["question_id"]
    owner.mark_input_ready(qid)
    record = read_gate(store, qid)
    del record["native_input"]
    write_json(store.gate_path(qid), record)
    before = store.gate_path(qid).read_bytes()
    assert owner.answer_gate(qid, "Keep")["errors"][0]["code"] == "INPUT_EXPLICIT_SUBMISSION_REQUIRED"
    assert store.gate_path(qid).read_bytes() == before


def test_rewritten_result_cannot_supply_a_different_local_binding(open_input):
    owner, _, store, result = open_input(kind="input", rows=(REFUSE,))
    qid = result["gate"]["question_id"]
    owner.mark_input_ready(qid)
    owner.submit_input(qid, "Original")
    record = read_gate(store, qid)
    record["answer_text_original"] = "Changed"
    record["native_input_result"]["value"] = "Changed"
    write_json(store.gate_path(qid), record)
    with pytest.raises(SoulRunError, match="INPUT_EVIDENCE_CHANGED"):
        owner.serve()
