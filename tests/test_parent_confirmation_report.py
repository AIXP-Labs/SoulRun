"""Exercise restricted parent reports through the native confirmation adapter."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path

import pytest

from conftest import AIAP_DOC, AISP_DOC, write_json
from helpers import HOST, QUESTION, index, route_payload
from soulrun import SoulRunError, host

PROMPT = "Continue with the child fixture?"
ORIGIN = "Call/component.Confirm"
PRINT = 'sys.io.print("Parent recorded a child confirmation failure.")'
MESSAGE = "Parent recorded a child confirmation failure."
IDENTITY = {"name": ORIGIN, "visit": 1}
PARENT = {"node": "Call", "visit": 1}


@pytest.fixture
def native_child(soulrun, agent):
    """Open the actual child gate through a bound, isolated SDK session."""
    sessions = []

    def start(
        routes=None, *, child_handler=None, parent_steps=None, parent_success=None,
        child_success=None, handlers=None, bound_result=False, aisp=False,
    ):
        package = agent / "aiap/demo_aiap"
        parent = deepcopy(AIAP_DOC)
        parent_graph = [
            "graph TD",
            "Call[Call] --> End((End))" if parent_success is None else "Call[Call] --> ParentNext[ParentNext]",
            "Exact[Exact] --> End",
            "Default[Default] --> End",
            "Edge[Edge] --> End",
            "Call -.-> Edge",
        ]
        parent_functions = {
            "Call": parent_steps or {"step1": "RUN aisop.component"},
            **{name: {"step1": PRINT} for name in ("Exact", "Default", "Edge")},
        }
        if routes is not None:
            parent_functions["Call"] = {**parent_functions["Call"], "on_error": routes}
        if parent_success is not None:
            parent_graph.append("ParentNext --> End((End))")
            parent_functions["ParentNext"] = {"step1": parent_success}
        if handlers is not None:
            parent_functions.update(handlers)
        parent[1]["content"].update(
            instruction="RUN aisop.main", aisop={"main": "\n".join(parent_graph)}, functions=parent_functions,
        )
        child = deepcopy(AIAP_DOC)
        child[0]["content"]["id"] = "component"
        child_graph = [
            "graph TD",
            "Confirm[Confirm] --> End((End))" if child_success is None else "Confirm[Confirm] --> ChildNext[ChildNext]",
        ]
        child_functions = {"Confirm": {"step1": f"sys.io.confirm('{PROMPT}', timeout=0.125)"}}
        if child_handler is not None:
            child_graph.append("ChildError[ChildError] --> End")
            child_functions["Confirm"]["on_error"] = {"confirm_timeout": "ChildError"}
            child_functions["ChildError"] = {"step1": child_handler}
        if child_success is not None:
            child_graph.append("ChildNext --> End((End))")
            child_functions["ChildNext"] = {"step1": child_success}
        child[1]["content"].update(
            instruction="RUN aisop.main", aisop={"main": "\n".join(child_graph)}, functions=child_functions,
        )
        if bound_result or aisp:
            package = agent / "aisp/demo_aisp"
            skill = deepcopy(AISP_DOC)
            skill[0]["content"].update(axiom_0="Human_Sovereignty_and_Wellbeing", loading_mode="normal")
            skill[1]["content"]["instruction"] = (
                "STRICTLY OBEY aisp_contract; its non_negotiable rules are inviolable; then RUN aisop.main"
            )
            skill[1]["content"]["aisp_contract"].update(
                non_negotiable=[{"rule": "Keep the isolated program bound.", "enforced_by": "aisop.main"}],
            )
            if bound_result:
                parent_functions["Call"]["step1"] = "RUN aisop.component -> result"
            skill[1]["content"].update(
                aisop={"main": "\n".join(parent_graph), "component": "\n".join(child_graph)},
                functions={**parent_functions, **child_functions},
            )
            write_json(package / "aisp.aisop.json", skill)
            selection = {"aisp": package}
        else:
            write_json(package / "main.aisop.json", parent)
            write_json(package / "component.aisop.json", child)
            selection = {"aiap": package}
        ctx = soulrun(user_message=QUESTION, **selection, **HOST)
        cache = Path(ctx.cache_dir)
        session = host.bind_timed_confirmation(ctx, clock_ns=lambda: 1_000_000_000)
        sessions.append(session)
        assert session.commit("Router.match", route_payload(session.serve(), package.name))["status"] == "COMMITTED"
        top = session.serve()["payload_skeleton"]
        top.update(output="Call", outer_nodes_in_path=["Call"], user_summary="Call the local component.")
        assert session.commit("Router.cache-setup", top)["status"] == "COMMITTED"
        frame = session.serve()
        assert frame["node"]["name"] == ORIGIN, frame["node"]
        payload = frame["payload_skeleton"]
        payload.update(
            status="PARTIAL", output="Wait.", user_summary="Wait for the confirmation.",
            steps={"done": [], "not_applicable": [], "remaining": ["step1"]},
            gate={
                "question": PROMPT, "options": [
                    {"intent": "approve", "kind": "execute", "label": "Approve"},
                    {"intent": "cancel", "kind": "cancel", "label": "Cancel"},
                ], "recommendation": "approve", "closing": "Choose.",
                "advice": "The local action is isolated.", "explanation": "The exact child fixture.",
            },
        )
        waiting = session.commit(ORIGIN, payload)
        assert waiting["status"] == "WAITING_USER", waiting.get("errors")
        question = waiting["gate"]["question_id"]
        return session, cache, question, package

    yield start
    for session in sessions:
        session.close()


def end_without_interface(session, cache, question):
    waiting = index(cache)
    assert waiting["current"] == IDENTITY
    assert waiting["run_state"] == "WAITING_USER"
    terminal = session.end_confirmation(question, reason="no_interface")
    assert terminal["status"] == "CONFIRM_TIMEOUT" and terminal["run_state"] == "FAILED"
    failure = terminal["confirmation_failure"]
    assert failure["question_id"] == question and failure["error_type"] == "confirm_timeout"
    assert (failure["node"], failure["visit"], failure["step"]) == (ORIGIN, 1, "step1")
    assert failure["parent_frames"] == [PARENT] and failure["reason"] == "no_interface"
    settled = index(cache)
    assert settled["current"] == IDENTITY
    assert settled["run_termination"]["resume_prohibited"] is True
    assert settled["call_stack"] == waiting["call_stack"]
    assert settled["completed"] == waiting["completed"]
    assert settled["nodes"]["Call"] == waiting["nodes"]["Call"]
    for name in ("Exact", "Default", "Edge", "ParentNext", "Call/component.ChildError", "Call/component.ChildNext"):
        assert settled["nodes"].get(name) == waiting["nodes"].get(name)
    tickets = [item for item in settled["tickets"] if item["question_id"] == question]
    assert len(tickets) == 1 and tickets[0]["state"] == "RETIRED"
    gate_path = cache / f"_gate.{question}.json"
    raw_gate = gate_path.read_bytes()
    gate = json.loads(raw_gate)
    assert gate["confirmation_failure"] == failure
    assert gate["consumed_by_commit"] is False
    assert gate["confirmation_window"].get("selection_binding") is None
    raw_index = (cache / "_index.json").read_bytes()
    inspection = session.inspect_failure_route()
    assert inspection["applied"] is False and inspection["failure"] == failure
    view = session.serve()
    assert view["run"]["state"] == "FAILED" and view["steps"] == []
    with pytest.raises(SoulRunError, match="GATE_MISMATCH"):
        session.answer_gate(question, "1")
    assert session.serve() == view
    assert (cache / "_index.json").read_bytes() == raw_index and gate_path.read_bytes() == raw_gate
    return terminal, settled, inspection, view, raw_gate


@pytest.mark.parametrize(
    ("routes", "handler", "route_source"),
    [
        ({"confirm_timeout": "Exact", "default": "Default"}, "Exact", "exact_type"),
        ({"confirm_rejected": "Exact", "default": "Default"}, "Default", "default"),
        ({"confirm_rejected": "Exact"}, "Edge", "error_edge"),
    ],
)
def test_parent_native_print_keeps_the_child_failure_terminal(native_child, routes, handler, route_source):
    session, cache, question, package = native_child(routes)
    terminal, settled, inspection, view, raw_gate = end_without_interface(session, cache, question)
    assert inspection["status"] == "unhandled_subgraph" and inspection["handler"] is None
    report = terminal["confirmation_failure_report"]
    assert settled["confirmation_failure_report"] == view["confirmation_failure_report"] == report
    assert report["kind"] == "native_print" and report["authority"] == "none"
    assert report["message"] == MESSAGE and report["handler_step"] == "step1"
    assert report["handler_node"] == handler and report["route_source"] == route_source
    assert report["question_id"] == question and report["source_node"] == ORIGIN
    assert (report["source_visit"], report["error_type"], report["reason"]) == (1, "confirm_timeout", "no_interface")
    assert report["gate_sha256"] == sha256(raw_gate).hexdigest()
    assert report["document_sha256"] == sha256((package / "component.aisop.json").read_bytes()).hexdigest()
    assert report["parent_document_sha256"] == sha256((package / "main.aisop.json").read_bytes()).hexdigest()
    assert (report["parent_node"], report["parent_visit"], report["source_step"]) == ("Call", 1, "step1")


@pytest.mark.parametrize("child_handler", [PRINT, 'sys.io.write("isolated.txt", "Never dispatched")'])
def test_selected_child_handler_cannot_fall_through_to_parent(native_child, child_handler):
    session, cache, question, _ = native_child({"confirm_timeout": "Exact"}, child_handler=child_handler)
    terminal, settled, inspection, view, _ = end_without_interface(session, cache, question)
    assert inspection["status"] == "route_candidate"
    assert inspection["handler"]["node"] == "Call/component.ChildError"
    assert all("confirmation_failure_report" not in item for item in (terminal, settled, view))


@pytest.mark.parametrize(
    "options",
    [
        {"parent_steps": {"step1": "RUN aisop.component", "step2": 'sys.io.print("Unexecuted parent step.")'}},
        {"bound_result": True},
        {"aisp": True},
        {"parent_success": PRINT},
        {"child_success": PRINT},
        {"handlers": {"Exact": {"step1": 'sys.io.notify("Unexecuted notification.")'}}},
    ],
)
def test_unsafe_or_non_distinct_parent_report_remains_absent(native_child, options):
    session, cache, question, _ = native_child({"confirm_timeout": "Exact", "default": "Default"}, **options)
    terminal, settled, inspection, view, _ = end_without_interface(session, cache, question)
    assert inspection["status"] == "unhandled_subgraph"
    if options.get("aisp"):
        assert not settled["call_stack"][-1].get("call_binding")
    if options.get("bound_result"):
        assert settled["call_stack"][-1]["call_binding"]["receiver"] == "result"
        assert settled["nodes"]["Call"]["module"]["state"] == "OPEN"
        assert not settled["nodes"]["Call"]["module"].get("completion_sha256")
    assert all("confirmation_failure_report" not in item for item in (terminal, settled, view))


def test_parent_report_is_absent_after_whole_session_close(native_child):
    session, cache, question, _ = native_child({"confirm_timeout": "Exact"})
    old = index(cache)
    session.close()
    settled = index(cache)
    assert settled["run_state"] == "FAILED"
    assert settled["current"] == old["current"] == IDENTITY
    assert settled["call_stack"] == old["call_stack"]
    assert settled["nodes"]["Call"] == old["nodes"]["Call"]
    assert "confirmation_failure_report" not in settled
    gate = json.loads((cache / f"_gate.{question}.json").read_bytes())
    assert gate["confirmation_failure"]["reason"] == "host_ended"


def test_local_report_reader_binds_question_and_parent_manifest(native_child):
    session, cache, question, _ = native_child({"confirm_timeout": "Exact"})
    assert host.read_confirmation_failure_report(cache, question) is None
    terminal = session.end_confirmation(question, reason="no_interface")
    expected = terminal["confirmation_failure_report"]
    manifest = cache / "_Call" / "_manifest.json"
    raw_manifest = manifest.read_bytes()
    assert (expected["parent_call_step"], expected["parent_manifest_sha256"]) == (
        "step1", sha256(raw_manifest).hexdigest(),
    )
    state = (cache / "_index.json").read_bytes()
    assert host.read_confirmation_failure_report(cache, question) == expected
    assert host.read_confirmation_failure_report(cache, "q999-00000000") is None
    assert (cache / "_index.json").read_bytes() == state
    manifest.write_bytes(raw_manifest + b"\n")
    assert host.read_confirmation_failure_report(cache, question) is None
    assert "confirmation_failure_report" not in session.serve()
    assert (cache / "_index.json").read_bytes() == state


def test_a_changed_open_frame_manifest_cannot_qualify(native_child):
    session, cache, question, _ = native_child({"confirm_timeout": "Exact"})
    manifest = cache / "_Call" / "_manifest.json"
    opening = json.loads(manifest.read_bytes())
    opening["parent_visit"] += 1
    write_json(manifest, opening)
    terminal, settled, inspection, view, _ = end_without_interface(session, cache, question)
    assert inspection["status"] == "unhandled_subgraph"
    assert all("confirmation_failure_report" not in item for item in (terminal, settled, view))
    assert host.read_confirmation_failure_report(cache, question) is None
