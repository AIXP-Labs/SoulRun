"""Process-local readiness and monotonic clock for an isolated timed-confirmation adapter."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from dataclasses import dataclass
from threading import RLock
import secrets
import time


_ACTIVE = ContextVar("qualified_confirmation_adapter", default=None)


class ClockReadingError(RuntimeError):
    """The adapter can no longer prove the monotonic clock."""


@dataclass(frozen=True)
class _AdmittedAnswer:
    cache: Path
    trace: str
    question: str
    node: str
    visit: int
    gate_sha256: str
    text: str
    received_ns: int


class Adapter:
    def __init__(self, cache_dir, clock_ns, bindings):
        self.cache_dir = Path(cache_dir).resolve()
        self.domain = secrets.token_hex(16)
        self.native_input = False
        self._clock_ns = clock_ns
        self._last = None
        self._sample_lock = RLock()
        self._admitted_answer = None
        self.bindings = dict(bindings) if type(bindings) is dict else None

    def sample(self):
        with self._sample_lock:
            return self._sample_locked()

    def _sample_locked(self):
        try:
            tick = self._clock_ns()
        except Exception as exc:
            raise ClockReadingError("confirmation clock read failed") from exc
        if type(tick) is not int or tick < 0 or (self._last is not None and tick < self._last):
            raise ClockReadingError("confirmation clock became invalid or moved backwards")
        self._last = tick
        return tick

    def _admit_ordered_answer(self, *, scope, gate_sha256, text, started_at, deadline):
        # Only the original SDK owner calls this after authenticating the input
        # and matching its choice to the current ready native prompt.
        with self._sample_lock:
            if self._admitted_answer is not None:
                return None
            received = self._sample_locked()
            if not started_at <= received < deadline:
                return None
            self._admitted_answer = _AdmittedAnswer(
                self.cache_dir, *scope, gate_sha256, text, received
            )
            return self._admitted_answer

    def _consume_ordered_answer(self, proof, *, scope, gate_sha256, text):
        with self._sample_lock:
            if proof is None or proof is not self._admitted_answer:
                raise ValueError("unknown or spent admitted confirmation")
            self._admitted_answer = None
            if ((proof.trace, proof.question, proof.node, proof.visit) != scope
                    or proof.cache != self.cache_dir or proof.gate_sha256 != gate_sha256
                    or proof.text != text):
                raise ValueError("admitted confirmation scope changed")
            return proof.received_ns

    def _owns_ordered_answer(self, proof):
        with self._sample_lock:
            return proof is not None and proof is self._admitted_answer

    def _discard_ordered_answer(self, proof):
        with self._sample_lock:
            if proof is self._admitted_answer:
                self._admitted_answer = None


@contextmanager
def confirmation_adapter(cache_dir, *, clock_ns=None, bindings=None):
    """Opt in for one cache in this process. The host owns both clock and readiness."""
    clock = time.monotonic_ns if clock_ns is None else clock_ns
    if not callable(clock) or (bindings is not None and type(bindings) is not dict):
        raise TypeError("need a callable clock and an optional authoritative plain binding map")
    adapter = Adapter(cache_dir, clock, bindings)
    token = _ACTIVE.set(adapter)
    try:
        yield adapter
    finally:
        _ACTIVE.reset(token)


def active_for(cache_dir):
    adapter = _ACTIVE.get()
    return adapter if adapter is not None and Path(cache_dir).resolve() == adapter.cache_dir else None
