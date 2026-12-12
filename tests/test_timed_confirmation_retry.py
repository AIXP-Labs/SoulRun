"""Exercise native timed wait retirement before the next node or wait can start."""

from copy import deepcopy
import json
from pathlib import Path

import pytest

from conftest import AIAP_DOC, write_json
from helpers import HOST, QUESTION, index, route_payload
from soulrun import SoulRunError, host


PROMPT = "Accept the prepared record?"
MENU = {
    "question": PROMPT,
    "options": [
        {"intent": "accept", "kind": "execute", "label": "Accept this record"},
        {"intent": "cancel", "kind": "cancel", "label": "Cancel"},
    ],
    "closing": "Choose by number.",
    "recommendation": "accept",
    "advice": "The prepared record is fixed.",
    "explanation": "The native menu covers the prepared record.",
}


class Timer:
    def __init__(self, callback):
        self.callback = callback
        self.alive = False

    def start(self):
        self.alive = True

    def cancel(self):
        self.alive = False

    def join(self, timeout):
        assert not self.alive

    def is_alive(self):
        return self.alive

    def expire(self):
        assert self.alive
        self.alive = False
        self.callback()


@pytest.fixture
def timed_run(soulrun, agent):
    session = None

    def setup(on_error=None, *, edge=False, attempts=None, extra_steps=False, handlers=None,
              protected_step="Report the observed outcome.", flow_format="mermaid", ordered_ingress=False, native_options="['Accept this record']", portable=False):
        nonlocal session
        folder = agent / "aiap/demo_aiap"
        doc = deepcopy(AIAP_DOC)
        graph = [
            "graph TD",
            "Confirm[Confirm] --> Protected[Protected]",
            "Protected --> End((End))",
            "Exact[Exact] --> End",
            "Default[Default] --> End",
        ]
        if edge:
            graph.extend(["Confirm -.-> Fallback[Fallback]", "Fallback --> End"])
        confirmation = {
            "step1": f"sys.io.confirm('{PROMPT}', options={native_options}, timeout=0.125) -> selection",
            "Error": "e",
        }
        if extra_steps:
            confirmation["step2"] = "Report the decision."
        if on_error:
            confirmation["on_error"] = on_error
        if attempts is not None:
            confirmation["retry_policy"] = attempts if isinstance(attempts, dict) else {"max_attempts": attempts}
        functions = {
            name: {"step1": "Report the observed outcome.", "Error": "e"}
            for name in ("Exact", "Default", "Protected", "Fallback")
        }
        functions["Protected"]["step1"] = protected_step
        functions.update(handlers or {})
        functions["Confirm"] = confirmation
        if flow_format == "jsonflow":
            graph = {"Confirm": {"next": ["Protected"]}, "Protected": {"next": ["End"]},
                     "Exact": {"next": ["End"], "wait_for": ["Protected"]},
                     "Default": {"next": ["End"]}, "End": {}}
        else:
            graph = "\n".join(graph)
        doc[0]["content"]["flow_format"] = flow_format
        if portable:
            doc[0]["content"]["protocol"] = "AISOP V1.0.0"
            doc[1]["content"]["instruction"] = "RUN aisop.main"
        doc[1]["content"].update(aisop={"main": graph}, functions=functions)
        write_json(folder / "main.aisop.json", doc)

        context = soulrun(user_message=QUESTION, aiap=folder, **HOST)
        clock = [1_000_000_000]
        timers = []

        def make_timer(delay, callback):
            assert delay > 0
            timer = Timer(callback)
            timers.append(timer)
            return timer

        session = host.bind_timed_confirmation(context, clock_ns=lambda: clock[0], timer_factory=make_timer,
                                               ordered_ingress=ordered_ingress)
        assert session.commit("Router.match", route_payload(session.serve(), "demo_aiap"))["status"] == "COMMITTED"
        plan = session.serve()["payload_skeleton"]
        plan.update(output="Confirm > Protected", outer_nodes_in_path=["Confirm", "Protected"],
                    user_summary="Plan a confirmation before the protected node.")
        assert session.commit("Router.cache-setup", plan)["status"] == "COMMITTED"
        return session, Path(context.cache_dir), clock, timers

    yield setup
    if session:
        session.close()


def open_wait(session, visit):
    frame = session.serve()
    assert (frame["node"]["name"], frame["node"]["position"]["visit"]) == ("Confirm", visit)
    payload = frame["payload_skeleton"]
    payload.update(status="PARTIAL", gate=deepcopy(MENU), output="Prepared record.",
                   user_summary="Confirm the prepared record.",
                   steps={"done": [], "not_applicable": [], "remaining": [step["key"] for step in frame["steps"]]})
    result = session.commit("Confirm", payload)
    assert result["status"] == "WAITING_USER", result
    return result["gate"]["question_id"]


def retired_gate(cache, question_id, *, reason):
    state = index(cache)
    ticket, = (ticket for ticket in state["tickets"] if ticket["question_id"] == question_id)
    assert ticket["state"] == "RETIRED"
    path = cache / f"_gate.{question_id}.json"
    record = json.loads(path.read_bytes())
    assert record["confirmation_failure"]["reason"] == reason
    assert record["consumed_by_commit"] is False
    assert record["confirmation_window"].get("selection_binding") is None
    assert all(node.get("serves", 0) == 0 for key, node in state["nodes"].items() if key.startswith("Protected"))
    return path



def open_retry(session, cache, old_question):
    before = json.loads((cache / f"_gate.{old_question}.json").read_bytes())
    original = (cache / f"_gate.{old_question}.json").read_bytes()
    blocked = session.commit("Confirm", {})
    assert blocked["status"] == "REJECTED" and blocked["errors"][0]["code"] == "CONFIRM_NOT_READY", blocked
    waiting = session.serve()
    assert waiting["run"]["state"] == "WAITING_USER", waiting
    assert waiting["node"]["position"]["visit"] == 2 and waiting["steps"] == []
    new_question = waiting["resume"]["source"]
    assert new_question != old_question
    assert session.question_id == new_question
    state = index(cache)
    assert state["current"] == {"name": "Confirm", "visit": 2}
    assert {"name": "Confirm", "visit": 1} not in state["completed"]
    assert state["revisit_events"][-1]["source_gate_ref"] == old_question
    after = json.loads((cache / f"_gate.{new_question}.json").read_bytes())
    for key in ("question", "options", "closing", "recommendation", "advice", "explanation"):
        assert before[key] == after[key]
    assert after["delivered_at"] is None and after["answered_at"] is None
    assert after["confirmation_window"]["start_ns"] is None
    assert after["confirmation_window"]["deadline_ns"] is None
    with pytest.raises(SoulRunError, match="GATE_MISMATCH"):
        session.answer_gate(old_question, "1")
    assert (cache / f"_gate.{old_question}.json").read_bytes() == original
    return new_question


def test_unavailable_interface_reopens_the_original_native_menu(timed_run):
    session, cache, _, timers = timed_run(attempts=2)
    first = open_wait(session, 1)
    outcome = session.end_confirmation(first, reason="no_interface")
    assert outcome["status"] == "CONFIRM_TIMEOUT" and outcome["run_state"] == "RUNNING", outcome
    assert outcome["next"] == {"node": "Confirm", "kind": "business"}
    retired_gate(cache, first, reason="no_interface")
    second = open_retry(session, cache, first)
    assert len(timers) == 0
    refused_before_ready = session.answer_gate(second, "1")
    assert refused_before_ready["status"] == "REJECTED"
    session.mark_confirmation_ready(second)
    answer = session.answer_gate(second, "1")
    assert answer["status"] == "ANSWERED", answer
    retry_record = json.loads((cache / f"_gate.{second}.json").read_bytes())
    assert retry_record["confirmation_window"]["selection_binding"]["value"] == "Accept this record"
    assert retry_record["question_id"] != first and retry_record["visit"] == 2
    assert not timers[0].is_alive()
    resumed = session.serve()
    assert resumed["input_authority"]["gate_answer"]["question_id"] == second
    payload = resumed["payload_skeleton"]
    payload.update(status="PASS", output="Confirmed.", user_summary="Confirmed.",
                   steps={"done": ["step1"], "not_applicable": [], "remaining": []})
    payload["user_message"] = {"has": False, "items": [], "none_reason": "No further text.", "not_applicable": []}
    committed = session.commit("Confirm", payload)
    assert committed["status"] == "COMMITTED", committed.get("errors")
    assert index(cache)["current"]["name"] == "Protected"


def test_deadline_equality_retries_only_until_declared_limit(timed_run):
    session, cache, clock, timers = timed_run(attempts=2)
    first = open_wait(session, 1)
    clock[0] = int(session.mark_confirmation_ready(first)["deadline_ns"])
    timers[0].expire()
    assert session.timer_error is None
    assert session.outcome["status"] == "CONFIRM_TIMEOUT"
    assert session.outcome["run_state"] == "RUNNING"
    retired_gate(cache, first, reason="expired")
    assert index(cache)["nodes"]["Confirm"]["human_wait_ms"] == 125
    second = open_retry(session, cache, first)
    terminal = session.end_confirmation(second, reason="no_interface")
    assert terminal["run_state"] == "FAILED"
    retired_gate(cache, second, reason="no_interface")
    assert len(index(cache)["revisit_events"]) == 1


@pytest.mark.parametrize("attempts", [None, 1, {"max_attempts": 2, "backoff_factor": 2}])
def test_pending_policy_without_supported_retry_preserves_terminal(timed_run, attempts):
    session, cache, _, _ = timed_run(attempts=attempts)
    original = open_wait(session, 1)
    result = session.end_confirmation(original, reason="no_interface")
    assert result["run_state"] == "FAILED"
    retired_gate(cache, original, reason="no_interface")
    assert not index(cache).get("revisit_events")


def test_explicit_refusal_does_not_reopen_a_gate(timed_run):
    session, cache, _, _ = timed_run(attempts=2)
    original = open_wait(session, 1)
    session.mark_confirmation_ready(original)
    result = session.answer_gate(original, "2")
    assert result["status"] == "REJECTED_BY_USER" and result["run_state"] == "ABANDONED"
    retired_gate(cache, original, reason="rejected")
    assert not index(cache).get("revisit_events")


def test_whole_session_close_at_deadline_is_terminal(timed_run):
    session, cache, clock, timers = timed_run(attempts=2)
    original = open_wait(session, 1)
    clock[0] = int(session.mark_confirmation_ready(original)["deadline_ns"])
    closed = session.close()
    assert closed["run_state"] == "FAILED"
    retired_gate(cache, original, reason="expired")
    assert not index(cache).get("revisit_events")
    assert not timers[0].is_alive()

def test_additional_steps_keep_existing_failure_boundary(timed_run):
    session, cache, _, _ = timed_run(attempts=2, extra_steps=True)
    original = open_wait(session, 1)
    result = session.end_confirmation(original, reason="no_interface")
    assert result["run_state"] == "FAILED"
    retired_gate(cache, original, reason="no_interface")
    assert not index(cache).get("revisit_events")


def test_retry_open_interruption_preserves_first_write(timed_run, monkeypatch):
    session, cache, _, _ = timed_run(attempts=2)
    original = open_wait(session, 1)
    assert session.end_confirmation(original, reason="no_interface")["run_state"] == "RUNNING"
    core = host.engine("lib.engine_core")
    real_write = core._write_index

    def interrupt_retry(store, projection):
        if projection["current"] == {"name": "Confirm", "visit": 2} and projection["run_state"] == "WAITING_USER":
            raise OSError("simulated interruption before retry index")
        return real_write(store, projection)

    with monkeypatch.context() as patch:
        patch.setattr(core, "_write_index", interrupt_retry)
        with pytest.raises(OSError, match="simulated interruption"):
            session.serve()
    first_writes = {path.name: path.read_bytes() for path in cache.glob("_gate.q*.json")}
    assert len(first_writes) == 2
    assert index(cache)["run_state"] == "RUNNING"
    with pytest.raises(SoulRunError, match="CONFIRM_RETRY_OPEN_UNPROVEN"):
        session.serve()
    assert {path.name: path.read_bytes() for path in cache.glob("_gate.q*.json")} == first_writes
    assert session.close()["run_state"] == "FAILED"
