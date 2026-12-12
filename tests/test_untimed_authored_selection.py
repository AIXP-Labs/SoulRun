"""Check fixed AISOP confirmation labels and refusal through the native gate."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path

import pytest

from conftest import AIAP_DOC, write_json
from helpers import HOST, QUESTION, route_payload
from soulrun import host

PROMPT = "Review the local summary?"
AUTHORED = [
    {"intent": "read", "kind": "execute", "label": "Read summary"},
    {"intent": "print", "kind": "execute", "label": "Print summary"},
    {"intent": "cancel", "kind": "cancel", "label": "Reject"},
]


@pytest.fixture
def fixed_gate(soulrun, agent, tmp_path):
    package = agent / "aiap" / "demo_aiap"
    doc = deepcopy(AIAP_DOC)
    doc[0]["content"].update(protocol="AISOP V1.0.0", flow_format="jsonflow")
    doc[1]["content"].update(
        instruction="RUN aisop.main",
        aisop={"main": {"Ask": {"next": ["Protected"]}, "Protected": {"next": ["End"]},
                        "Report": {"next": ["End"]}, "End": {}}},
        functions={
            "Ask": {"step1": f"sys.io.confirm('{PROMPT}', options=['Read summary', 'Print summary']) -> selected",
                    "on_error": {"confirm_rejected": "Report"}},
            "Protected": {"step1": "Review the synthetic success path."},
            "Report": {"step1": "Report that the local summary was refused."},
        },
    )
    write_json(package / "main.aisop.json", doc)
    obj = soulrun(user_message=QUESTION, aiap=package, session_id="authored-menu",
                  channel="cli", soulrun_cache_dir=tmp_path / "cache", **HOST)
    cache = Path(obj.cache_dir)
    core = host.engine("lib.engine_core")

    def commit(node, payload):
        return core.commit(cache, node, json.dumps(payload))

    assert commit("Router.match", route_payload(core.serve(cache), "demo_aiap"))["status"] == "COMMITTED"
    plan = core.serve(cache)["payload_skeleton"]
    plan.update(output="Ask > Protected", outer_nodes_in_path=["Ask", "Protected"],
                user_summary="Review the original local menu.")
    assert commit("Router.cache-setup", plan)["status"] == "COMMITTED"
    proposal = core.serve(cache)["payload_skeleton"]
    proposal.update(
        status="PARTIAL", output="Await the local decision.", user_summary="Show the original question.",
        steps={"done": [], "not_applicable": [], "remaining": ["step1"]},
        gate={"question": PROMPT, "options": deepcopy(AUTHORED),
              "closing": "Choose by number.", "recommendation": "read",
              "advice": "Read the local options.", "explanation": "The original menu is the authority."},
    )
    return core, core.RunStore(cache), commit, proposal


def snapshot(cache):
    return {path.relative_to(cache): sha256(path.read_bytes()).hexdigest()
            for path in cache.rglob("*") if path.is_file()}


@pytest.mark.parametrize("change", ["label", "order", "extra", "prompt"])
def test_fixed_menu_rejects_mismatched_presentation(fixed_gate, change):
    _, store, commit, proposal = fixed_gate
    gate = proposal["gate"]
    if change == "label":
        gate["options"][0]["label"] = "Replace summary"
    elif change == "order":
        gate["options"][0], gate["options"][1] = gate["options"][1], gate["options"][0]
    elif change == "extra":
        gate["options"].insert(2, {"intent": "extra", "kind": "execute", "label": "Extra scope"})
    else:
        gate["question"] = "Review another local record?"
    before = snapshot(store.cache_dir)
    result = commit("Ask", proposal)
    assert result["status"] == "REJECTED"
    assert result["errors"][0]["code"] == "CONFIRM_ARGUMENT_ERROR"
    assert snapshot(store.cache_dir) == before


def test_fixed_menu_waits_for_ready_and_routes_refusal_once(fixed_gate):
    core, store, commit, proposal = fixed_gate
    cache = store.cache_dir
    opened = commit("Ask", proposal)
    assert opened["status"] == "WAITING_USER"
    question_id = opened["gate"]["question_id"]
    original = store.read_json(store.gate_path(question_id))
    assert original["question"] == PROMPT and original["options"] == AUTHORED
    assert original["untimed_selection"] == {
        "step": "step1", "store": "selected", "native_labels": {"read": "Read summary", "print": "Print summary"},
    }
    assert core.mark_delivered(cache, question_id)["status"] == "DELIVERED"
    before = snapshot(cache)
    early = core.answer_gate(cache, question_id, "3", by="host")
    assert early["errors"][0]["code"] == "CONFIRM_NOT_READY"
    assert snapshot(cache) == before

    ready = core.mark_confirmation_ready(cache, question_id)
    assert ready["status"] == "DELIVERED"
    assert ready["ready_at"] and ready.get("deadline_ns") is None
    assert core.mark_confirmation_ready(cache, question_id) == ready
    refusal = core.answer_gate(cache, question_id, "3", by="host")
    assert refusal["status"] == "ROUTED" and refusal["next"]["node"] == "Report"
    assert core.answer_gate(cache, question_id, "3", by="host")["status"] == "REJECTED"
    ledger = core._read_ledger(store)
    assert not core.ledger_errors(ledger)
    assert [row["chosen_intent"] for row in ledger if row["kind"] == "gate_answer"] == ["cancel"]
    settled = store.read_json(store.gate_path(question_id))
    assert settled["consumed_by_commit"] is False
    index = store.read_index()
    assert "selected" not in index["context"]
    assert not index["nodes"].get("Protected", {}).get("serves")
