"""Keep authored duplicate rows distinct without settling an ambiguous answer."""

from copy import deepcopy
import json
from pathlib import Path

import pytest

from conftest import AIAP_DOC, write_json
from helpers import HOST, QUESTION, route_payload
from soulrun import SoulRunError, host
from test_confirmation_no_interface_and_empty import REFUSE, Timer, state_receipt


PROMPT = "Which original row do you mean?"
LABEL = "Same display"
OPTIONS = [
    {"intent": "first_row", "kind": "execute", "label": LABEL},
    {"intent": "second_row", "kind": "execute", "label": LABEL},
    REFUSE,
]


@pytest.fixture
def open_menu(soulrun, agent, tmp_path):
    owner = None

    def start(*, timed=False, legacy=False, changed=False, retry=False, ordered_ingress=False):
        nonlocal owner
        pkg = agent / "aiap/demo_aiap"
        doc = deepcopy(AIAP_DOC)
        doc[0]["content"].update(protocol="AIAP V1.0.0" if legacy else "AISOP V1.0.0", flow_format="jsonflow")
        timeout = ", timeout=0.25" if timed else ""
        ask = {
            "step1": f"sys.io.confirm('{PROMPT}', options=['{LABEL}','{LABEL}']{timeout}) -> selected",
            "on_error": {"confirm_rejected": "Report"},
        }
        if retry:
            ask["retry_policy"] = {"max_attempts": 2}
        graph = {"Ask": {"next": ["Protected"]}, "Protected": {"next": ["End"]},
                 "Report": {"next": ["End"]}, "End": {}}
        doc[1]["content"].update(
            instruction="RUN aisop.main", aisop={"main": graph},
            functions={"Ask": ask, "Protected": {"step1": "sys.io.print('Success must stay absent.')"},
                       "Report": {"step1": "sys.io.print('Only the synthetic refusal was observed.')"}},
        )
        write_json(pkg / "main.aisop.json", doc)
        run = soulrun(user_message=QUESTION, aiap=pkg, session_id="repeated-native-menu",
                      channel="cli", soulrun_cache_dir=tmp_path / "cache", **HOST)
        cache = Path(run.cache_dir)
        core = host.engine("lib.engine_core")
        store = core.RunStore(cache)
        clock = [1_000_000_000]
        timers = []

        def new_timer(_delay, callback):
            timer = Timer()
            timer.callback = callback
            timers.append(timer)
            return timer

        if timed:
            owner = host.bind_timed_confirmation(run, clock_ns=lambda: clock[0], timer_factory=new_timer,
                                                   ordered_ingress=ordered_ingress)

        def serve():
            return owner.serve() if owner else core.serve(cache)

        def commit(node, proposal):
            return owner.commit(node, proposal) if owner else core.commit(cache, node, json.dumps(proposal))

        assert commit("Router.match", route_payload(serve(), "demo_aiap"))["status"] == "COMMITTED"
        plan = serve()["payload_skeleton"]
        plan.update(output="Ask > Protected", outer_nodes_in_path=["Ask", "Protected"],
                    user_summary="Plan the original native menu.")
        assert commit("Router.cache-setup", plan)["status"] == "COMMITTED"
        proposal = serve()["payload_skeleton"]
        options = deepcopy(OPTIONS)
        if changed:
            options[1]["label"] = "A different row"
        proposal.update(
            status="PARTIAL", output="Present the original menu.", user_summary="Wait for a permitted answer.",
            steps={"done": [], "not_applicable": [], "remaining": ["step1"]},
            gate={"question": PROMPT, "options": options, "closing": "Choose by number.",
                  "recommendation": "first_row", "advice": "Read the original actions.",
                  "explanation": "This fixture has no external operation."},
        )
        return core, store, owner, clock, timers, commit("Ask", proposal)

    yield start
    if owner:
        owner.close()


@pytest.mark.parametrize("timed", [False, True], ids=["untimed", "timed"])
def test_numbered_duplicates_and_actual_refusal(open_menu, timed):
    core, store, owner, _clock, timers, opened = open_menu(timed=timed)
    assert opened["status"] == "WAITING_USER"
    qid = opened["gate"]["question_id"]
    gate = store.read_json(store.gate_path(qid))
    assert gate["options"] == OPTIONS
    assert opened["gate"]["public_prompt"].count(LABEL) >= 2
    # Resolve row positions without answering either business option.
    assert [core._match_option(gate["options"], str(number), unique_text=True)["intent"]
            for number in (1, 2, 3)] == ["first_row", "second_row", "cancel"]

    def answer(text):
        return owner.answer_gate(qid, text) if owner else core.answer_gate(store.cache_dir, qid, text, by="host")

    ready = owner.mark_confirmation_ready(qid) if owner else core.mark_confirmation_ready(store.cache_dir, qid)
    assert ready["status"] == "DELIVERED"
    ambiguous = answer(LABEL)
    assert ambiguous["reason"] == "INVALID_ANSWER" and ambiguous["question_id"] == qid
    assert not store.read_json(store.gate_path(qid))["answered_at"]
    assert not any(event["kind"] == "gate_answer" for event in core._read_ledger(store))
    result = answer("3")
    if timed:
        assert result["status"] == "REJECTED_BY_USER" and not timers[0].active
    else:
        assert result["status"] == "ROUTED" and result["next"]["node"] == "Report"
    state_receipt(store)
    ledger = core._read_ledger(store)
    assert not core.ledger_errors(ledger)
    assert [(e["question_id"], e["chosen_intent"]) for e in ledger if e["kind"] == "gate_answer"] == [(qid, "cancel")]


@pytest.mark.parametrize("timed", [False, True], ids=["untimed", "timed"])
@pytest.mark.parametrize("legacy", [False, True], ids=["substituted-aisop", "legacy-aiap"])
def test_changed_menu_or_legacy_duplicate_never_opens(open_menu, timed, legacy):
    _core, store, _owner, _clock, timers, result = open_menu(timed=timed, legacy=legacy, changed=not legacy)
    expected = "GATE_SHAPE_INVALID" if legacy else "CONFIRM_ARGUMENT_ERROR"
    assert result["status"] == "REJECTED" and result["errors"][0]["code"] == expected
    state = state_receipt(store)
    assert not state["gates"] and not state["tickets"] and not timers


def test_timed_duplicate_retry_preserves_original_menu(open_menu):
    core, store, owner, clock, timers, opened = open_menu(timed=True, retry=True)
    original = opened["gate"]["question_id"]
    ready = owner.mark_confirmation_ready(original)
    clock[0] = int(ready["deadline_ns"])
    timers[0].active = False
    timers[0].callback()
    assert owner.outcome["status"] == "CONFIRM_TIMEOUT"
    assert owner.outcome["confirmation_failure"]["monotonic_ns"] == ready["deadline_ns"]
    old_path = store.gate_path(original)
    old = old_path.read_bytes()
    waiting = owner.serve()
    new = waiting["resume"]["source"]
    assert new != original and waiting["node"]["position"]["visit"] == 2
    record = store.read_json(store.gate_path(new))
    assert record["options"] == OPTIONS and record["confirmation_window"]["start_ns"] is None
    assert record["explanation"] == json.loads(old)["explanation"]
    with pytest.raises(SoulRunError, match="GATE_MISMATCH"):
        owner.answer_gate(original, "3")
    owner.mark_confirmation_ready(new)
    assert owner.answer_gate(new, LABEL)["reason"] == "INVALID_ANSWER"
    assert owner.answer_gate(new, "3")["status"] == "REJECTED_BY_USER"
    assert old_path.read_bytes() == old
    state_receipt(store)
    assert [(e["question_id"], e["chosen_intent"]) for e in core._read_ledger(store)
            if e["kind"] == "gate_answer"] == [(new, "cancel")]



def test_ordered_ingress_ignores_ambiguous_repeated_text_without_closing(open_menu):
    core, store, owner, clock, timers, opened = open_menu(timed=True, ordered_ingress=True)
    question_id = opened["gate"]["question_id"]
    ready = owner.mark_confirmation_ready(question_id)
    clock[0] = int(ready["deadline_ns"]) - 1
    path = store.gate_path(question_id)
    original = path.read_bytes()
    rejected = owner.answer_gate(question_id, LABEL)
    assert rejected["errors"][0]["code"] == "CONFIRM_CHOICE_INVALID"
    assert path.read_bytes() == original
    assert not any(row["kind"] == "gate_answer" for row in core._read_ledger(store))
    refusal = owner.answer_gate(question_id, "3")
    assert refusal["status"] == "REJECTED_BY_USER" and not timers[0].active
    assert [(row["question_id"], row["chosen_intent"])
            for row in core._read_ledger(store) if row["kind"] == "gate_answer"] == [(question_id, "cancel")]
    state_receipt(store)
