"""A host-confirmed local choice can fail its exact authored comparison."""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from conftest import write_json
from helpers import HOST, QUESTION, route_payload
from soulrun import host
from test_external_document_metadata import _program


PROMPT = "Choose a local summary route?"
OPTIONS = [
    {"intent": "summary", "kind": "execute", "label": "Read summary"},
    {"intent": "details", "kind": "execute", "label": "Read details"},
    {"intent": "cancel", "kind": "cancel", "label": "Reject"},
]
EXPRESSION = 'selected == "Read summary"'
NO_MESSAGE = {"has": False, "items": [], "none_reason": "Local fixture.", "not_applicable": []}


@pytest.fixture
def open_menu(soulrun, agent, tmp_path):
    def start(expression=EXPRESSION, *, handler=True):
        package = agent / "aiap" / "demo_aiap"
        doc = _program("Ask")
        user = doc[1]["content"]
        user["aisop"]["main"] = {
            "Ask": {"next": ["Protected"], "error": "Fallback"},
            "Protected": {"next": ["End"]}, "Recovery": {"next": ["End"]},
            "Fallback": {"next": ["End"]}, "End": {},
        }
        user["functions"] = {
            "Ask": {
                "step1": f"sys.io.confirm('{PROMPT}', options=['Read summary', 'Read details']) -> selected",
                "step2": f"sys.assert('{expression}')",
            },
            "Protected": {"step1": "Record the passing local choice."},
            "Recovery": {"step1": "Record the failed local assertion."},
            "Fallback": {"step1": "Record the legacy fallback."},
        }
        if handler:
            user["functions"]["Ask"]["on_error"] = {"assertion_error": "Recovery"}
        write_json(package / "main.aisop.json", doc)
        run = soulrun(user_message=QUESTION, aiap=package, session_id="bound-assertion",
                      channel="cli", soulrun_cache_dir=tmp_path / "cache", **HOST)
        core = host.engine("lib.engine_core")
        store = core.RunStore(Path(run.cache_dir))

        def serve():
            return core.serve(store.cache_dir)

        def commit(node, payload):
            return core.commit(store.cache_dir, node, json.dumps(payload))

        assert commit("Router.match", route_payload(serve(), "demo_aiap"))["status"] == "COMMITTED"
        setup = serve()["payload_skeleton"]
        setup.update(output="Ask > Protected", outer_nodes_in_path=["Ask", "Protected"],
                     user_summary="Plan the local choice.")
        assert commit("Router.cache-setup", setup)["status"] == "COMMITTED"
        proposal = serve()["payload_skeleton"]
        proposal.update(
            status="PARTIAL", output="Await native input.", user_summary="Open the original local menu.",
            steps={"done": [], "not_applicable": [], "remaining": ["step1", "step2"]},
            gate={"question": PROMPT, "options": deepcopy(OPTIONS), "closing": "Choose by number.",
                  "recommendation": "summary", "advice": "Use the original local options.",
                  "explanation": "This fixture performs no external action."},
        )
        opened = commit("Ask", proposal)
        assert opened["status"] == "WAITING_USER", opened
        return core, store, serve, commit, opened["gate"]["question_id"]

    return start


def _answer(core, store, qid, answer, *, native):
    if native:
        assert core.mark_confirmation_ready(store.cache_dir, qid)["status"] == "DELIVERED"
    else:
        assert core.mark_delivered(store.cache_dir, qid)["status"] == "DELIVERED"
    result = core.answer_gate(store.cache_dir, qid, answer, by="host")
    assert result["status"] == "ANSWERED", result
    return result


def _finish(serve, *, snapshot=None, result=False):
    resumed = serve()
    proposal = resumed["payload_skeleton"]
    proposal.update(status="PASS", output={"local": "checked"}, user_summary="Check the local selection.",
                    steps={"done": ["step1", "step2"], "not_applicable": [], "remaining": []},
                    user_message=deepcopy(NO_MESSAGE))
    proposal["evidence"]["sys_assert_results"] = [
        {"step": "step2", "context_snapshot": {} if snapshot is None else snapshot, "result": result}
    ]
    return resumed, proposal


@pytest.mark.parametrize("choice,expected", [("1", "Protected"), ("2", "Recovery")])
def test_local_original_selection_drives_author_assertion(open_menu, choice, expected):
    core, store, serve, commit, qid = open_menu()
    file = store.gate_path(qid)
    menu = store.read_json(file)
    assert "untimed_selection" in menu
    result = choice == "1"
    _answer(core, store, qid, choice, native=True)
    resumed, proposal = _finish(serve, result=result)
    assert resumed["input_authority"]["node_local_bindings"]["selected"] == OPTIONS[int(choice) - 1]["label"]
    reply = commit("Ask", proposal)
    assert reply["status"] == "COMMITTED" and reply["next"]["node"] == expected, reply
    node = store.read_index()["nodes"]["Ask"]
    assert node["status"] == ("COMMITTED" if result else "FAILED")
    index = store.read_index()
    work = store.read_json(core._cache_path_for(store, index, core._catalog_entry(index, "Ask"), 1))
    final = work["continuations"][-1]
    assert final["machine"]["assertion_failed"] is (not result)
    assert final["payload"]["status"] == ("FAIL" if not result else "PASS")
    assert final["payload"].get("error_type") == ("assertion_error" if not result else None)
    accepted = store.read_json(file)
    assert accepted["consumed_by_commit"]
    assert [row["question_id"] for row in core._read_ledger(store) if row["kind"] == "gate_answer"] == [qid]


@pytest.mark.parametrize(
    "change,diagnostic",
    [
        ("snapshot", "ASSERTION_RESULT_MISMATCH"),
        ("reported-result", "ASSERTION_RESULT_MISMATCH"),
        ("gate-binding", "HUMAN_REPLY_BINDING_INVALID"),
        ("different-question", "HUMAN_REPLY_BINDING_INVALID"),
        ("different-menu", "HUMAN_REPLY_BINDING_INVALID"),
        ("coherent-gate-replacement", "HUMAN_REPLY_BINDING_INVALID"),
        ("missing-binding", "HUMAN_REPLY_BINDING_INVALID"),
        ("missing-ledger", "HUMAN_REPLY_BINDING_INVALID"),
    ],
)
def test_local_original_choice_refuses_unproven_assertion(open_menu, change, diagnostic):
    core, store, serve, commit, qid = open_menu()
    file = store.gate_path(qid)
    assert core.answer_gate(store.cache_dir, qid, "2", by="host")["errors"][0]["code"] == "CONFIRM_NOT_READY"
    _answer(core, store, qid, "2", native=True)
    _, proposal = _finish(serve)
    original_record = file.read_bytes()
    original_ledger = store.evidence_path.read_bytes()
    record = store.read_json(file)
    if change == "snapshot":
        proposal["evidence"]["sys_assert_results"][0]["context_snapshot"] = {"selected": "Read summary"}
    elif change == "reported-result":
        proposal["evidence"]["sys_assert_results"][0]["result"] = True
    elif change == "gate-binding":
        record["untimed_selection"]["selection_binding"]["value"] = "Read summary"
        write_json(file, record)
    elif change == "different-question":
        record["question"] = "Replace the local selection?"
        write_json(file, record)
    elif change == "different-menu":
        record["options"][0]["label"] = "Replace the local summary"
        write_json(file, record)
    elif change == "coherent-gate-replacement":
        record.update(chosen_intent="summary", chosen_label="Read summary")
        record["untimed_selection"]["selection_binding"]["value"] = "Read summary"
        write_json(file, record)
    elif change == "missing-binding":
        del record["untimed_selection"]
        write_json(file, record)
    else:
        store.evidence_path.unlink()
    after_change = (
        store.index_path.read_bytes(), file.read_bytes(),
        store.evidence_path.read_bytes() if store.evidence_path.exists() else None,
    )
    reply = commit("Ask", proposal)
    assert reply["status"] == "REJECTED", reply
    assert reply["errors"][0]["code"] == diagnostic
    assert after_change == (
        store.index_path.read_bytes(), file.read_bytes(),
        store.evidence_path.read_bytes() if store.evidence_path.exists() else None,
    )
    file.write_bytes(original_record)
    store.evidence_path.write_bytes(original_ledger)
    _, original_proposal = _finish(serve)
    assert commit("Ask", original_proposal)["next"]["node"] == "Recovery"


@pytest.mark.parametrize(
    "expression,handler,legacy_warning",
    [(EXPRESSION, False, False), ("selected in choices", True, True)],
)
def test_legacy_assertion_paths_keep_their_old_gate_and_fallback(open_menu, expression, handler, legacy_warning):
    core, store, serve, commit, qid = open_menu(expression, handler=handler)
    file = store.gate_path(qid)
    assert "untimed_selection" not in store.read_json(file)
    _answer(core, store, qid, "2", native=False)
    _, proposal = _finish(serve, snapshot={"selected": "Read details", "choices": ["Read summary"]})
    reply = commit("Ask", proposal)
    assert reply["status"] == "COMMITTED" and reply["next"]["node"] == "Fallback", reply
    index = store.read_index()
    record = store.read_json(core._cache_path_for(store, index, core._catalog_entry(index, "Ask"), 1))
    final = record["continuations"][-1]
    assert final["payload"]["status"] == "PASS" and final["payload"].get("error_type") is None
    assert ("ASSERT_EXPRESSION_UNSUPPORTED" in [row["code"] for row in final["machine"]["engine_anomalies"]]) is legacy_warning


def test_inequality_routes_a_false_native_comparison(open_menu):
    core, store, serve, commit, qid = open_menu('selected != "Read summary"')
    _answer(core, store, qid, "1", native=True)
    _, proposal = _finish(serve)
    assert commit("Ask", proposal)["next"]["node"] == "Recovery"


def test_existing_explicit_failure_type_retains_its_route(open_menu):
    core, store, serve, commit, qid = open_menu()
    _answer(core, store, qid, "2", native=True)
    _, proposal = _finish(serve)
    proposal.update(status="FAIL", error_type="external_error")
    reply = commit("Ask", proposal)
    assert reply["status"] == "COMMITTED" and reply["next"]["node"] == "Fallback", reply
    index = store.read_index()
    record = store.read_json(core._cache_path_for(store, index, core._catalog_entry(index, "Ask"), 1))
    assert record["continuations"][-1]["payload"]["error_type"] == "external_error"


def test_missing_native_choice_file_never_settles(open_menu):
    core, store, serve, commit, qid = open_menu()
    _answer(core, store, qid, "2", native=True)
    _, proposal = _finish(serve)
    before = store.index_path.read_bytes(), store.evidence_path.read_bytes()
    record = store.gate_path(qid)
    original = record.read_bytes()
    record.unlink()
    with pytest.raises(core.RunStoreError, match="CACHE_MISSING"):
        commit("Ask", proposal)
    assert before == (store.index_path.read_bytes(), store.evidence_path.read_bytes())
    assert not record.exists()
    record.write_bytes(original)
    assert commit("Ask", proposal)["next"]["node"] == "Recovery"


@pytest.mark.parametrize("choice,target", [("1", "Protected"), ("2", "Recovery")])
def test_safety_continue_rejoins_the_same_original_native_choice(open_menu, choice, target):
    from test_round7_line_f import DOUBT

    core, store, serve, commit, first_qid = open_menu()
    first = store.gate_path(first_qid)
    _answer(core, store, first_qid, choice, native=True)
    _, proposal = _finish(serve, result=choice == "1")
    proposal.update(status="PARTIAL", steps={"done": ["step1"], "remaining": ["step2"], "not_applicable": []},
                    hsaw_items=[deepcopy(DOUBT)])
    proposal["evidence"]["sys_assert_results"] = []
    paused = commit("Ask", proposal)
    assert paused["status"] == "WAITING_USER", paused
    second_qid = paused["gate"]["question_id"]
    second = store.gate_path(second_qid)
    assert second_qid != first_qid and store.read_json(first)["consumed_by_commit"]
    assert store.read_json(second)["source"] == "hsaw_doubt"
    serve()
    resumed = core.answer_gate(store.cache_dir, second_qid, "1", by="host")
    assert resumed["status"] == "ANSWERED", resumed
    first_bytes = first.read_bytes()
    original = OPTIONS[int(choice) - 1]["label"]
    frame, final = _finish(serve, result=choice == "1")
    assert frame["input_authority"]["gate_answer"]["question_id"] == second_qid
    assert frame["input_authority"]["node_local_bindings"]["selected"] == original
    bad = deepcopy(final)
    bad["evidence"]["sys_assert_results"][0]["context_snapshot"] = {"selected": "Substituted"}
    before = store.index_path.read_bytes(), store.evidence_path.read_bytes(), second.read_bytes()
    rejected = commit("Ask", bad)
    assert rejected["errors"][0]["code"] == "ASSERTION_RESULT_MISMATCH"
    assert before == (store.index_path.read_bytes(), store.evidence_path.read_bytes(), second.read_bytes())
    finished = commit("Ask", final)
    assert finished["status"] == "COMMITTED" and finished["next"]["node"] == target, finished
    assert first.read_bytes() == first_bytes and store.read_json(second)["consumed_by_commit"]
    answer_ids = [row["question_id"] for row in core._read_ledger(store) if row["kind"] == "gate_answer"]
    assert answer_ids == [first_qid, second_qid]


def test_missing_paused_occurrence_never_falls_back(open_menu):
    core, store, serve, commit, qid = open_menu()
    _answer(core, store, qid, "1", native=True)
    _, proposal = _finish(serve, result=True)
    index = store.read_index()
    original = core._cache_path_for(store, index, core._catalog_entry(index, "Ask"), 1)
    contents = original.read_bytes()
    original.unlink()
    before = store.index_path.read_bytes(), store.evidence_path.read_bytes(), store.gate_path(qid).read_bytes()
    rejected = commit("Ask", proposal)
    assert rejected["status"] == "REJECTED" and rejected["errors"][0]["code"] == "CONTINUATION_EVIDENCE_CHANGED"
    with pytest.raises(core.EngineError, match="accepted confirmation pause"):
        serve()
    assert before == (store.index_path.read_bytes(), store.evidence_path.read_bytes(), store.gate_path(qid).read_bytes())
    assert not original.exists()
    original.write_bytes(contents)
    assert commit("Ask", proposal)["next"]["node"] == "Protected"


@pytest.mark.parametrize(
    "severity,disposition,impact",
    [("low", "REPORT", "documentation"), ("medium", "ADVISE", "behavior")],
)
def test_nonblocking_safety_observations_keep_the_exact_error_route(open_menu, severity, disposition, impact):
    from test_round7_line_f import DOUBT

    core, store, serve, commit, qid = open_menu()
    _answer(core, store, qid, "2", native=True)
    _, proposal = _finish(serve)
    item = {**DOUBT, "category": "problem", "severity": severity, "disposition": disposition,
            "impact_classes": [impact], "title": "Local fixture annotation",
            "description": "An unrelated local diagnostic is recorded.",
            "classification_rationale": "It does not alter the original choice or the assertion.",
            "recommendation": "Record the diagnostic separately."}
    proposal["hsaw_items"] = [item]
    reply = commit("Ask", proposal)
    assert reply["status"] == "COMMITTED" and reply["next"]["node"] == "Recovery", reply
    index = store.read_index()
    record = store.read_json(core._cache_path_for(store, index, core._catalog_entry(index, "Ask"), 1))
    final = record["continuations"][-1]
    assert final["payload"]["error_type"] == "assertion_error"
    assert final["machine"]["hsaw"]["items"][0]["disposition"] == disposition


def test_native_hard_failure_has_priority_over_the_comparison_route(open_menu):
    from test_round7_line_f import DOUBT

    core, store, serve, commit, qid = open_menu()
    _answer(core, store, qid, "2", native=True)
    _, proposal = _finish(serve)
    proposal.update(status="FAIL", hsaw_items=[{**DOUBT, "disposition": "HARD_FAIL"}])
    reply = commit("Ask", proposal)
    assert reply["status"] == "COMMITTED", reply
    index = store.read_index()
    assert not index["nodes"].get("Recovery", {}).get("serves")
    assert not index["nodes"].get("Fallback", {}).get("serves")
    assert "HSAW HARD_FAIL" in index["run_termination"]["reason"]
    record = store.read_json(core._cache_path_for(store, index, core._catalog_entry(index, "Ask"), 1))
    assert record["continuations"][-1]["payload"].get("error_type") is None


def test_submitted_vars_cannot_replace_an_original_choice(open_menu):
    core, store, serve, commit, qid = open_menu()
    _answer(core, store, qid, "2", native=True)
    _, final = _finish(serve)
    final["vars"] = {"selected": "Read summary"}
    before = store.index_path.read_bytes(), store.evidence_path.read_bytes(), store.gate_path(qid).read_bytes()
    reply = commit("Ask", final)
    assert reply["status"] == "REJECTED" and reply["errors"][0]["field"] == "vars.selected"
    assert before == (store.index_path.read_bytes(), store.evidence_path.read_bytes(), store.gate_path(qid).read_bytes())
    final["vars"]["selected"] = "Read details"
    assert commit("Ask", final)["next"]["node"] == "Recovery"
