"""A refusal must never reach the protected step, and sys.io.input must accept the human's own words."""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from conftest import AIAP_DOC, write_json
from helpers import QUESTION, route_payload
from soulrun import host

EMPTY = {"has": False, "items": [], "none_reason": "Local control only.", "not_applicable": []}
TEXT = 'Shorten the second part,\nand add "owner: Ann".  '


def start(soulrun, agent, graph, functions, path):
    package = agent / "aiap/demo_aiap"
    program = deepcopy(AIAP_DOC)
    program[0]["content"].update(protocol="AISOP V1.0.0", flow_format="jsonflow")
    program[1]["content"].update(instruction="RUN aisop.main", aisop={"main": graph}, functions=functions)
    write_json(package / "main.aisop.json", program)
    ctx = soulrun(user_message=QUESTION, agent_dir=agent, aiap=package, session_id="local-refusal", channel="cli",
                  model="offline", host_tools={"agent": False}, host_fences=(), soulrun_cache_dir=agent / "cache")
    core = host.engine("lib.engine_core")
    cache = Path(ctx.cache_dir)
    route = route_payload(core.serve(cache), "demo_aiap")
    assert core.commit(cache, "Router.match", json.dumps(route))["status"] == "COMMITTED"
    setup = core.serve(cache)["payload_skeleton"]
    setup.update(output=" > ".join(path), outer_nodes_in_path=path, user_summary="Local plan.")
    assert core.commit(cache, "Router.cache-setup", json.dumps(setup))["status"] == "COMMITTED"
    return core, core.RunStore(cache)


def ask(core, store, options, *, question="Save the note?"):
    frame = core.serve(store.cache_dir)
    payload = deepcopy(frame["payload_skeleton"])
    payload.update(status="PARTIAL", output="Waiting.", user_summary="Waiting.",
                   steps={"done": [], "remaining": frame["node_facts"]["step_keys"], "not_applicable": []},
                   gate={"question": question, "closing": "Choose one.", "recommendation": options[0]["intent"],
                         "explanation": "Saving writes one file.", "advice": "Read it first.", "options": options})
    result = core.commit(store.cache_dir, "Ask", json.dumps(payload))
    assert result["status"] == "WAITING_USER", result.get("errors")
    core.mark_delivered(store.cache_dir, result["gate"]["question_id"])
    return result["gate"]["question_id"]


def complete(core, store, hint=None, output="Done."):
    frame = core.serve(store.cache_dir)
    payload = deepcopy(frame["payload_skeleton"])
    payload.pop("gate", None)
    payload.pop("next_hint", None)
    payload.update(status="PASS", output=output, user_summary="Done.", user_message=EMPTY,
                   steps={"done": frame["node_facts"]["step_keys"], "remaining": [], "not_applicable": []})
    if hint:
        payload["next_hint"] = hint
    return core.commit(store.cache_dir, "Ask", json.dumps(payload))


def current(core, store):
    return core.serve(store.cache_dir)["node"]["name"]


TAIL = {"Save": {"next": ["End"]}, "Declined": {"next": ["End"]}, "End": {}}
WORK = {"Save": {"step1": "Write note.txt."}, "Declined": {"step1": "Say that nothing was written."}}
CONFIRM = {"step1": "sys.io.confirm('Save the note?')"}


@pytest.mark.parametrize("name", ["intent", "label"])
def test_a_chosen_branch_name_binds_its_successor(soulrun, agent, name):
    graph = {"Ask": {"branches": {"approved": "Save", "rejected": "Declined"}}, **TAIL}
    core, store = start(soulrun, agent, graph, {"Ask": CONFIRM, **WORK}, ["Ask", "Save"])
    no = {"kind": "execute", "label": "Do not save", "intent": "rejected"}
    if name == "label":
        no.update(label="rejected", intent="stop_here")
    qid = ask(core, store, [{"kind": "execute", "label": "Save it", "intent": "approved"}, no,
                            {"kind": "cancel", "label": "Cancel", "intent": "cancel"}])
    assert core.answer_gate(store.cache_dir, qid, "2")["status"] == "ANSWERED"
    conflict = complete(core, store, "Save")
    assert conflict["status"] == "REJECTED" and conflict["errors"][0]["code"] == "GATE_BRANCH_CONFLICT"
    assert complete(core, store)["status"] == "COMMITTED"
    assert current(core, store) == "Declined"


@pytest.mark.parametrize("label", ["不保存", "Do not save", "暂不", "取消", "No, keep the old file"])
@pytest.mark.parametrize("declared", [True, False])
def test_refusing_a_declared_confirm_never_reaches_the_protected_step(soulrun, agent, label, declared):
    ask_fn = dict(CONFIRM, on_error={"confirm_rejected": "Declined"}) if declared else CONFIRM
    graph = {"Ask": {"next": ["Save"], **({"error": "Declined"} if declared else {})}, **TAIL}
    if not declared:
        graph["Save"] = {"next": ["Declined"]}
    core, store = start(soulrun, agent, graph, {"Ask": ask_fn, **WORK}, ["Ask", "Save"])
    qid = ask(core, store, [{"kind": "execute", "label": "Save it", "intent": "save"},
                            {"kind": "cancel", "label": label, "intent": "cancel"}])
    answer = core.answer_gate(store.cache_dir, qid, "2")
    assert answer["status"] == "ROUTED"
    assert current(core, store) == ("Declined" if declared else "Engine.execute-report")


def test_input_accepts_the_humans_own_words(soulrun, agent):
    graph = {"Ask": {"next": ["Save"]}, **TAIL}
    graph["Save"] = {"next": ["Declined"]}
    functions = {"Ask": {"step1": "sys.io.input('What should change?') -> request", "step2": "Return the exact request.",
                         "output_mapping": "request"}, **WORK}
    core, store = start(soulrun, agent, graph, functions, ["Ask", "Save"])
    qid = ask(core, store, [{"kind": "execute", "label": "Describe", "intent": "describe"},
                            {"kind": "cancel", "label": "Cancel", "intent": "cancel"}],
              question="What should change?")
    assert core.answer_gate(store.cache_dir, qid, TEXT)["status"] == "ANSWERED"
    answer = core.serve(store.cache_dir)["input_authority"]["gate_answer"]
    assert answer["answer_text_original"] == TEXT and answer["resolution_kind"] == "free_text"
    assert answer["chosen_intent"] is None
    assert core.serve(store.cache_dir)["input_authority"]["node_local_bindings"]["request"] == TEXT
    assert complete(core, store, output=TEXT)["status"] == "COMMITTED"
    assert current(core, store) == "Save"
    assert core.answer_gate(store.cache_dir, qid, TEXT)["status"] == "REJECTED"


def test_confirm_still_rejects_words_that_match_no_option(soulrun, agent):
    graph = {"Ask": {"next": ["Save"], "error": "Declined"}, **TAIL}
    core, store = start(soulrun, agent, graph, {"Ask": CONFIRM, **WORK}, ["Ask", "Save"])
    qid = ask(core, store, [{"kind": "execute", "label": "Save it", "intent": "save"},
                            {"kind": "cancel", "label": "Cancel", "intent": "cancel"}])
    assert core.answer_gate(store.cache_dir, qid, "looks fine to me")["reason"] == "INVALID_ANSWER"


def test_typed_answer_then_a_second_question_in_the_same_node(soulrun, agent):
    graph = {"Ask": {"next": ["Save"]}, "Save": {"next": ["End"]}, "End": {}}
    functions = {"Ask": {"step1": "sys.io.input('Which text?') -> text", "step2": "Compare.",
                         "step3": "sys.io.confirm('Save it?')"}, "Save": WORK["Save"]}
    core, store = start(soulrun, agent, graph, functions, ["Ask", "Save"])
    cache = store.cache_dir

    def open_menu(stop):
        frame = core.serve(cache)
        keys = frame["node_facts"]["step_keys"]
        payload = deepcopy(frame["payload_skeleton"])
        payload.update(status="PARTIAL", output="Waiting.", user_summary="Waiting.",
                       steps={"done": keys[:stop], "remaining": keys[stop:], "not_applicable": []},
                       gate={"question": frame["gate"]["prompt_text"], "closing": "Choose.", "recommendation": "go",
                             "explanation": "Local only.", "advice": "Read first.",
                             "options": [{"kind": "execute", "label": "Go", "intent": "go"},
                                         {"kind": "cancel", "label": "Cancel", "intent": "cancel"}]})
        result = core.commit(cache, "Ask", json.dumps(payload))
        assert result["status"] == "WAITING_USER", result.get("errors")
        core.mark_delivered(cache, result["gate"]["question_id"])
        return result["gate"]["question_id"]

    first = open_menu(0)
    assert core.answer_gate(cache, first, TEXT)["status"] == "ANSWERED"
    second = open_menu(2)
    assert core.answer_gate(cache, second, TEXT)["reason"] == "INVALID_ANSWER"
    assert core.answer_gate(cache, second, "1")["status"] == "ANSWERED"
    assert complete(core, store)["status"] == "COMMITTED"
    assert current(core, store) == "Save"
