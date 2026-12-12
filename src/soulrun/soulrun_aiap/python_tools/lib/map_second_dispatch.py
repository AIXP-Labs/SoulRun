"""Sequential second position of the isolated native map trial."""
from dataclasses import dataclass
from threading import Lock
from weakref import WeakKeyDictionary

from . import map_first_dispatch as first, tool_faults
from .run_store import dumps, sha256_bytes


_OWNER_LOCK = Lock()
_OWNED_TERMINALS = WeakKeyDictionary()


@dataclass(frozen=True, eq=False)
class OriginalFirstTerminal:
    activation_sha256: str
    claim_sha256: str
    result_sha256: str


def _inspect_two_locked(store, index, consumer):
    program, accepted, observation, identity = first._inspect_locked(store, index, consumer)
    if accepted.item_count != 2:
        raise first.FirstDispatchError("MAP_TWO_ITEM_TRIAL_UNAVAILABLE")
    return program, accepted, observation, identity


def _next_paths(store, consumer):
    key = first._key(consumer)
    return tuple(store.cache_dir / f"_map_next.{key}.p1.{kind}.json" for kind in ("claim", "result"))


def _next_claim(original_claim, original_claim_sha, original_receipt_sha, operation):
    return dict(original_claim, position=1,
                item_sha256=sha256_bytes(dumps(operation["item"]).encode("utf-8")),
                native_activation_sha256=original_claim["activation_sha256"],
                prior_claim_sha256=original_claim_sha, prior_result_sha256=original_receipt_sha)


def dispatch_first_for_continuation(store, consumer):
    """Start the original first worker and retain its exact terminal receipt in this process."""
    with store.lock():
        index = store.read_index()
        tool_faults.require_clear(store.cache_dir, index)
        program, accepted, observation, identity = _inspect_two_locked(store, index, consumer)
        operation = first._operation(program, observation, accepted)
        claim = first._claim(consumer, accepted, observation, identity, operation)
        result = first._dispatch_first_locked(store, consumer, claim, operation)
        receipt_sha = sha256_bytes(dumps(result).encode("utf-8"))
        claim_sha, _, _ = first._verify_worker_receipt(*first._receipt_paths(store, consumer), claim, receipt_sha, operation=operation)
        original = OriginalFirstTerminal(identity, claim_sha, receipt_sha)
        with _OWNER_LOCK:
            _OWNED_TERMINALS[original] = store.cache_dir.resolve()
        return result, original


def dispatch_second(store, consumer, original: OriginalFirstTerminal):
    """Claim position one only after the current run's original first worker passed."""
    with _OWNER_LOCK:
        owned_by = _OWNED_TERMINALS.get(original) if type(original) is OriginalFirstTerminal else None
    if owned_by != store.cache_dir.resolve():
        raise first.FirstDispatchError("MAP_PRIOR_OWNER_REQUIRED")
    with store.lock():
        index = store.read_index()
        tool_faults.require_clear(store.cache_dir, index)
        program, accepted, observation, identity = _inspect_two_locked(store, index, consumer)
        if identity != original.activation_sha256:
            raise first.FirstDispatchError("MAP_PRIOR_ACTIVATION_CHANGED")
        operation0 = first._operation(program, observation, accepted)
        original_claim = first._claim(consumer, accepted, observation, identity, operation0)
        try:
            claim_sha, passed, _ = first._verify_worker_receipt(
                *first._receipt_paths(store, consumer), original_claim, original.result_sha256, operation=operation0)
        except first.FirstDispatchError as exc:
            raise first.FirstDispatchError("MAP_PRIOR_TERMINAL_CHANGED") from exc
        if claim_sha != original.claim_sha256:
            raise first.FirstDispatchError("MAP_PRIOR_TERMINAL_CHANGED")
        if not passed and observation.item_error_policy == "fail":
            raise first.FirstDispatchError("MAP_PRIOR_ITEM_FAILED")
        operation = first._operation(program, observation, accepted, position=1)
        claim = _next_claim(original_claim, claim_sha, original.result_sha256, operation)
        claim_path, result_path = _next_paths(store, consumer)
        if result_path.exists() or result_path.is_symlink():
            raise first.FirstDispatchError("MAP_SECOND_ALREADY_CLAIMED")
        try:
            next_sha = first._write_exclusive(claim_path, claim)
        except first.FirstDispatchError as exc:
            if exc.code == "MAP_FIRST_ALREADY_CLAIMED":
                raise first.FirstDispatchError("MAP_SECOND_ALREADY_CLAIMED") from exc
            raise
        return first._launch_once(result_path, next_sha, operation, claim["engine_build_sha256"])
