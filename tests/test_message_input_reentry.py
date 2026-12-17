"""A human message re-enters its own displayed input; it cannot answer the next gate."""
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys

import pytest

from soulrun import host
from soulrun.errors import UsageError
from test_literal_input_authority import TEXT, fixture
from test_same_node_gate_sources import final, open_menu, proposal, submit


@pytest.mark.parametrize("flags", [[], ["--json"], ["--no-slim-program"], ["--json", "--inline-program"]])
def test_missing_delivery_is_reported_without_accepting_or_echoing_input(soulrun, agent, subprocess_env, flags):
    core, store, q = fixture(soulrun, agent, delivered=False, second=True)
    menu = (store.public_dir / f"menu.{q}.txt").read_text(encoding="utf-8")
    before = store.gate_path(q).read_bytes()
    private = "private-draft-38"
    command = [sys.executable, "-B", "-m", "soulrun", "--aiap", str(agent / "aiap/demo_aiap"),
               "--session-id", "local-refusal", "--channel", "cli", "--host-tool", "agent=false",
               "--soulrun-cache-dir", str(agent / "cache"), "--user-message-stdin", *flags]

    def send():
        res = subprocess.run(command, env=subprocess_env, cwd=agent, input=private.encode(), capture_output=True)
        assert res.returncode == 0 and not res.stderr
        raw = res.stdout.decode("utf-8")
        if "--json" not in flags:
            return raw
        payload = json.loads(raw)
        assert payload["entry_mode"] == "resume"
        assert "gate_answer" not in payload
        assert Path(payload["full_text_file"]).read_text(encoding="utf-8") == payload["text"]
        return payload["text"]

    for visible in ("", menu.replace(q, "q000-aaaaaaaa")):
        if visible:
            assert q not in visible
            host.after_turn(store.cache_dir, visible)
        printed = send()
        assert_pending(core, store, q)
        assert store.gate_path(q).read_bytes() == before
        head = printed.partition("[EXECUTE ENGINE ENTRY]")[0]
        assert "entry_mode: resume" in head and private not in head
        assert head.count("HUMAN_REPLY_BINDING_INVALID") == 1
        assert "REJECTED" in head and "no delivery receipt" in head
    host.after_turn(store.cache_dir, menu)
    assert store.read_json(store.gate_path(q))["delivered_at"]
    accepted = send().partition("[EXECUTE ENGINE ENTRY]")[0]
    assert "REJECTED" not in accepted and "no delivery receipt" not in accepted
    assert core.serve(store.cache_dir)["input_authority"]["node_local_bindings"] == {"note": private}
    assert [e["question_id"] for e in answers(core, store)] == [q]


def test_missing_delivery_notice_survives_cli_fallback_and_stays_out_of_sdk_blocks(soulrun, agent):
    from soulrun import _render

    core, store, q = fixture(soulrun, agent, delivered=False)
    private = "private-input-38" * 2400
    ctx = resume(soulrun, agent, private)
    assert ctx.program_form == "slim" and ctx.entry_mode == "resume"
    assert ctx.data["gate_answer"]["status"] == "REJECTED"
    original = ctx.text
    printed, saved = _render.for_shell(ctx)
    full = saved.read_text(encoding="utf-8")
    assert _render.size(printed) <= _render.print_cap()
    assert _render.form_shown(ctx, printed) == "entry_path"
    assert printed.count("[REPLY REJECTED]") == full.count("[REPLY REJECTED]") == 1
    assert private in full and "private-input-38" not in printed
    assert "no delivery receipt" in printed and "Do not resubmit automatically" in printed
    assert ctx.text == original and "[REPLY REJECTED]" not in original
    assert_pending(core, store, q)


def test_only_the_current_precise_rejection_can_produce_the_delivery_hint(soulrun, agent):
    from soulrun import _engine, _render

    core, store, q = fixture(soulrun, agent, delivered=False)
    ctx = resume(soulrun, agent)
    reply = _engine.load("lib.gate_reply")
    actual = json.loads((store.cache_dir / "_host_lifecycle.json").read_bytes())["gate_answer"]
    assert reply.context(actual, q)["answer_hint"] == reply.NO_INPUT_HINT
    error, = actual["errors"]
    assert error["message"] == reply.NO_INPUT_RECEIPT
    for change in ({"question_id": "other"}, {"status": "ANSWERED"}, {"run_state": "RUNNING"},
                   {"errors": []}, {"errors": [error, error]}, {"errors": [dict(error, field="other")]},
                   {"errors": [dict(error, code="GATE_MISMATCH")]},
                   {"errors": [dict(error, message=reply.NO_INPUT_RECEIPT + " private-example")]}):
        assert "answer_hint" not in reply.context(dict(actual, **change), q)
    ctx.data["gate_answer"]["answer_hint"] = "private-example"
    shown, _ = _render.for_shell(ctx)
    assert "[REPLY REJECTED]" not in shown and "private-example" not in shown
    assert_pending(core, store, q)


def resume(soulrun, agent, text=TEXT, *, channel="cli", user_id=None, human=True):
    return soulrun(user_message=text, agent_dir=agent, aiap=agent / "aiap/demo_aiap",
                   session_id="local-refusal", channel=channel, user_id=user_id, human_turn=human,
                   model="offline", host_tools={"agent": False}, host_fences=(),
                   soulrun_cache_dir=agent / "cache")


def answers(core, store):
    return [e for e in core._read_ledger(store) if e["kind"] == "gate_answer"]


def assert_pending(core, store, q):
    index = store.read_index()
    assert index["run_state"] == "WAITING_USER" and index["gate"]["question_id"] == q
    assert [t["state"] for t in index["tickets"]] == ["READY"]
    assert not store.read_json(store.gate_path(q)).get("answered_at")
    assert not answers(core, store)


def test_message_file_needs_display_and_does_not_approve_next_step(soulrun, agent, subprocess_env):
    core, store, q = fixture(soulrun, agent, delivered=False, second=True)
    path = store.cache_dir
    original = store.read_index()["trace_id"]

    def turn(filename):
        message = agent / filename
        message.write_bytes(TEXT.encode())
        command = [sys.executable, "-B", "-m", "soulrun", "--aiap", str(agent / "aiap/demo_aiap"),
                   "--session-id", "local-refusal", "--channel", "cli", "--host-tool", "agent=false",
                   "--soulrun-cache-dir", str(agent / "cache"), "--user-message-file", str(message)]
        result = subprocess.run(command, env=subprocess_env, capture_output=True, cwd=agent)
        assert result.returncode == 0, result.stderr
        assert store.read_index()["trace_id"] == original
        assert list((agent / "cache").rglob("_index.json")) == [path / "_index.json"]

    turn("before.txt")
    assert_pending(core, store, q)
    assert not store.read_json(store.gate_path(q))["delivered_at"]
    host.after_turn(path, (store.public_dir / f"menu.{q}.txt").read_text(encoding="utf-8"))
    shown = store.read_json(store.gate_path(q))["delivered_at"]
    assert shown
    turn("after.txt")
    record = store.read_json(store.gate_path(q))
    assert record["delivered_at"] == shown and record["answered_by"] == "host:cli"
    assert record["resolution_kind"] == "free_text" and record["chosen_intent"] is None
    assert record["answer_text_original"] == TEXT
    event, = answers(core, store)
    assert event["answer_sha256"] == sha256(TEXT.encode()).hexdigest()
    frame = core.serve(path)
    assert frame["input_authority"]["node_local_bindings"] == {"note": TEXT}
    assert submit(core, store, final(frame))["errors"][0]["code"] == "GATE_REQUIRED"
    second = open_menu(core, store, proposal(frame, 2, "Apply now?", "apply"))
    unchanged = store.gate_path(second).read_bytes()
    assert core.answer_gate(path, q, TEXT)["errors"][0]["code"] == "GATE_MISMATCH"
    assert store.gate_path(second).read_bytes() == unchanged
    assert core.answer_gate(path, second, TEXT)["reason"] == "INVALID_ANSWER"
    assert core.answer_gate(path, second, "2")["cancelled"]
    assert [e["question_id"] for e in answers(core, store)] == [q, second]


@pytest.mark.parametrize("attempt", ["user", "machine", "channel", "label", "number"])
def test_rejected_input_cannot_reassign_the_owner(soulrun, agent, attempt):
    core, store, q = fixture(soulrun, agent)
    before = store.read_json(store.gate_path(q))
    original = store.read_index()
    if attempt == "label":
        refused = core.answer_gate(store.cache_dir, q, TEXT, by="host:cli")
        assert refused["reason"] == "INVALID_ANSWER"
    elif attempt == "channel":
        resume(soulrun, agent, channel="web")
    elif attempt == "number":
        resume(soulrun, agent, text="99")
    elif attempt == "machine":
        with pytest.raises(UsageError, match="HUMAN_REPLY_REQUIRED"):
            resume(soulrun, agent, user_id="other", human=False)
        assert_pending(core, store, q)
        assert store.read_json(store.gate_path(q)) == before
    else:
        for _ in range(2):
            resume(soulrun, agent, user_id="other")
            assert_pending(core, store, q)
    assert_pending(core, store, q)
    index = store.read_index()
    assert index["tickets"] == original["tickets"]
    # An invalid human reply appends an audit entry; it never edits the displayed question.
    opened, *retries = index["gate"]["history"]
    assert [opened] == original["gate"]["history"]
    assert len(retries) == {"machine": 0, "user": 2}.get(attempt, 1)
    raw = "99" if attempt == "number" else TEXT
    for retry in retries:
        assert retry["question_id"] == q and retry["resolution_kind"] == "invalid_retry"
        before.setdefault("invalid_answers", []).append(
            dict(at=retry["answered_at"], text=raw.strip(), text_original=raw)
        )
    assert store.gate_path(q).read_bytes() == core.dumps(before).encode()
    assert resume(soulrun, agent).entry_mode == "resume"
    assert store.read_json(store.gate_path(q))["answer_text_original"] == TEXT
    assert [e["question_id"] for e in answers(core, store)] == [q]


def test_cancel_via_message_is_still_a_menu_action(soulrun, agent):
    core, store, q = fixture(soulrun, agent)
    resume(soulrun, agent, text="2")
    rec = store.read_json(store.gate_path(q))
    assert rec["resolution_kind"] == "cancel" and rec["answer_text_original"] == "2"
    assert not store.read_index()["nodes"].get("After", {}).get("serves")
    event, = answers(core, store)
    assert event["question_id"] == q and event["resolution_kind"] == "cancel"


@pytest.mark.parametrize("point", ["_ledger_append", "_write_index"])
def test_resume_after_partial_answer_only_accepts_original_message(soulrun, agent, monkeypatch, point):
    core, store, q = fixture(soulrun, agent, second=True)

    def interrupt(*args, **kwargs):
        raise OSError("synthetic interruption")

    with monkeypatch.context() as patch:
        patch.setattr(core, point, interrupt)
        with pytest.raises(UsageError, match="SOULRUN_CACHE_DIR_INVALID") as error:
            resume(soulrun, agent)
        assert isinstance(error.value.__cause__, OSError)
        assert str(error.value.__cause__) == "synthetic interruption"
    first = store.gate_path(q).read_bytes()
    assert store.read_json(store.gate_path(q))["answer_text_original"] == TEXT
    for channel, text in [("web", TEXT), ("cli", "2"), ("cli", TEXT.strip())]:
        resume(soulrun, agent, text=text, channel=channel)
        assert store.read_index()["run_state"] == "WAITING_USER"
        assert store.gate_path(q).read_bytes() == first
    resume(soulrun, agent)
    frame = core.serve(store.cache_dir)
    assert frame["input_authority"]["node_local_bindings"] == {"note": TEXT}
    assert frame["gate"]["prompt_text"] == "Apply now?"
    assert core.answer_gate(store.cache_dir, q, TEXT)["status"] == "REJECTED"
    assert [e["question_id"] for e in answers(core, store)] == [q]
