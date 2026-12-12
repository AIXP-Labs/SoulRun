"""Pin a wait issued by the interrupted original owner before recovery can resume it."""
from copy import deepcopy
import json
import subprocess
import sys

import pytest

from helpers import index
from soulrun import SoulRunError, host
from test_timed_confirmation_retry import MENU, timed_run as timed_run_fixture

timed_run = timed_run_fixture


class CutAfterPause(BaseException):
    pass


def pause_payload(session):
    frame = session.serve()
    payload = frame["payload_skeleton"]
    return payload | {
        "status": "PARTIAL",
        "gate": deepcopy(MENU),
        "output": "Prepared record.",
        "user_summary": "Confirm the prepared record.",
        "steps": {"done": [], "not_applicable": [], "remaining": ["step1"]},
    }


def cut_first_publication(session, cache, payload, monkeypatch, *, through_owner=True):
    core = host.engine("lib.engine_core")
    original = core.RunStore.write_public

    def cut(store, name, body):
        if store.cache_dir == cache and name.startswith("menu."):
            raise CutAfterPause()
        return original(store, name, body)

    with monkeypatch.context() as patch:
        patch.setattr(core.RunStore, "write_public", cut)
        with pytest.raises(CutAfterPause):
            if through_owner:
                session.commit("Confirm", payload)
            else:
                session._call(core.commit, "Confirm", json.dumps(payload))
    question = index(cache)["gate"]["question_id"]
    assert not (cache / "_public" / f"menu.{question}.txt").exists()
    return question


def raw_pause(cache, question):
    core = host.engine("lib.engine_core")
    store = core.RunStore(cache)
    gate_path = store.gate_path(question)
    record = store.read_json(gate_path)
    state = store.read_index()
    entry = core._catalog_entry(state, record["node"])
    paths = [store.index_path, store.evidence_path, gate_path]
    if record.get("confirmation_window") is not None:
        paths.append(core._cache_path_for(store, state, entry, record["visit"]))
    return [path.read_bytes() for path in paths]


def test_original_live_owner_recovers_its_interrupted_first_publication(timed_run, monkeypatch, subprocess_env):
    session, cache, _, timers = timed_run()
    question = cut_first_publication(session, cache, pause_payload(session), monkeypatch)
    before = raw_pause(cache, question)
    child = '''
from soulrun import Ctx, SoulRunError, host
import sys
try:
    host.bind_timed_confirmation(Ctx(kind="program", text="", cache_dir=sys.argv[1]))
except SoulRunError as exc:
    assert exc.code == "CONFIRM_FRESH_RUN_REQUIRED", exc.code
    print(exc.code)
else:
    raise AssertionError("A fresh process adopted an existing wait")
'''
    rejected = subprocess.run([sys.executable, "-c", child, str(cache)], check=True, capture_output=True, text=True, env=subprocess_env)
    assert rejected.stdout.strip() == "CONFIRM_FRESH_RUN_REQUIRED"
    assert raw_pause(cache, question) == before
    core = host.engine("lib.engine_core")
    unshown = session._call(core.answer_gate, question, "2", by="host")
    assert unshown["status"] == "WAITING_USER" and unshown["answer_valid"] is False
    assert raw_pause(cache, question) == before

    shown = session.serve()
    assert shown["resume"] == {"kind": "waiting_user", "source": question}
    assert raw_pause(cache, question) == before and not timers
    assert session.mark_confirmation_ready(question)["status"] == "DELIVERED"
    assert len(timers) == 1
    answer = session.answer_gate(question, "2")
    assert answer["status"] == "REJECTED_BY_USER" and answer["run_state"] == "ABANDONED"
    ledger = json.loads((cache / "_evidence.json").read_bytes())
    actions = [event for event in ledger if event.get("question_id") == question]
    assert [event["kind"] for event in actions] == ["pause", "gate_answer"]
    assert actions[-1]["chosen_intent"] == "cancel"
    before = raw_pause(cache, question)
    with pytest.raises(SoulRunError, match="GATE_MISMATCH"):
        session.answer_gate(question, "2")
    assert raw_pause(cache, question) == before


def test_failed_commit_cannot_claim_an_already_open_wait(timed_run, monkeypatch):
    session, cache, _, timers = timed_run()
    payload = pause_payload(session)
    question = cut_first_publication(session, cache, payload, monkeypatch, through_owner=False)
    original = session._call
    core = host.engine("lib.engine_core")

    def fail(operation, *args, **kwargs):
        if operation is core.commit:
            raise CutAfterPause()
        return original(operation, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(session, "_call", fail)
        with pytest.raises(CutAfterPause):
            session.commit("Confirm", payload)

    shown = session.serve()
    assert shown["resume"]["source"] == question
    assert session.question_id is None and not timers
    before = raw_pause(cache, question)
    with pytest.raises(SoulRunError, match="CONFIRM_CLOCK_CAPABILITY_ERROR"):
        session.mark_confirmation_ready(question)
    assert raw_pause(cache, question) == before


def test_failed_commit_cannot_adopt_existing_integrity_stop(timed_run, agent, monkeypatch):
    session, cache, _, timers = timed_run()
    payload = pause_payload(session)
    source = agent / "aiap/demo_aiap/main.aisop.json"
    original = source.read_bytes()
    source.write_bytes(original + b"\n")
    try:
        session.serve()
        state = index(cache)
        question = state["gate"]["question_id"]
        assert state["run_state"] == "WAITING_USER"
        assert json.loads((cache / f"_gate.{question}.json").read_bytes())["program_drift"]
        session.serve()
        previous = raw_pause(cache, question)
        original_call = session._call
        core = host.engine("lib.engine_core")

        def fail(operation, *args, **kwargs):
            if operation is core.commit:
                raise CutAfterPause()
            return original_call(operation, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(session, "_call", fail)
            with pytest.raises(CutAfterPause):
                session.commit("Confirm", payload)

        session.serve()
        assert session.question_id is None and not timers
        assert index(cache)["gate"]["question_id"] == question
        assert raw_pause(cache, question) == previous
    finally:
        source.write_bytes(original)


@pytest.mark.parametrize("phase", ["before_commit", "before_republished_serve"])
def test_native_stop_fences_recovery_on_the_original_run_lock(timed_run, monkeypatch, phase):
    session, cache, _, timers = timed_run()
    payload = pause_payload(session)
    if phase == "before_commit":
        stopped = host.stop(cache, "host-stop-before-commit")
        assert stopped["action"] == "STOPPED" and index(cache)["run_state"] == "RUNNING"
    question = cut_first_publication(session, cache, payload, monkeypatch)
    if phase == "before_commit":
        assert session._interrupted_wait is None
    else:
        assert session._interrupted_wait is not None
        stopped = host.stop(cache, "host-stop-before-adoption")
        assert stopped["action"] == "STOPPED"
    before = raw_pause(cache, question)
    session.serve()
    assert session.question_id is None and not timers
    assert raw_pause(cache, question) == before
    with pytest.raises(SoulRunError, match="CONFIRM_CLOCK_CAPABILITY_ERROR"):
        session.mark_confirmation_ready(question)
    assert raw_pause(cache, question) == before
