"""Two declared questions in one function: an engine pause before the first one must not block the run."""
from copy import deepcopy
import json

from test_refusal_and_typed_input import WORK, start

TWO = {"step1": "sys.io.input('First?') -> text", "step2": "Compare.", "step3": "sys.io.confirm('Second?')"}
GRAPH = {"Ask": {"next": ["Save"]}, "Save": {"next": ["End"]}, "End": {}}


def test_a_program_change_recheck_is_not_an_answer_to_the_first_question(soulrun, agent):
    core, store = start(soulrun, agent, deepcopy(GRAPH), {"Ask": TWO, "Save": WORK["Save"]}, ["Ask", "Save"])
    cache = store.cache_dir
    program = agent / "aiap/demo_aiap/main.aisop.json"
    raw = program.read_bytes()
    core.serve(cache)
    program.write_bytes(raw + b" ")
    core.serve(cache)
    program.write_bytes(raw)
    question = store.read_index()["gate"]["question_id"]
    assert store.read_json(store.gate_path(question)).get("program_drift")
    core.mark_delivered(cache, question)
    core.answer_gate(cache, question, "1")
    frame = core.serve(cache)
    assert frame["run"]["state"] == "RUNNING" and frame["gate"]["prompt_text"] == "First?"


def test_a_second_reply_after_a_clarification_reaches_the_next_question(soulrun, agent):
    from test_same_node_gate_sources import FIRST, SECOND, open_menu, proposal
    from test_same_node_gate_sources import start as start_two

    core, store = start_two(soulrun, agent, conditional=True)
    cache = store.cache_dir
    question = open_menu(core, store, proposal(core.serve(cache), 0, FIRST, "local"))

    def interpret(text, status):
        answer = core.answer_gate(cache, question, text)
        plan = {"question_id": question, "answer_sha256": answer["answer_sha256"], "choice_intent": "local",
                "selected_items": ["brief"], "rejected_items": [], "ambiguity": {"status": status, "reason": text},
                "instructions": [{"id": "short", "requirement": text, "method": "Short", "nodes": ["After"],
                                  "evidence": [{"start": 0, "end": len(text), "quote": text}]}]}
        return core.interpret_human_reply(cache, json.dumps(plan))["status"]

    assert interpret("maybe something", "needs_human") == "WAITING_USER"
    core.serve(cache)
    core.mark_delivered(cache, question)
    assert interpret("local, keep it brief", "clear") == "INTERPRETATION_ACCEPTED"
    assert core.serve(cache)["gate"]["prompt_text"] == SECOND
