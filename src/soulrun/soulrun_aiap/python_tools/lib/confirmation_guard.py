"""Private, occurrence-scoped admission for one native confirmation.

The program opts in through its existing runtime metadata. Only the host SDK can
bind this context. The plan digest witnesses the host's prepared display; it
does not authorize an operation.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from hashlib import sha256
import json
from pathlib import Path
import re
from threading import RLock

from . import confirm_clock, program_binding, program_loader


_ACTIVE = ContextVar("guarded_confirmation_host", default=None)
_FIELDS = ("question", "options", "closing", "recommendation", "advice", "explanation")


class GuardError(RuntimeError):
    pass


def _digest(value):
    data = json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False).encode("ascii")
    return sha256(data).hexdigest()


def menu_digest(menu):
    if type(menu) is not dict or set(menu) != set(_FIELDS):
        raise GuardError("the host must supply the complete native menu")
    try:
        return _digest(menu)
    except (TypeError, ValueError) as exc:
        raise GuardError("the host menu must be plain JSON") from exc


def user_digest(message):
    if type(message) is not str:
        raise GuardError("the original native request is unavailable")
    return sha256(message.encode("utf-8")).hexdigest()


def declaration(program):
    """Resolve the single opted-in declaration against the immutable program."""
    runtime = program.frontmatter.get("runtime") if program else None
    if not isinstance(runtime, dict) or "host_guarded_confirmation" not in runtime:
        return None
    raw = runtime["host_guarded_confirmation"]
    if (type(raw) is not dict or raw.keys() != {"file", "task", "node", "step"}
            or any(type(value) is not str or not value for value in raw.values())
            or program.trust_level != 3 or program.aisp_entry is not None):
        raise GuardError("expected one guarded native confirmation in a T3 AIAP program")
    try:
        view = program_loader.node_view(program, raw["node"], raw["task"], raw["file"])
    except (KeyError, program_loader.ProgramError) as exc:
        raise GuardError("the declared confirmation occurrence cannot be loaded") from exc
    gates = view["gate_sources"]
    if (len(gates) != 1 or gates[0]["source"] != "sys_io_call" or gates[0]["kind"] != "confirm"
            or not gates[0]["required"] or gates[0]["step"] != raw["step"] or view["module"]):
        raise GuardError("the declared occurrence must be one blocking native confirmation")
    step = next((item for item in view["steps"] if item["key"] == raw["step"]), None)
    if step is None or step["mixed"] or not (step["sys"] or {}).get("valid"):
        raise GuardError("the declared step must be a valid, standalone native confirmation")
    return raw


def location(program, entry):
    raw = declaration(program)
    if raw is not None and (
        raw["file"], raw["task"], raw["node"]
    ) == (entry.get("doc") or program.entry_file, entry.get("task") or "main",
          entry.get("node") or entry["name"]):
        return raw["step"]
    return None


class HostBinding:
    def __init__(self, cache, trace, program, pin, user_message, clock_ns):
        self.cache = Path(cache).resolve()
        self.trace = trace
        self.entry = (program.dir / program.entry_file).resolve()
        self.pin = _digest(pin)
        self.input_sha256 = user_digest(user_message)
        self._pin = pin
        self._clock = confirm_clock.Adapter(self.cache, clock_ns, None)
        self._lock = RLock()
        self._proof = None
        self._question_id = None
        self._browser_ready_sha256 = None

    def assert_package(self, program):
        if (program.dir / program.entry_file).resolve() != self.entry:
            raise GuardError("the current run selected another package")
        if program_binding.differences(self._pin, program_binding.capture(program.dir, program.entry_file)):
            raise GuardError("the original package binding has changed")

    @contextmanager
    def activate(self):
        with self._lock:
            token = _ACTIVE.set(self)
            try:
                yield
            finally:
                _ACTIVE.reset(token)

    def _sample(self):
        try:
            return self._clock.sample()
        except confirm_clock.ClockReadingError as exc:
            raise GuardError("the host clock is unavailable") from exc

    def authorize(self, *, node, visit, step, menu, input_sha256, plan_sha256, valid_for_ns):
        if input_sha256 != self.input_sha256:
            raise GuardError("the host request digest differs from the original native request")
        if (not isinstance(plan_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", plan_sha256)
                or type(valid_for_ns) is not int or valid_for_ns <= 0):
            raise GuardError("expected a plan SHA-256 and positive validity interval")
        # A single admission per native occurrence. A changed plan needs a fresh occurrence.
        if self._proof is not None and (self._proof["node"], self._proof["visit"]) == (node, visit):
            raise GuardError("the host has already registered this occurrence")
        self._proof = {
            "trace": self.trace, "program_sha256": self.pin, "node": node, "visit": visit, "step": step,
            "input_sha256": self.input_sha256, "plan_sha256": plan_sha256, "menu_sha256": menu_digest(menu),
            "expires_ns": str(self._sample() + valid_for_ns),
        }
        self._question_id = None
        self._browser_ready_sha256 = None

    def proof(self, index, step, menu):
        current = index["current"]
        proof = self._proof
        if (proof is None or proof["trace"] != index["trace_id"]
                or (proof["node"], proof["visit"], proof["step"]) != (current["name"], current["visit"], step)
                or self._sample() >= int(proof["expires_ns"]) or proof["menu_sha256"] != menu_digest(menu)):
            raise GuardError("current, scoped host proof for this exact native menu is required")
        return proof

    def claim_question(self, question_id):
        if self._question_id is not None:
            raise GuardError("this occurrence has already claimed a native question")
        self._question_id = question_id

    def require_question(self, question_id):
        if self._question_id != question_id:
            raise GuardError("the gate differs from the original process-owned native question")

    def remember_browser_ready(self, question_id, digest):
        self.require_question(question_id)
        if self._browser_ready_sha256 not in (None, digest):
            raise GuardError("the original browser readiness scope has changed")
        self._browser_ready_sha256 = digest


def browser_readiness(store, index, question_id):
    owner = _ACTIVE.get()
    if (owner is not None and owner.cache == store.cache_dir.resolve()
            and owner.trace == index["trace_id"] and owner._question_id == question_id):
        return owner._browser_ready_sha256
    return None


def require_host(store, index, program):
    if declaration(program) is None:
        return None
    owner = _ACTIVE.get()
    if owner is None or owner.cache != store.cache_dir.resolve() or owner.trace != index["trace_id"]:
        raise GuardError("the qualified host binding is missing for this run")
    owner.assert_package(program)
    return owner


def stage(store, index, program, entry, gate, question_id, *, mixed, actor):
    step = location(program, entry)
    if step is None:
        return None
    if mixed or actor == "sub_agent" or gate.get("conditional_reply"):
        raise GuardError("guarded confirmations require one direct native menu")
    owner = require_host(store, index, program)
    return {**owner.proof(index, step, {field: gate.get(field) for field in _FIELDS}),
            "question_id": question_id}


def verify(store, index, program, entry, record, *, claim=False):
    step = location(program, entry)
    data = record.get("guarded_confirmation")
    if step is None and data is None:
        return
    owner = require_host(store, index, program)
    if (step is None or owner is None or data is None
            or record.get("source") != "sys_io_call" or record.get("kind") != "confirm"
            or record.get("node") != index["current"]["name"] or record.get("visit") != index["current"]["visit"]):
        raise GuardError("the recorded gate is outside the authorized native occurrence")
    expected = owner.proof(index, step, {field: record.get(field) for field in _FIELDS})
    if data != {**expected, "question_id": record["question_id"]}:
        raise GuardError("the recorded gate differs from the original host-bound proof")
    if claim:
        owner.claim_question(record["question_id"])
    else:
        owner.require_question(record["question_id"])
