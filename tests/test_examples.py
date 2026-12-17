"""The examples work as written. No model is called: the SoulACP session is replaced by a stand-in."""
from __future__ import annotations

import asyncio
import importlib.util
import re
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import ROOT
from helpers import HOST, QUESTION, candidates, commit, gate_payload, index, runs, take_node


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "examples" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class FakeSession:
    def __init__(self, reply: str = "（模拟）模型的回答"):
        self.sent, self.reply = [], reply

    async def query(self, prompt: str, *, user_id=None) -> str:
        self.sent.append((prompt, user_id))
        return self.reply


def test_minimal_host_prints_the_guide_and_runs_a_turn(agent, subprocess_env):
    script = str(ROOT / "examples" / "minimal_host.py")
    guide = subprocess.run([sys.executable, "-B", "-X", "utf8", script], cwd=str(agent), env=subprocess_env, capture_output=True)
    assert guide.returncode == 0 and guide.stdout.decode("utf-8").startswith("SoulRun ")
    message = agent.parent / "message.txt"                 # the human's words from a file, never on the command line
    message.write_text(QUESTION, encoding="utf-8")
    turn = subprocess.run([sys.executable, "-B", "-X", "utf8", script, str(message)], cwd=str(agent), env=subprocess_env, capture_output=True)
    assert turn.returncode == 0 and "kind=program entry_mode=fresh" in turn.stdout.decode("utf-8")
    assert (agent / ".soulrun_cache" / ".execution_cache" / "1" / "_delivery.json").is_file()
    piped = subprocess.run([sys.executable, "-B", "-X", "utf8", script, "-"], cwd=str(agent), env=subprocess_env, capture_output=True,
                           input=QUESTION.encode("utf-8"))
    assert piped.returncode == 0 and "kind=program" in piped.stdout.decode("utf-8")


def test_the_program_door_sends_instructions_plus_the_humans_words_and_records_the_turn(soulrun, agent):
    example = _load("soulacp_host")
    session = FakeSession()
    turn = asyncio.run(example.one_turn(session, QUESTION, conversation="conv-1", model="codex-acp/gpt-5.6"))
    (prompt, user_id), = session.sent
    assert user_id == "conv-1" and turn.ctx.session_id == "conv-1"          # one id for both layers
    assert prompt == turn.ctx.system_prompt + "\n\n" + turn.ctx.text + "\n\n" + QUESTION
    assert turn.ctx.system_prompt.startswith("ASSERT") and turn.ctx.text.startswith("[EXECUTION CONTEXT]")
    assert turn.reply == session.reply and turn.run_state == "RUNNING" and turn.needs_human is False
    assert (agent / ".soulrun_cache" / ".execution_cache" / "1" / "_delivery.json").is_file()


def test_the_program_door_tells_the_engine_its_model_starts_no_sub_agents_whatever_the_provider(soulrun, agent,
                                                                                               monkeypatch, capsys):
    """The example reports none of the sub-agent events a host must report through soulrun.host's sub-agent doors, so
    it never tells the engine its model can start sub-agents - not with --provider claude either."""
    example = _load("soulacp_host")

    class ManagedSession(FakeSession):          # SoulACP's session, as _main opens it
        def __init__(self, *, provider, model):
            super().__init__()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *error):
            return False
    monkeypatch.setitem(sys.modules, "soulacp", SimpleNamespace(ManagedSession=ManagedSession))
    message = agent.parent / "message.txt"
    message.write_text(QUESTION, encoding="utf-8")
    for provider in ("claude", "codex"):
        arguments = SimpleNamespace(message_file=str(message), provider=provider, model="claude-acp/sonnet",
                                    conversation=f"sub-agents-{provider}")
        assert asyncio.run(example._main(arguments)) == 0
        assert capsys.readouterr().out == FakeSession().reply + "\n"
    turn = asyncio.run(example.one_turn(FakeSession(), QUESTION, conversation="sub-agents-direct"))
    folder = agent / ".soulrun_cache"
    assert runs(folder) == [1, 2, 3] and Path(turn.ctx.cache_dir).name == "3"
    assert [index(folder / ".execution_cache" / str(run))["host"]["host_tools"] for run in runs(folder)] == \
        [{"agent": False}] * 3


def test_the_program_door_does_not_ask_the_model_when_soulrun_has_a_question(soulrun, agent):
    example = _load("soulacp_host")
    session = FakeSession()
    turn = asyncio.run(example.one_turn(session, QUESTION, conversation="conv-2", aiap="no_such_program"))
    assert session.sent == [] and turn.needs_human is True and turn.reply is None and "找不到" in turn.shown


def test_the_program_door_takes_the_answer_to_a_gate_into_the_same_run(soulrun, agent):
    """The human's "1" after a gate goes to the run that asked, which runs on (the gate itself being shown and the run
    waiting for the human is the GateModel test below)."""
    example = _load("soulacp_host")
    ctx = soulrun(user_message=QUESTION, session_id="conv-3", aiap="demo_aiap", aisp="demo_aisp", **HOST)
    commit(soulrun, ctx, gate_payload(take_node(soulrun, ctx), ["demo_aiap", "demo_aisp"], "demo_aiap"))
    turn = asyncio.run(example.one_turn(FakeSession("好的，用第一个。"), "1", conversation="conv-3"))
    assert turn.ctx.cache_dir == ctx.cache_dir and turn.ctx.entry_mode == "resume"
    assert turn.run_state == "RUNNING" and turn.needs_human is False


class GateModel:
    """Acts as a model does on the first turn of a two-program request: takes the node, commits the gate, and writes
    what the engine tells it to write - the references, never the text."""
    def __init__(self, soulrun):
        self.soulrun = soulrun

    async def query(self, prompt: str, *, user_id=None) -> str:
        run = SimpleNamespace(cache_dir=re.search(r"^cache_dir: (.+)$", prompt, re.M).group(1).strip())
        reply = commit(self.soulrun, run, gate_payload(take_node(self.soulrun, run), ["demo_aiap", "demo_aisp"], "demo_aiap"))
        return f"{reply['public_block_ref']}\n{reply['gate']['public_prompt_ref']}"


class RefModel:
    """Acts as a model does on a text-only turn: its whole reply is the reference line the instructions name."""
    async def query(self, prompt: str, *, user_id=None) -> str:
        return re.search(r"⟦engine:[^⟧]+⟧", prompt).group(0)


@pytest.mark.parametrize("message", ["", " \t\n"])
@pytest.mark.parametrize("name", ["minimal_host", "soulacp_host"])
def test_blank_input_only_shows_the_guide(name, message, agent, monkeypatch, capsys):
    example = _load(name)
    if name == "minimal_host":
        monkeypatch.setattr(example, "send", lambda _: pytest.fail("unexpected model call"))
        ctx = example.one_turn(message, session_id="blank")
    else:
        session = FakeSession()
        turn = asyncio.run(example.one_turn(session, message, conversation="blank"))
        assert not session.sent and not turn.needs_human and turn.reply is None and turn.run_state is None
        ctx = turn.ctx
    assert ctx.kind == "guide" and ctx.cache_dir is None
    assert capsys.readouterr().out == ctx.text + "\n"


def test_blank_message_file_does_not_start_soulacp(agent, monkeypatch, capsys):
    example = _load("soulacp_host")
    monkeypatch.setitem(sys.modules, "soulacp", None)
    message = agent.parent / "empty.txt"
    message.write_text(" \n", encoding="utf-8")
    assert asyncio.run(example._main(SimpleNamespace(message_file=str(message)))) == 0
    assert capsys.readouterr().out == example.soulrun().text + "\n"


@pytest.mark.parametrize("name", ["minimal_host", "soulacp_host"])
@pytest.mark.parametrize("outcome", ["shown", "broken_pipe", "unresolved"])
def test_menu_delivery_requires_successful_output(name, outcome, soulrun, agent, monkeypatch):
    from soulrun import host
    example = _load(name)
    ctx = soulrun(user_message=QUESTION, session_id="display", **HOST)
    assert host.open_restart_question(ctx.cache_dir, instance_started_at="2999-01-01T00:00:00Z")["status"] == "OPENED"
    question = host.open_question(ctx.cache_dir)
    assert question["delivered"] is False
    events = []
    after_turn = host.after_turn

    def display(text, *, flush=False):
        if not events:
            current = host.open_question(ctx.cache_dir)
            assert current["delivered"] is False and current["text"].strip() in text
            assert flush and "⟦engine:" not in text
            events.append("display")
            if outcome == "broken_pipe":
                raise BrokenPipeError
        else:
            assert text.startswith("-- the run is waiting")

    def record(cache_dir, reply, **kwargs):
        assert "⟦engine:" in reply and kwargs["response_persisted"] is False
        events.append("record")
        return after_turn(cache_dir, reply, **kwargs)

    monkeypatch.setattr(example, "print", display, raising=False)
    monkeypatch.setattr(host, "after_turn", record)

    def run():
        if name == "minimal_host":
            monkeypatch.setattr(example, "send", lambda prompt: asyncio.run(RefModel().query(prompt)))
            example.one_turn("你好", session_id="display")
        else:
            asyncio.run(example.one_turn(RefModel(), "你好", conversation="display"))

    if outcome == "unresolved":
        monkeypatch.setattr(host, "expand_refs", lambda text, **kwargs: text)
        with pytest.raises(RuntimeError, match="Unresolved engine reference"):
            run()
        assert events == []
    elif outcome == "broken_pipe":
        with pytest.raises(BrokenPipeError):
            run()
        assert events == ["display"]
    else:
        run()
        assert events == ["display", "record"]
    assert host.open_question(ctx.cache_dir)["delivered"] is (outcome == "shown")


def test_the_program_door_shows_the_gate_as_text_not_as_references(soulrun, agent):
    example = _load("soulacp_host")
    turn = asyncio.run(example.one_turn(GateModel(soulrun), QUESTION, conversation="conv-4", aiap="demo_aiap", aisp="demo_aisp"))
    assert turn.reply.startswith("⟦engine:") and "⟦engine:" not in turn.shown
    menu = next((Path(turn.ctx.cache_dir) / "_public").glob("menu.*.txt")).read_text(encoding="utf-8").strip()
    assert menu in turn.shown and turn.needs_human is True and turn.run_state == "WAITING_USER"


def test_the_program_door_takes_a_text_only_turn_to_the_model_and_the_answer_is_then_taken(soulrun, agent):
    from soulrun import host
    example = _load("soulacp_host")
    ctx = soulrun(user_message=QUESTION, session_id="conv-5", **HOST)
    assert host.open_restart_question(ctx.cache_dir, instance_started_at="2999-01-01T00:00:00Z")["status"] == "OPENED"
    turn = asyncio.run(example.one_turn(RefModel(), "你好", conversation="conv-5"))
    assert turn.ctx.kind == "text_only" and turn.ctx.doubt is None          # an engine instruction, not a doubt
    question = host.open_question(ctx.cache_dir)
    assert turn.needs_human is True and question["delivered"] is True and question["text"].strip() in turn.shown
    answered = soulrun(user_message="1", session_id="conv-5", **HOST)
    assert answered.entry_mode != "stopped_question"


def test_two_calls_at_once_do_not_mix_their_candidates(soulrun, agent):
    """The in-memory hand-over of candidates is serialised: concurrent calls each get their own list."""
    results, errors = {}, []

    def call(name: str, **kwargs):
        try:
            results[name] = candidates(soulrun(user_message=QUESTION, session_id=name, **kwargs, **HOST))
        except Exception as error:      # pragma: no cover - reported below
            errors.append(error)

    threads = [threading.Thread(target=call, args=(f"thread-{i}",), kwargs=kwargs)
               for i, kwargs in enumerate([dict(aiap="demo_aiap"), dict(aisp="demo_aisp"), dict(), dict(aiap="other_aiap")] * 3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors
    expected = [["demo_aiap"], ["demo_aisp"], ["demo_aiap", "demo_aisp", "other_aiap"], ["other_aiap"]] * 3
    assert [results[f"thread-{i}"] for i in range(12)] == expected


@pytest.mark.parametrize("case", ["shown", "wrong_id", "wrong_ref", "partial", "flush_error", "changed",
                                  "unconfirmed", "control", "redirected", "already_shown", "another_run"])
def test_bound_terminal_menu(soulrun, agent, case):
    from io import StringIO

    from test_same_node_gate_sources import proposal
    from test_scoped_assertions import start

    example = _load("minimal_host")
    ctx, core = start(soulrun, agent, {"main": "graph TD\n    Ask[Ask] --> End((End))"},
                      {"Ask": {"step1": "sys.io.confirm('Continue?')", "step2": "Report."}}, ["Ask"])
    path = Path(ctx.cache_dir)
    r = commit(soulrun, ctx, proposal(core.serve(path), 0, "Continue?", "accept"), "Ask")
    q = r["gate"]["question_id"]
    store = core.RunStore(path)
    ref = r["gate"]["public_prompt_ref"]
    menu = (store.public_dir / f"menu.{q}.txt").read_text(encoding="utf-8")
    preview = ["Synthetic preview" + ("\x1b[2J" if case == "control" else "")]
    order = []

    class Screen(StringIO):
        def isatty(self):
            return case != "redirected"

        def write(self, value):
            order.append("write")
            return super().write(value[:-1] if case == "partial" else value)

        def flush(self):
            order.append("flush")
            if case == "flush_error":
                raise BrokenPipeError

    screen = Screen()

    def observed(page):
        assert order == ["write", "flush"] and page == screen.getvalue()
        assert not store.read_json(store.gate_path(q))["delivered_at"]
        order.append("seen")
        if case == "changed":
            preview[0] += "!"
        return case != "unconfirmed"

    def show():
        return example.show_bound_menu(path, q + "0" if case == "wrong_id" else q,
                                       ref + "x" if case == "wrong_ref" else ref,
                                       lambda: preview[0], stream=screen, confirmed=observed)

    if case == "another_run":
        ref = ref.replace(f":{path.name}/", ":999/")
    if case in {"shown", "already_shown"}:
        show()
        assert order == ["write", "flush", "seen"]
        assert screen.getvalue() == preview[0] + "\n\n" + menu
        assert store.read_json(store.gate_path(q))["delivered_at"]
        if case == "already_shown":
            with pytest.raises(RuntimeError):
                show()
            assert order == ["write", "flush", "seen"]
    else:
        with pytest.raises((RuntimeError, OSError)):
            show()
        assert not store.read_json(store.gate_path(q))["delivered_at"]
        if case in {"control", "wrong_id", "wrong_ref", "redirected", "another_run"}:
            assert not order
    assert not store.read_json(store.gate_path(q)).get("answered_at")
    assert not any(e["kind"] == "gate_answer" for e in core._read_ledger(store))
