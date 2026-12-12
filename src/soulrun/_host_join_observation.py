"""Observe the original first Collect cut of an already claimed planned handoff."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Literal

from . import _engine
from ._api import PathArg
from .errors import UsageError


_SHA256 = re.compile(r"[a-f0-9]{64}")


@dataclass(frozen=True, slots=True)
class ConvergenceRecoveryChildObservation:
    """Digest-only original receipt in author order."""

    branch: str
    trace_id: str
    claim_sha256: str
    work_sha256: str
    work_entry_hash: str
    terminal_sha256: str
    ledger_sha256: str


@dataclass(frozen=True, slots=True)
class ClaimedConvergenceRecoveryObservation:
    """Verified native evidence at one read, without a liveness or authority assertion."""

    cache_dir: str
    entry_path: str
    engine_build_sha256: str
    trace_id: str
    session_id: str
    node: str
    visit: int
    generation: int
    source_sha256: str
    index_sha256: str
    index_cut_sha256: str
    activation_sha256: str
    handoff_intent_sha256: str
    lifecycle_sha256: str | None
    ledger_sha256: str
    basis_sha256: str
    authored_order: tuple[str, ...]
    received_order: tuple[str, ...]
    children: tuple[ConvergenceRecoveryChildObservation, ...]
    status: Literal["observed_only"] = "observed_only"


def observe_claimed_convergence_recovery(
    cache_dir: PathArg, *, entry_path: PathArg
) -> ClaimedConvergenceRecoveryObservation:
    """Read an already claimed, still pristine Collect under native inspection locks.

    The parent and children may have transient lock files. This verifies the
    original cut within the trusted cache and releases all locks before returning.
    It does not authenticate a caller, determine whether an owner exited, verify
    the prior bearer, grant recovery, or persist any run evidence.
    """
    handoff = _engine.load("lib.native_join_handoff")
    core = _engine.load("lib.engine_core")
    try:
        cache = Path(cache_dir).resolve(strict=True)
        entry = Path(entry_path).resolve(strict=True)
    except (OSError, TypeError, ValueError, RuntimeError):
        raise UsageError(handoff.REFUSED, "Existing original run and entry paths are required.") from None
    store = core.RunStore(cache)
    with _engine.translated():
        try:
            with store.inspection_lock():
                return _observe_locked(store, entry, core, handoff)
        except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError):
            raise UsageError(handoff.CHANGED, "The original convergence evidence could not be verified.") from None


def _observe_locked(store, entry, core, handoff):
    return _read_locked(store, entry, core, handoff)[0]


def _read_locked(store, entry, core, handoff):
    try:
        return _verify_locked(store, entry, core, handoff)
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError):
        raise UsageError(handoff.CHANGED, "The original convergence evidence could not be verified.") from None


def _verify_locked(store, entry, core, handoff):
    recovery = _engine.load("lib.native_join_recovery")
    native = _engine.load("lib.native_serial_convergence")
    children = _engine.load("lib.native_join_children")
    lifecycle = _engine.load("lib.stop_state")
    partial = _engine.load("lib.partial_commit")

    index_raw = native._claim_bytes(store, store.index_path)
    index = store.read_index()
    core.program_guard.assert_run_version(index, writable=True)
    anchor = index.get(handoff.KEY)
    handoff._require(anchor is not None and anchor["state"] == "claimed" and anchor["generation"] == 1)
    handoff._require(not recovery.present(store))

    handoff_path = store.cache_dir / handoff.FILE
    handoff._require(native._claim_present(handoff_path), handoff.CHANGED)
    raw = native._claim_bytes(store, handoff_path)
    intent_sha = handoff.sha256_bytes(raw)
    handoff._require(intent_sha == anchor["intent_sha256"], handoff.CHANGED)
    signed = handoff.strict_loads(raw.decode("utf-8"))
    handoff._require(set(signed) == {"intent", "authenticator"} and _SHA256.fullmatch(signed["authenticator"]),
                     handoff.CHANGED)
    intent = signed["intent"]

    activation = index.get(native.KEY)
    activation_raw = native._claim_bytes(store, store.cache_dir / native.FILE)
    handoff._require(handoff.sha256_bytes(activation_raw) == activation == intent["activation"], handoff.CHANGED)
    record = handoff.strict_loads(activation_raw.decode("utf-8"))
    prefix = record["prefix"]
    handoff._require(type(record["schema_version"]) is int and record["schema_version"] == 1
                     and record.get("independent") is True and type(record["reverse"]) is bool
                     and index["completed"][:len(prefix)] == prefix, handoff.CHANGED)

    life_path = store.cache_dir / lifecycle.HOST_LIFECYCLE
    life_sha = None
    if native._claim_present(life_path):
        life_raw = native._claim_bytes(store, life_path)
        handoff._require(type(handoff.strict_loads(life_raw.decode("utf-8"))) is dict, handoff.CHANGED)
        life_sha = handoff.sha256_bytes(life_raw)
    handoff._require(lifecycle.stop_fence(store.cache_dir) is None, "RUN_STOPPED_BY_HUMAN")
    sync = record["shape"]["sync"]
    gate = index["gate"]
    if gate.get("node") == sync and gate.get("source") == "hsaw_doubt":
        handoff._require(gate["state"] != "WAITING_USER", "CONVERGENCE_CONTINUATION_UNSUPPORTED")
        native._guard_hsaw_continuation(index, sync)
    # The existing native guard also checks the ordinal, program, pending fault,
    # ledger, and current original intent. Treat aliases and I/O faults on the
    # write-cache/intent-pointer probes as evidence failures, never as absence.
    sync_entry = core._catalog_entry(index, sync)
    handoff._require(sync_entry is not None, handoff.CHANGED)
    handoff._require(not native._claim_present(core._cache_path_for(store, index, sync_entry, 1)))
    native._claim_present(store.cache_dir / partial.INTENTS / "current.json")
    handoff._require(handoff._ready(store, index, record, entry) == sync, handoff.CHANGED)

    names = record["shape"]["branches"]
    order = intent["received_order"]
    pins = intent["child_claims"]
    handoff._require(type(names) is list and len(names) == 2 and names[0] != names[1]
                     and type(order) is list and sorted(order) == sorted(names)
                     and type(pins) is list and len(pins) == len(names), handoff.CHANGED)

    ledger_sha = handoff.sha256_bytes(native._claim_bytes(store, store.evidence_path))
    index_cut = handoff._index_cut(index)
    handoff._require(record["trace_id"] == index["trace_id"] and record["session_id"] == index["session_id"]
                     and record["engine_build_sha256"] == index["engine_build_sha256"], handoff.CHANGED)
    observed = dict(
        schema_version=1, parent_cache=str(store.cache_dir), trace=index["trace_id"], session=index["session_id"],
        build=index["engine_build_sha256"], activation=activation, collect=sync, visit=1, index_cut=index_cut,
        lifecycle_sha256=life_sha, ledger_sha256=ledger_sha, authored_order=names, received_order=order,
        child_claims=pins, basis_sha256=intent["basis_sha256"], generation=1,
    )
    handoff._require(handoff._digest(intent) == handoff._digest(observed), handoff.CHANGED)
    original = {name: handoff._child_from_original(store, record, name, pin)
                for name, pin in zip(names, pins, strict=True)}
    receipts = {name: children.receive(store, index, record, original[name], try_lock=True) for name in order}
    with children.parent_scope(store, original, receipts):
        basis = native._basis(store, index, record, try_child_lock=True)
        handoff._require(handoff._digest(basis) == intent["basis_sha256"], handoff.CHANGED)
    handoff._require(index_raw == native._claim_bytes(store, store.index_path)
                     and life_sha == handoff._lifecycle_sha(store), handoff.CHANGED)

    observation = ClaimedConvergenceRecoveryObservation(
        cache_dir=str(store.cache_dir), entry_path=str(entry), engine_build_sha256=index["engine_build_sha256"],
        trace_id=index["trace_id"], session_id=index["session_id"], node=sync, visit=1, generation=1,
        source_sha256=record["source_sha256"], index_sha256=handoff.sha256_bytes(index_raw),
        index_cut_sha256=index_cut, activation_sha256=activation, handoff_intent_sha256=intent_sha,
        lifecycle_sha256=life_sha, ledger_sha256=ledger_sha, basis_sha256=intent["basis_sha256"],
        authored_order=tuple(names), received_order=tuple(order),
        children=tuple(
            ConvergenceRecoveryChildObservation(
                branch=row["branch"], trace_id=row["trace"], claim_sha256=row["claim_sha256"],
                work_sha256=row["work_sha256"], work_entry_hash=row["work_entry_hash"],
                terminal_sha256=row["terminal_sha256"], ledger_sha256=row["ledger_sha256"],
            )
            for row in basis["independent_children"]
        ),
    )
    return observation, original, receipts, record.get("recovery_commitment")
