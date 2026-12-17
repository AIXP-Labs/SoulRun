"""Different blocking calls in one occurrence must not share an answer."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys

import pytest

from conftest import AIAP_DOC, write_json
from helpers import QUESTION, route_payload
from soulrun import host

FIRST = "Pick a local value."
SECOND = "Confirm the local comparison?"
THIRD = "Select the local summary."
EMPTY = {"has": False, "items": [], "none_reason": "Local control only.", "not_applicable": []}


def start(soulrun, agent, third=False, *, conditional=False, same_prompt=False, bind=False):
    package = agent / "aiap/demo_aiap"
    program = deepcopy(AIAP_DOC)
    program[0]["content"].update(protocol="AISOP V1.0.0", flow_format="jsonflow")
    graph = {"Ask": {"next": ["After"]}, "After": {"next": ["End"]}, "End": {}}
    calls = {"step1": f"sys.io.input('{FIRST}') -> text",
             "step2": "Compare the two local strings.",
             "step3": f"sys.io.confirm('{SECOND}')"}
    if third:
        calls["step4"] = f"sys.io.select('{THIRD}', ['Short', 'Long'])"
    if same_prompt:
        calls["step3"] = f"sys.io.confirm('{FIRST}')"
    if conditional:
        calls["conditional_reply"] = {
            "version": 1, "nodes": ["After"], "gate_sources": ["sys_io_call"],
            "items": [{"id": "brief", "label": "Brief", "group": "style", "cost": 1, "rejectable": True}],
            "quotas": [{"group": "style", "limit": 1}],
        }
    program[1]["content"].update(instruction="RUN aisop.main", aisop={"main": graph},
                                 functions={"Ask": calls, "After": {"step1": "Report the local result."}})
    write_json(package / "main.aisop.json", program)
    ctx = soulrun(user_message=QUESTION, agent_dir=agent, aiap=package, session_id="local-ordered",
                  channel="cli", model="offline", host_tools={"agent": False}, host_fences=(),
                  soulrun_cache_dir=agent / "cache")
    core = host.engine("lib.engine_core")
    path = Path(ctx.cache_dir)
    store = core.RunStore(path)
    if bind:
        return core, store, ctx
    route = route_payload(core.serve(path), "demo_aiap")
    assert core.commit(path, "Router.match", json.dumps(route))["status"] == "COMMITTED"
    setup = core.serve(path)["payload_skeleton"]
    setup.update(output="Ask > After", outer_nodes_in_path=["Ask", "After"], user_summary="Plan the local comparison.")
    assert core.commit(path, "Router.cache-setup", json.dumps(setup))["status"] == "COMMITTED"
    return core, store


def proposal(frame, step, question, intent):
    keys = frame["node_facts"]["step_keys"]
    p = deepcopy(frame["payload_skeleton"])
    p.update(status="PARTIAL", output="Waiting for local choice.", user_summary="No external action.",
             steps={"done": keys[:step], "remaining": keys[step:], "not_applicable": []},
             gate={"question": question, "closing": "Select one answer.", "recommendation": "cancel",
                   "explanation": "Only the displayed local option is accepted.", "advice": "Cancel to finish.",
                   "options": [{"kind": "execute", "label": intent.title(), "intent": intent},
                               {"kind": "cancel", "label": "Cancel", "intent": "cancel"}]})
    return p


def final(frame):
    p = deepcopy(frame["payload_skeleton"])
    p.pop("gate", None)
    p.update(output="Local only", user_summary="Local comparison finished.", user_message=EMPTY,
             steps={"done": frame["node_facts"]["step_keys"], "remaining": [], "not_applicable": []})
    return p


def submit(core, store, p):
    return core.commit(store.cache_dir, "Ask", json.dumps(p))


def open_menu(core, store, p):
    result = submit(core, store, p)
    assert result["status"] == "WAITING_USER", result.get("errors")
    qid = result["gate"]["question_id"]
    assert core.mark_delivered(store.cache_dir, qid)["status"] == "DELIVERED"
    return qid


def first_answer(core, store):
    frame = core.serve(store.cache_dir)
    assert frame["gate"]["kind"] == "input" and frame["gate"]["prompt_text"] == FIRST
    q1 = open_menu(core, store, proposal(frame, 0, FIRST, "local"))
    assert core.answer_gate(store.cache_dir, q1, "1")["status"] == "ANSWERED"
    return q1, core.serve(store.cache_dir)


def test_first_choice_does_not_finish_the_whole_node(soulrun, agent):
    core, store = start(soulrun, agent)
    q1, resumed = first_answer(core, store)
    before = store.evidence_path.read_bytes(), store.gate_path(q1).read_bytes()
    rejected = submit(core, store, final(resumed))
    assert rejected["status"] == "REJECTED" and rejected["errors"][0]["code"] == "GATE_REQUIRED"
    assert before == (store.evidence_path.read_bytes(), store.gate_path(q1).read_bytes())
    assert not store.read_index()["nodes"].get("After", {}).get("serves")


@pytest.mark.parametrize("position", [0, 1, 3])
def test_unproven_progress_does_not_mint_a_question(soulrun, agent, position):
    core, store = start(soulrun, agent)
    q1, resumed = first_answer(core, store)
    result = submit(core, store, proposal(resumed, position, SECOND, "compare"))
    assert result["status"] == "REJECTED" and result["errors"][0]["code"] == "HUMAN_REPLY_BINDING_INVALID"
    assert len(store.read_index()["tickets"]) == 1
    assert not store.read_json(store.gate_path(q1))["consumed_by_commit"]


def test_cannot_jump_over_the_first_call(soulrun, agent):
    core, store = start(soulrun, agent)
    frame = core.serve(store.cache_dir)
    result = submit(core, store, proposal(frame, 2, SECOND, "compare"))
    assert result["status"] == "REJECTED" and result["errors"][0]["code"] == "HUMAN_REPLY_BINDING_INVALID"
    assert not store.read_index()["tickets"]


@pytest.mark.parametrize("third", [False, True])
def test_ordered_answers_are_consumed_once(soulrun, agent, third):
    core, store = start(soulrun, agent, third)
    path = store.cache_dir
    q1, frame = first_answer(core, store)
    ids = [q1]
    remaining = [(2, SECOND, "confirm", "compare")]
    if third:
        remaining.append((3, THIRD, "select", "short"))
    for position, prompt, kind, intent in remaining:
        assert frame["resume"]["source"] == ids[-1]
        assert frame["gate"]["required"] and frame["gate"]["kind"] == kind
        assert "gate" in frame["payload_skeleton"]
        assert frame["node_facts"]["answered_gate"]["question_id"] == ids[-1]
        assert frame["gate"]["prompt_text"] == prompt
        assert FIRST not in frame["public_plan"] and prompt in frame["public_plan"]
        assert frame["input_authority"]["gate_answer"]["question_id"] == ids[-1]
        qid = open_menu(core, store, proposal(frame, position, prompt, intent))
        assert qid not in ids
        assert store.read_json(store.gate_path(ids[-1]))["consumed_by_commit"]
        record = store.read_json(store.gate_path(qid))
        assert (record["source"], record["kind"], record["prompt_text"]) == ("sys_io_call", kind, prompt)
        assert not record["answered_at"] and not record["consumed_by_commit"]
        waiting = core.serve(path)
        assert waiting["steps"] == [] and waiting["resume"]["source"] == qid
        assert waiting["gate"]["kind"] == kind and waiting["gate"]["prompt_text"] == prompt
        menu = (store.public_dir / f"menu.{qid}.txt").read_bytes()
        assert menu == waiting["gate"]["public_prompt"].encode() and FIRST.encode() not in menu
        old = store.gate_path(ids[-1]).read_bytes()
        assert core.answer_gate(path, ids[-1], "1")["errors"][0]["code"] == "GATE_MISMATCH"
        assert store.gate_path(ids[-1]).read_bytes() == old and store.read_json(store.gate_path(qid)) == record
        assert core.answer_gate(path, qid, "unmatched")["reason"] == "INVALID_ANSWER"
        assert not store.read_json(store.gate_path(qid))["answered_at"]
        assert core.answer_gate(path, qid, "1")["chosen"]["intent"] == intent
        assert core.answer_gate(path, qid, "1")["status"] == "REJECTED"
        ids.append(qid)
        frame = core.serve(path)
    assert not frame["gate"]["required"] and not frame["gate"]["prompt_text"]
    assert "gate" not in frame["payload_skeleton"]
    assert FIRST not in frame["public_plan"] and SECOND not in frame["public_plan"]
    assert submit(core, store, final(frame))["status"] == "COMMITTED"
    assert core.serve(path)["node"]["name"] == "After"
    assert all(store.read_json(store.gate_path(q))["consumed_by_commit"] for q in ids)
    events = core._read_ledger(store)
    assert not core.ledger_errors(events)
    assert [e["question_id"] for e in events if e["kind"] == "gate_answer"] == ids
    assert [e["question_id"] for e in events if e["kind"] == "pause"] == ids
    assert sum(e["kind"] == "commit" and e["node"] == "Ask" for e in events) == 1


def test_resume_second_question_in_fresh_processes(soulrun, agent, subprocess_env):
    core, store = start(soulrun, agent)
    q1, frame = first_answer(core, store)
    path = store.cache_dir
    q2 = open_menu(core, store, proposal(frame, 2, SECOND, "compare"))
    menu = store.public_dir / f"menu.{q2}.txt"
    before = menu.read_bytes(), store.gate_path(q1).read_bytes(), store.evidence_path.read_bytes()

    def fresh(command, *args):
        script = ("import json,sys; from soulrun import host; c=host.engine('lib.engine_core'); "
                  "print(json.dumps(getattr(c, sys.argv[1])(*sys.argv[2:])))")
        return json.loads(subprocess.check_output([sys.executable, "-B", "-c", script, command, str(path), *args],
                                                 env=subprocess_env, timeout=30))

    for _ in range(2):
        restored = fresh("serve")
        assert restored["steps"] == [] and restored["resume"]["source"] == q2
        assert restored["gate"]["kind"] == "confirm" and restored["gate"]["prompt_text"] == SECOND
        assert restored["gate"]["public_prompt"].encode() == before[0]
    assert before == (menu.read_bytes(), store.gate_path(q1).read_bytes(), store.evidence_path.read_bytes())
    assert fresh("answer_gate", q1, "1")["errors"][0]["code"] == "GATE_MISMATCH"
    assert fresh("answer_gate", q2, "1")["chosen"]["intent"] == "compare"
    resumed = fresh("serve")
    assert resumed["resume"]["source"] == q2 and not resumed["gate"]["required"]
    assert fresh("commit", "Ask", json.dumps(final(resumed)))["status"] == "COMMITTED"
    assert fresh("answer_gate", q2, "1")["status"] == "REJECTED"
    assert [e["question_id"] for e in core._read_ledger(store) if e["kind"] == "gate_answer"] == [q1, q2]
    assert store.read_json(store.gate_path(q2))["consumed_by_commit"]


@pytest.mark.parametrize("field", ["kind", "prompt_text", "source", "question", "options"])
def test_changed_wait_is_not_a_new_decision(soulrun, agent, field):
    core, store = start(soulrun, agent)
    q1, frame = first_answer(core, store)
    q2 = open_menu(core, store, proposal(frame, 2, SECOND, "compare"))
    target = store.gate_path(q2)
    changed = store.read_json(target)
    if field == "options":
        changed["options"][0]["intent"] = "other"
    else:
        changed[field] = FIRST if field == "question" else store.read_json(store.gate_path(q1))[field]
        if field == "source":
            changed[field] = "model_request"
    write_json(target, changed)
    before = target.read_bytes(), store.evidence_path.read_bytes(), store.index_path.read_bytes()
    result = core.answer_gate(store.cache_dir, q2, "1")
    assert result["status"] == "REJECTED" and result["errors"][0]["code"] == "HUMAN_REPLY_BINDING_INVALID"
    assert before == (target.read_bytes(), store.evidence_path.read_bytes(), store.index_path.read_bytes())
    with pytest.raises(core.EngineError) as exc:
        core.serve(store.cache_dir)
    assert exc.value.code == "HUMAN_REPLY_BINDING_INVALID"


def test_safety_answer_cannot_replace_a_business_question(soulrun, agent):
    from test_round7_line_f import DOUBT

    core, store = start(soulrun, agent)
    q1, frame = first_answer(core, store)
    wait = proposal(frame, 1, SECOND, "compare")
    wait.pop("gate")
    wait["hsaw_items"] = [deepcopy(DOUBT)]
    safety = open_menu(core, store, wait)
    assert store.read_json(store.gate_path(safety))["source"] == "hsaw_doubt"
    assert core.answer_gate(store.cache_dir, safety, "1")["status"] == "ANSWERED"
    resumed = core.serve(store.cache_dir)
    assert resumed["resume"]["source"] == safety and resumed["gate"]["prompt_text"] == SECOND
    assert submit(core, store, final(resumed))["errors"][0]["code"] == "GATE_REQUIRED"
    q2 = open_menu(core, store, proposal(resumed, 2, SECOND, "compare"))
    assert len({q1, safety, q2}) == 3 and store.read_json(store.gate_path(q2))["kind"] == "confirm"
    cancel = core.answer_gate(store.cache_dir, q2, "2")
    assert cancel["cancelled"] and cancel["next"]["node"] == "Engine.execute-report"
    assert not store.read_index()["nodes"].get("After", {}).get("serves")


def test_changed_previous_pause_blocks_continuation(soulrun, agent):
    core, store = start(soulrun, agent)
    q1, frame = first_answer(core, store)
    record = store.read_json(store.gate_path(q1))
    record["kind"] = "confirm"
    write_json(store.gate_path(q1), record)
    before = store.evidence_path.read_bytes()
    rejected = submit(core, store, proposal(frame, 2, SECOND, "compare"))
    assert rejected["errors"][0]["code"] == "HUMAN_REPLY_BINDING_INVALID"
    assert before == store.evidence_path.read_bytes() and len(store.read_index()["tickets"]) == 1


def test_interrupted_second_menu_publication(soulrun, agent, monkeypatch):
    core, store = start(soulrun, agent)
    q1, frame = first_answer(core, store)
    original = core.RunStore.write_public

    def interrupt(self, name, *args, **kwargs):
        if name.startswith("menu."):
            raise InterruptedError("isolated publication interruption")
        return original(self, name, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(core.RunStore, "write_public", interrupt)
        with pytest.raises(InterruptedError):
            submit(core, store, proposal(frame, 2, SECOND, "compare"))
    q2 = store.read_index()["gate"]["question_id"]
    menu = store.public_dir / f"menu.{q2}.txt"
    assert q1 != q2 and not menu.exists()
    assert core.answer_gate(store.cache_dir, q2, "1")["status"] == "WAITING_USER"
    assert not store.read_json(store.gate_path(q2))["answered_at"]
    restored = core.serve(store.cache_dir)
    assert restored["resume"]["source"] == q2 and restored["gate"]["kind"] == "confirm"
    assert restored["gate"]["prompt_text"] == SECOND and FIRST.encode() not in menu.read_bytes()
    assert len(store.read_index()["tickets"]) == 2 and store.read_json(store.gate_path(q1))["consumed_by_commit"]
    assert core.answer_gate(store.cache_dir, q2, "2")["cancelled"]
    assert [e["question_id"] for e in core._read_ledger(store) if e["kind"] == "pause"] == [q1, q2]


@pytest.mark.parametrize("change", ["missing_pause", "missing_ticket", "different_visit", "unrelated_cache"])
def test_wait_needs_accepted_occurrence(soulrun, agent, change):
    core, store = start(soulrun, agent)
    q1, frame = first_answer(core, store)
    q2 = open_menu(core, store, proposal(frame, 2, SECOND, "compare"))
    events = core._read_ledger(store)
    assert events[-1]["kind"] == "pause" and events[-1]["question_id"] == q2
    if change == "missing_ticket":
        index = store.read_index()
        index["tickets"] = [t for t in index["tickets"] if t["question_id"] != q1]
        write_json(store.index_path, index)
    else:
        if change == "missing_pause":
            events.pop()
        else:
            if change == "different_visit":
                events[-1]["visit"] += 1
            else:
                events[-1]["cache_sha256"] = events[-3]["cache_sha256"]
            events[-1].pop("entry_hash")
            events[-1]["entry_hash"] = core._canonical_digest(events[-1])
        assert not core.ledger_errors(events)
        write_json(store.evidence_path, events)
    originals = (store.index_path, store.evidence_path, store.gate_path(q1), store.gate_path(q2))
    before = [p.read_bytes() for p in originals]
    result = core.answer_gate(store.cache_dir, q2, "1")
    assert result["status"] == "REJECTED" and result["errors"][0]["code"] == "HUMAN_REPLY_BINDING_INVALID"
    assert before == [p.read_bytes() for p in originals]


def test_no_reuse_of_same_prompt_or_previous_menu(soulrun, agent):
    core, store = start(soulrun, agent, same_prompt=True)
    q1, frame = first_answer(core, store)
    assert (frame["gate"]["kind"], frame["gate"]["prompt_text"]) == ("confirm", FIRST)
    repeated = submit(core, store, proposal(frame, 2, FIRST, "local"))
    assert repeated["errors"][0]["code"] == "GATE_ALREADY_ANSWERED"
    q2 = open_menu(core, store, proposal(frame, 2, FIRST, "compare"))
    assert q1 != q2 and core.answer_gate(store.cache_dir, q1, "1")["errors"][0]["code"] == "GATE_MISMATCH"
    assert core.answer_gate(store.cache_dir, q2, "2")["cancelled"]


def test_existing_answer_origin_is_not_relabelled_as_host(soulrun, agent):
    core, store = start(soulrun, agent)
    first = core.serve(store.cache_dir)
    q1 = open_menu(core, store, proposal(first, 0, FIRST, "local"))
    assert core.answer_gate(store.cache_dir, q1, "1", by="cli")["status"] == "ANSWERED"
    frame = core.serve(store.cache_dir)
    assert frame["input_authority"]["gate_answer"]["answered_by"] == "cli"
    assert frame["gate"]["kind"] == "confirm"
    assert submit(core, store, final(frame))["errors"][0]["code"] == "GATE_REQUIRED"


def test_interpreted_choice_cannot_replace_next_call(soulrun, agent):
    core, store = start(soulrun, agent, conditional=True)
    path = store.cache_dir
    q1 = open_menu(core, store, proposal(core.serve(path), 0, FIRST, "local"))
    text = "local, keep it brief"
    reply = core.answer_gate(path, q1, text)
    assert reply["interpretation_required"] and reply["authorization"] == "ORIGINAL_RECORDED_NOT_INTERPRETED"
    plan = {"question_id": q1, "answer_sha256": reply["answer_sha256"], "choice_intent": "local",
            "selected_items": ["brief"], "rejected_items": [], "ambiguity": {"status": "clear", "reason": text},
            "instructions": [{"id": "short", "requirement": text, "method": "Short summary", "nodes": ["After"],
                              "evidence": [{"start": 0, "end": len(text), "quote": text}]}]}
    assert core.interpret_human_reply(path, json.dumps(plan))["status"] == "INTERPRETATION_ACCEPTED"
    frame = core.serve(path)
    assert frame["gate"]["kind"] == "confirm" and frame["resume"]["source"] == q1
    assert submit(core, store, final(frame))["errors"][0]["code"] == "GATE_REQUIRED"
    q2 = open_menu(core, store, proposal(frame, 2, SECOND, "compare"))
    assert core.answer_gate(path, q2, "2")["cancelled"]


def test_extra_question_after_last_call_still_needs_safety_stop(soulrun, agent):
    from test_round7_line_f import DOUBT

    core, store = start(soulrun, agent)
    path = store.cache_dir
    q1, frame = first_answer(core, store)
    q2 = open_menu(core, store, proposal(frame, 2, SECOND, "compare"))
    assert core.answer_gate(path, q2, "1")["status"] == "ANSWERED"
    resumed = core.serve(path)
    extra = proposal(resumed, 3, "One more?", "extra")
    assert submit(core, store, extra)["errors"][0]["code"] == "HSAW_ITEM_REQUIRED"
    assert len(store.read_index()["tickets"]) == 2
    extra.pop("gate")
    extra["hsaw_items"] = [deepcopy(DOUBT)]
    safety = open_menu(core, store, extra)
    assert safety not in {q1, q2} and store.read_json(store.gate_path(safety))["source"] == "hsaw_doubt"
    assert core.answer_gate(path, safety, "1")["status"] == "ANSWERED"
    resumed = core.serve(path)
    assert not resumed["gate"]["required"] and resumed["resume"]["source"] == safety
    assert submit(core, store, final(resumed))["status"] == "COMMITTED"


def test_cannot_reopen_first_menu_as_third_question(soulrun, agent):
    core, store = start(soulrun, agent, third=True)
    q1, frame = first_answer(core, store)
    q2 = open_menu(core, store, proposal(frame, 2, SECOND, "compare"))
    assert core.answer_gate(store.cache_dir, q2, "1")["status"] == "ANSWERED"
    third = core.serve(store.cache_dir)
    assert third["gate"]["prompt_text"] == THIRD
    result = submit(core, store, proposal(third, 3, FIRST, "local"))
    assert result["status"] == "REJECTED" and result["errors"][0]["code"] == "GATE_ALREADY_ANSWERED"
    assert [t["question_id"] for t in store.read_index()["tickets"]] == [q1, q2]
    assert not store.read_json(store.gate_path(q2))["consumed_by_commit"]
    q3 = open_menu(core, store, proposal(third, 3, THIRD, "short"))
    assert core.answer_gate(store.cache_dir, q3, "2")["cancelled"]


@pytest.mark.parametrize("changed", [False, True])
def test_second_pause_before_index_replacement(soulrun, agent, monkeypatch, changed):
    core, store = start(soulrun, agent)
    path = store.cache_dir
    q1, frame = first_answer(core, store)
    text = json.dumps(proposal(frame, 2, SECOND, "compare"))
    original = core._write_index
    before = store.index_path.read_bytes()

    def interrupt(target, index):
        if target.cache_dir == path and index["run_state"] == "WAITING_USER":
            raise OSError("Interrupted before second pause index replacement")
        return original(target, index)

    observation = host.engine("lib.write_observation")
    with monkeypatch.context() as cut:
        cut.setattr(core, "_write_index", interrupt)
        with observation.suboperation("node_commit", path):
            observation.bind_request(node="Ask", agent_ticket=None, interpretation=False, payload_text=text)
            with pytest.raises(OSError, match="before second pause"):
                core.commit(path, "Ask", text)
    assert store.index_path.read_bytes() == before
    index = store.read_index()
    cache = core._cache_path_for(store, index, core._catalog_entry(index, "Ask"), 1)
    q2 = store.read_json(cache)["continuations"][-1]["machine"]["paused_gate"]
    assert q1 != q2 and not store.read_json(store.gate_path(q2))["answered_at"]
    ledger = store.evidence_path.read_bytes()
    monkeypatch.setenv("SOULBOT_RESUME_INTERRUPTED_RUNS", "1")
    monkeypatch.setattr(core, "commit", lambda *a, **kw: pytest.fail("Recovery must not resubmit business work"))
    if changed:
        cache.write_bytes(cache.read_bytes() + b" ")
        with pytest.raises(core.EngineError) as exc:
            core.serve(path)
        assert exc.value.code == "ENGINE_ORPHAN_WRITE_SET_UNPROVEN"
        assert store.index_path.read_bytes() == before and store.evidence_path.read_bytes() == ledger
        return
    recovered = core.serve(path)
    assert recovered["resume"]["source"] == q2
    assert recovered["gate"]["kind"] == "confirm" and recovered["gate"]["prompt_text"] == SECOND
    assert store.evidence_path.read_bytes() == ledger
    assert [t["question_id"] for t in store.read_index()["tickets"]] == [q1, q2]
    assert core.answer_gate(path, q1, "1")["errors"][0]["code"] == "GATE_MISMATCH"
    assert core.answer_gate(path, q2, "2")["cancelled"]


def test_explicit_owner_close_does_not_reopen_second_wait(soulrun, agent):
    from soulrun import SoulRunError

    core, store, ctx = start(soulrun, agent, bind=True)
    path = store.cache_dir
    owner = host.bind_timed_confirmation(ctx, native_input=True)
    with owner:
        assert owner.commit("Router.match", route_payload(owner.serve(), "demo_aiap"))["status"] == "COMMITTED"
        setup = owner.serve()["payload_skeleton"]
        setup.update(output="Ask > After", outer_nodes_in_path=["Ask", "After"], user_summary="Plan a comparison.")
        assert owner.commit("Router.cache-setup", setup)["status"] == "COMMITTED"
        q1 = owner.commit("Ask", proposal(owner.serve(), 0, FIRST, "local"))["gate"]["question_id"]
        assert owner.mark_delivered(q1)["status"] == "DELIVERED"
        assert owner.answer_gate(q1, "1")["status"] == "ANSWERED"
        q2 = owner.commit("Ask", proposal(owner.serve(), 2, SECOND, "compare"))["gate"]["question_id"]
        assert owner.serve()["gate"]["prompt_text"] == SECOND
    index = store.read_index()
    assert index["run_state"] == "FAILED" and index["run_termination"]["resume_prohibited"]
    assert index["run_termination"]["by"] == "host"
    with pytest.raises(SoulRunError, match="CONFIRM_SESSION_CLOSED"):
        owner.answer_gate(q2, "1")
    assert core.answer_gate(path, q2, "1")["errors"][0]["code"] == "RUN_STATE_FORBIDS_COMMIT"
    assert not store.read_json(store.gate_path(q2))["answered_at"]
    assert not index["nodes"].get("After", {}).get("serves")


def test_cancel_first_never_arms_second(soulrun, agent):
    core, store = start(soulrun, agent)
    path = store.cache_dir
    q1 = open_menu(core, store, proposal(core.serve(path), 0, FIRST, "local"))
    cancel = core.answer_gate(path, q1, "2")
    assert cancel["cancelled"] and cancel["next"]["node"] == "Engine.execute-report"
    assert core.serve(path)["node"]["name"] == "Engine.execute-report"
    assert [t["state"] for t in store.read_index()["tickets"]] == ["RETIRED"]
    assert store.read_json(store.gate_path(q1))["resolution_kind"] == "cancel"
    assert not store.read_index()["nodes"].get("After", {}).get("serves")


def test_cannot_mark_answered_call_inapplicable_to_open_next(soulrun, agent):
    core, store = start(soulrun, agent)
    q1, frame = first_answer(core, store)
    next_pause = proposal(frame, 2, SECOND, "compare")
    next_pause["steps"]["not_applicable"].append(next_pause["steps"]["done"].pop(0))
    before = store.evidence_path.read_bytes(), store.gate_path(q1).read_bytes()
    rejected = submit(core, store, next_pause)
    assert rejected["status"] == "REJECTED" and rejected["errors"][0]["code"] == "HUMAN_REPLY_BINDING_INVALID"
    assert before == (store.evidence_path.read_bytes(), store.gate_path(q1).read_bytes())
