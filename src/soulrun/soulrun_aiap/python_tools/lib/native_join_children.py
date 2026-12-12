"""Native terminal evidence for two ordinary children of an explicit convergence owner."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path

from . import native_serial_convergence as convergence
from .run_store import sha256_bytes, strict_loads


DIRECTORY = "_native_join_children"
_ACTIVE_CHILD = ContextVar("independent_join_branch_scope", default=None)
_ACTIVE_PARENT = ContextVar("independent_join_parent_scope", default=None)


@dataclass(frozen=True)
class Child:
    branch: str
    trace: str
    session: str
    cache: Path
    source: Path
    source_sha: str
    input_sha: str
    claim: Path
    claim_sha: str


@contextmanager
def parent_scope(store, children, receipts):
    marker = _ACTIVE_PARENT.set((store.cache_dir.resolve(), children, receipts))
    try:
        yield
    finally:
        _ACTIVE_PARENT.reset(marker)


@contextmanager
def child_scope(child):
    marker = _ACTIVE_CHILD.set(child.cache)
    try:
        yield
    finally:
        _ACTIVE_CHILD.reset(marker)


def guard_child(store):
    """Keep the private SDK namespace behind the same original owner at all native entry points."""
    cache = store.cache_dir.resolve()
    parents = cache.parents
    if (len(parents) >= 6 and parents[0].name == ".execution_cache" and parents[1].name == "cache"
            and parents[2].name in ("slot-0", "slot-1") and parents[3].name == DIRECTORY
            and parents[4].name.isdecimal() and parents[5].name == ".execution_cache"):
        convergence._require(_ACTIVE_CHILD.get() == cache, "CONVERGENCE_CHILD_OWNER_REQUIRED")


def receive(store, index, record, child, *, try_lock=False):
    """Read immutable original branch files after the child reached its own native end."""
    from . import engine_core as core

    require = convergence._require
    code = "CONVERGENCE_CHILD_RECEIPT_CHANGED"
    slot = record["shape"]["branches"].index(child.branch)
    claim = convergence._claim_bytes(store, child.claim)
    require(sha256_bytes(claim) == child.claim_sha, code)
    binding = strict_loads(claim.decode("utf-8"))
    require(binding == dict(parent_trace=index["trace_id"], parent_session=index["session_id"],
                            activation=index[convergence.KEY], branch=child.branch, slot=slot, child_trace=child.trace,
                            child_session=child.session, cache=str(child.cache), source=str(child.source),
                            source_sha=child.source_sha, input_sha=child.input_sha), code)
    nested = core.RunStore(child.cache)
    with nested.lock(timeout=0 if try_lock else 30.0):
        child_index = nested.read_index()
        require(child_index["run_state"] == "COMPLETED"
                and child_index["run_termination"]["kind"] == "success", "CONVERGENCE_CHILD_NOT_COMPLETED")
        require(child_index["trace_id"] == child.trace != index["trace_id"]
                and child_index["session_id"] == child.session != index["session_id"]
                and child_index["engine_build_sha256"] == index["engine_build_sha256"]
                and Path(child_index["program"]["entry_path"]).resolve(strict=True) == child.source and
                sha256_bytes(convergence._claim_bytes(nested, child.source)) == child.source_sha
                and child_index["completed"][-1] == {"name": "Engine.final-answer", "visit": 1}, code)
        original_input = core._read_run_input(nested)
        require(original_input["program_binding_policy"] == 1 and
                sha256_bytes(original_input["user_message"].encode("utf-8")) == child.input_sha, code)
        ledger = core._read_ledger(nested)
        work = [row for row in ledger if row.get("kind") == "commit" and row.get("node") == "Work" and row.get("visit") == 1]
        require(len(work) == 1 and ledger[-1]["kind"] == "final" and not core.ledger_errors(ledger), code)
        entry = core._catalog_entry(child_index, "Work")
        path = core._cache_path_for(nested, child_index, entry, 1)
        data = convergence._claim_bytes(nested, path)
        row = work[0]
        saved_node = child_index["nodes"].get(core._node_key("Work", 1), {})
        require(row["trace_id"] == child.trace and row["status"] == "PASS"
                and row["cache_sha256"] == saved_node.get("cache_sha256") == sha256_bytes(data), code)
        native = strict_loads(data.decode("utf-8"))
        require(native["node"] == "Work" and native["visit"] == 1 and not native["continuations"]
                and native["machine"]["trace_id"] == child.trace and native["payload"]["status"] == "PASS", code)
        return dict(branch=child.branch, trace=child.trace, claim_sha256=child.claim_sha,
                    work_sha256=row["cache_sha256"], work_entry_hash=row["entry_hash"],
                    terminal_sha256=sha256_bytes(nested.read_bytes(nested.index_path)),
                    ledger_sha256=sha256_bytes(nested.read_bytes(nested.evidence_path)),
                    output=native["payload"]["output"])


def ordered(store, index, record, *, try_lock=False):
    scope = _ACTIVE_PARENT.get()
    names = record["shape"]["branches"]
    convergence._require(scope is not None and scope[0] == store.cache_dir.resolve(),
                         "CONVERGENCE_OWNER_REQUIRED")
    _, children, receipts = scope
    convergence._require(set(receipts) == set(names), "CONVERGENCE_BOTH_REQUIRED")
    fresh = [receive(store, index, record, children[name], try_lock=try_lock) for name in names]
    from . import engine_core as core

    convergence._require(len({row["trace"] for row in fresh}) == len(fresh) and
                         all(core._canon_json(row) == core._canon_json(receipts[row["branch"]]) for row in fresh),
                         "CONVERGENCE_CHILD_RECEIPT_CHANGED")
    return list(receipts), fresh
