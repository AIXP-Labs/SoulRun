"""A minimal host: the whole loop around SoulRun in one page.

A host does four things per human message:

1. ``ctx = soulrun(user_message=...)``     - the engine prepares the run, or recognises an answer to an open question;
   show a guide or a question from SoulRun (``ctx.doubt``) directly, without asking a model;
2. gives ``ctx.text`` and the human's words to a model - for ``program`` and ``text_only`` alike (``text_only``:
   answer in text, run no command), with ``ctx.system_prompt`` as the opening instruction; SoulRun never talks to
   a model, that is the host's part;
3. shows the reply with the engine's references expanded - ``host.expand_refs(...)``: the model writes a gate's
   menu, a block or the final answer as one ``⟦engine:…⟧`` line, never the text;
4. calls ``host.after_turn(...)`` after printing a model reply. This example saves no transcript.

This example has no model. ``send`` is where a real host would call one (SoulBot does it through
SoulACP). Run it from a folder that has ``aiap/`` or ``aisp/`` in it, with the human's words in a file - or on
standard input - never on the command line, where the process list and the shell's history would show them:

    python minimal_host.py message.txt
    python minimal_host.py - < message.txt
"""
from __future__ import annotations

import sys
from hashlib import sha256
from pathlib import Path
from unicodedata import category

import soulrun
from soulrun import host


def send(text: str) -> str:
    """Stand-in for the model. A real host sends ``text`` to its command-line model program and returns the reply."""
    return "(no model is connected in this example)"


def one_turn(message: str, *, session_id: str) -> soulrun.Ctx:
    ctx = soulrun(user_message=message, session_id=session_id,
                  host_fences=(), host_tools={"agent": False})       # report honestly what this host can do

    if ctx.kind == "guide" or ctx.doubt:
        print(ctx.text, flush=True)
        return ctx

    # program: the model drives the engine; text_only: it answers in text. One text channel: the opening instruction first
    reply = send(ctx.system_prompt + "\n\n" + ctx.text + "\n\n" + message)
    shown = host.expand_refs(reply, cache_dir=ctx.cache_dir)
    if "⟦engine:" in shown:
        raise RuntimeError("Unresolved engine reference; delivery not recorded")
    print(shown, flush=True)
    state = host.after_turn(ctx.cache_dir, reply, response_persisted=False)
    if state["run_state"] == "WAITING_USER" or host.open_question(ctx.cache_dir):
        print("-- the run is waiting for the human; call one_turn(answer, session_id=...)")
    return ctx


def show_bound_menu(cache_dir, question_id, reference, preview, *, stream, confirmed):
    """Optional local terminal path for a host that owns the preview and the current gate receipt.

    Both callbacks belong to the host, never the model. The host serializes the turn. No user
    decision is submitted here. Use only with a versioned menu from this run's pause result.
    """
    store = host.engine("lib.run_store").RunStore(cache_dir)
    history = host.engine("lib.menu_history")

    def frame():
        index = store.read_index()
        current = index["gate"]
        if (index["run_state"] != "WAITING_USER" or not question_id or current["question_id"] != question_id
                or current.get("delivered_at") or current.get("answered_at")):
            raise RuntimeError("Expected an undelivered current question")
        gate = store.read_json(store.gate_path(question_id))
        if (gate["question_id"] != question_id or gate.get("delivered_at") or gate.get("answered_at")
                or gate["node"] != current["node"]):
            raise RuntimeError("Question changed")
        name = f"menu.{question_id}.txt"
        menu = store.read_bytes(store.public_dir / name)
        expected = f"⟦engine:{store.cache_dir.name}/{name[:-4]}.{sha256(menu).hexdigest()}.txt⟧"
        if reference != expected or reference != history.current_refs(cache_dir, name)[0]:
            raise RuntimeError("Not the current immutable menu")
        text = preview()
        page = text + "\n\n" + menu.decode("utf-8")
        if (not text.strip() or "⟦engine:" in page or any(
                ch != "\n" and category(ch) in {"Cc", "Cf", "Cs"} for ch in page)):
            raise RuntimeError("Expected complete printable terminal text")
        return index, gate, page

    if not stream.isatty():
        raise RuntimeError("An interactive terminal is required")
    before = frame()
    page = before[2]
    if stream.write(page) != len(page):
        raise OSError("Incomplete terminal output")
    stream.flush()
    if confirmed(page) is not True or frame() != before:
        raise RuntimeError("Terminal display not confirmed or question changed")
    return host.after_turn(cache_dir, page, response_persisted=False)


def read_message(source: str) -> str:
    """The human's words from a file (UTF-8), or from standard input for "-"."""
    return sys.stdin.buffer.read().decode("utf-8") if source == "-" else Path(source).read_text(encoding="utf-8")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(soulrun().text)             # no message: the guide
    else:
        result = one_turn(read_message(sys.argv[1]), session_id="example")
        print(f"-- kind={result.kind} entry_mode={result.entry_mode} cache_dir={result.cache_dir}")
