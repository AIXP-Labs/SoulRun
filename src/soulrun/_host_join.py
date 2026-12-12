"""Local host owner for the bounded native serial convergence."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import contextmanager
import json
from pathlib import Path
from secrets import token_hex
from threading import Lock

from . import _engine
from ._api import Ctx, PathArg
from .errors import UsageError
from ._host_join_observation import ClaimedConvergenceRecoveryObservation, _read_locked


class SerialConvergenceRun:
    """Hold the original scope across native serves and commits."""

    def __init__(self, store, core, native, activation):
        self._store = store
        self._core = core
        self._native = native
        self._activation = activation
        self._generation = 0
        self._recovery_owner = None
        self._closed = False
        self._lock = Lock()

    @contextmanager
    def _scope(self):
        if self._closed:
            raise UsageError("CONVERGENCE_OWNER_CLOSED", "The original convergence owner has closed.")
        with self._native.scope(
            self._store, self._activation, generation=self._generation, recovery_owner=self._recovery_owner,
        ):
            yield

    def serve(self):
        with self._lock, _engine.translated(), self._scope():
            return self._core.serve(self._store.cache_dir)

    def commit(self, node: str, payload: dict):
        with self._lock, _engine.translated(), self._scope():
            raw = json.dumps(payload, ensure_ascii=True, allow_nan=False)
            observation = _engine.load("lib.write_observation")
            with observation.suboperation("node_commit", self._store.cache_dir):
                observation.bind_request(node=node, agent_ticket=None, interpretation=False, payload_text=raw)
                return self._core.commit(self._store.cache_dir, node, raw)

    def basis(self):
        """Read the two original branch results without serving or committing Sync."""
        with self._lock, _engine.translated(), self._scope():
            return self._native.read_basis(self._store)

    def close(self):
        with self._lock:
            self._closed = True
            self._recovery_owner = None


def _require_named_run(ctx: Ctx, cache: Path, index: dict) -> None:
    data = ctx.data
    original_cache = data.get("cache_dir") if isinstance(data, Mapping) else None
    rejected = UsageError("CONVERGENCE_CONTEXT_MISMATCH",
                          "The SDK context belongs to a different session or run.", field="ctx")
    if not isinstance(original_cache, str) or not original_cache:
        raise rejected
    try:
        original = Path(original_cache).resolve(strict=True)
    except (OSError, RuntimeError, ValueError) as exc:
        raise rejected from exc
    session = index.get("session_id")
    trace = index.get("trace_id")
    if (original != cache or not isinstance(session, str) or not session
            or not isinstance(trace, str) or not trace
            or ctx.turn_id != cache.name or data.get("turn_id") != ctx.turn_id
            or ctx.session_id != session or data.get("session_id") != session
            or data.get("trace_id") != trace):
        raise rejected


def bind_serial_convergence(ctx: Ctx, *, entry_path: PathArg, reverse: bool = False) -> SerialConvergenceRun:
    """Opt in on the original valid root fork, before its first serve."""
    return _bind(ctx, entry_path, reverse=reverse, independent=False)

def _bind(ctx, entry_path, *, reverse, independent, recovery_commitment=None):
    if type(ctx) is not Ctx or ctx.kind != "program" or not ctx.cache_dir:
        raise UsageError("CONVERGENCE_SCOPE_UNAVAILABLE", "Expected the original local SDK program context.")
    core = _engine.load("lib.engine_core")
    native = _engine.load("lib.native_serial_convergence")
    cache = Path(ctx.cache_dir).resolve(strict=True)
    store = core.RunStore(cache)
    with store.lock(), _engine.translated():
        index = store.read_index()
        _require_named_run(ctx, cache, index)
        activation = native.arm(
            store, index, Path(entry_path).resolve(strict=True), reverse,
            independent=independent, recovery_commitment=recovery_commitment,
        )
    owner = IndependentConvergenceRun if independent else SerialConvergenceRun
    return owner(store, core, native, activation)



class ConvergenceBranch:
    """Native entry of one independent ordinary SDK child."""

    def __init__(self, owner, branch):
        self._owner = owner
        self._branch = branch

    def serve(self):
        return self._owner._branch_call(self._branch, "serve")

    def commit(self, node: str, payload: dict):
        return self._owner._branch_call(self._branch, "commit", node, payload)


class IndependentConvergenceRun(SerialConvergenceRun):
    """Join two local SDK children bound to one pure authored root fork."""

    def __init__(self, store, core, native, activation):
        super().__init__(store, core, native, activation)
        self._child_engine = _engine.load("lib.native_join_children")
        self._children = {}
        self._receipts = {}

    @contextmanager
    def _scope(self):
        with super()._scope(), self._child_engine.parent_scope(self._store, self._children, self._receipts):
            yield

    def _fork_locked(self):
        native, store = self._native, self._store
        index = store.read_index()
        record = native.bound(store, index)
        native._require(record.get("independent") and native._position(index, record) == 1,
                        "CONVERGENCE_INDEPENDENT_FORK_REQUIRED")
        native._guard_hsaw_continuation(index, index["current"]["name"])
        native._prior(store, index, record, 1)
        native._require(not self._core.program_guard.record(store, index)
                        and not self._core.dispatch_budget.record(store, index),
                        "CONVERGENCE_OCCURRENCE_CHANGED")
        return record, index

    def launch_branch(self, branch: str) -> ConvergenceBranch:
        """Launch the named first-occurrence branch using its original authored step."""
        from ._api import run

        native, core, store = self._native, self._core, self._store
        with self._lock, _engine.translated(), self._scope(), store.lock():
            record, parent = self._fork_locked()
            names = record["shape"]["branches"]
            native._require(type(branch) is str and branch in names and branch not in self._children,
                            "CONVERGENCE_BRANCH_NOT_AVAILABLE")
            slot = names.index(branch)
            root = store.cache_dir / self._child_engine.DIRECTORY
            root.mkdir(exist_ok=True)
            native._require(root.resolve(strict=True) == root and not root.is_symlink(),
                            "CONVERGENCE_BRANCH_NOT_AVAILABLE")
            branch_root = root / f"slot-{slot}"
            branch_root.mkdir(exist_ok=False)
            agent = branch_root / "agent"
            package = agent / "aiap" / "owned_join_branch"
            package.mkdir(parents=True)
            (agent / "aisp").mkdir()
            source = package / "main.aisop.json"
            original = core._read_run_input(store)
            program = core._load_routed_program(original)
            native._require(native._topology(program, record["shape"]["fork"]) == record["shape"]
                            and program.entry.source_sha256 == record["source_sha256"],
                            "CONVERGENCE_PROOF_CHANGED")
            _, fork = native._prior(store, parent, record, 1)
            source_sha = native._write_claim(store, source, [
                {"role": "system", "content": {
                    "protocol": "AISOP V1.0.0", "axiom_0": "Human_Sovereignty_and_Wellbeing",
                    "id": "owned_join_branch.main", "name": "Owned join branch", "version": "1.0.0",
                    "summary": "One native child of the known original parent.",
                    "flow_format": "jsonflow", "loading_mode": "normal", "trust_level": 3,
                }},
                {"role": "user", "content": {"instruction": "RUN aisop.main", "user_input": "{user_input}",
                    "aisop": {"main": {"Work": {"next": ["End"]}, "End": {}}},
                    "functions": {"Work": program.entry.functions[branch]},
                }},
            ])
            session = f"join-{token_hex(16)}"
            request = json.dumps({"original_user_input": original["user_message"],
                                  "fork_output": fork[record["shape"]["fork"]]},
                                 ensure_ascii=True, allow_nan=False)
            ctx = run(user_message=request, agent_dir=agent, aiap=package, channel="cli",
                      model="local-owned-join", soulrun_cache_dir=branch_root / "cache",
                      session_id=session, host_tools={"agent": False})
            child_cache = Path(ctx.cache_dir).resolve(strict=True)
            child_index = core.RunStore(child_cache).read_index()
            native._require(child_index["session_id"] == session and child_index["trace_id"] != parent["trace_id"],
                            "CONVERGENCE_CHILD_RECEIPT_CHANGED")
            input_sha = native.sha256_bytes(request.encode("utf-8"))
            native._require(core._read_run_input(core.RunStore(child_cache))["user_message"] == request,
                            "CONVERGENCE_CHILD_RECEIPT_CHANGED")
            claim = branch_root / "issued.json"
            trace = child_index["trace_id"]
            claim_sha = native._write_claim(store, claim, dict(
                parent_trace=parent["trace_id"], parent_session=parent["session_id"], activation=self._activation,
                branch=branch, slot=slot, child_trace=trace, child_session=session, cache=str(child_cache),
                source=str(source), source_sha=source_sha, input_sha=input_sha,
            ))
            self._children[branch] = self._child_engine.Child(branch, trace, session, child_cache,
                                                               source, source_sha, input_sha, claim, claim_sha)
            return ConvergenceBranch(self, branch)

    def _branch_call(self, branch, action, node=None, payload=None):
        with self._lock, _engine.translated(), self._scope(), self._store.lock():
            self._fork_locked()
            child = self._children[branch]
            with self._child_engine.child_scope(child):
                if action == "serve":
                    return self._core.serve(child.cache)
                raw = json.dumps(payload, ensure_ascii=True, allow_nan=False)
                observation = _engine.load("lib.write_observation")
                with observation.suboperation("node_commit", child.cache):
                    observation.bind_request(node=node, agent_ticket=None, interpretation=False, payload_text=raw)
                    return self._core.commit(child.cache, node, raw)

    def prepare_handoff(
        self, *, cache_dir: PathArg | None = None, entry_path: PathArg | None = None,
    ) -> str:
        """Fence this owner, optionally binding an explicit supervisor assignment."""
        with self._lock, _engine.translated(), self._scope(), self._store.lock():
            record, index = self._fork_locked()
            if cache_dir is not None or entry_path is not None:
                matches = (
                    cache_dir is not None and entry_path is not None
                    and Path(cache_dir).resolve() == self._store.cache_dir
                    and Path(entry_path).resolve() == Path(record["entry_path"])
                )
                self._native._require(matches, "CONVERGENCE_CONTEXT_MISMATCH")
            handoff = _engine.load("lib.native_join_handoff")
            return handoff.prepare_locked(self._store, index, record, self._children)

    def receive_branch(self, branch: str) -> dict:
        """Qualify the original native terminal branch at most once."""
        with self._lock, _engine.translated(), self._scope(), self._store.lock():
            record, index = self._fork_locked()
            self._native._require(type(branch) is str and branch in self._children and branch not in self._receipts,
                                  "CONVERGENCE_BRANCH_NOT_AVAILABLE")
            child = self._children[branch]
            receipt = self._child_engine.receive(self._store, index, record, child)
            self._receipts[branch] = receipt
            return {"branch": branch, "trace_id": child.trace, "work_sha256": receipt["work_sha256"]}


def bind_independent_convergence(
    ctx: Ctx, *, entry_path: PathArg, recovery_commitment: str | None = None,
) -> IndependentConvergenceRun:
    """Opt in to two independently owned children of the original pure fork."""
    return _bind(ctx, entry_path, reverse=False, independent=True, recovery_commitment=recovery_commitment)



def claim_independent_convergence(cache_dir: PathArg, *, entry_path: PathArg, token: str) -> IndependentConvergenceRun:
    """Claim an explicit one-time transfer received privately from the original trusted Host."""
    core = _engine.load("lib.engine_core")
    native = _engine.load("lib.native_serial_convergence")
    handoff = _engine.load("lib.native_join_handoff")
    store = core.RunStore(Path(cache_dir).resolve(strict=True))
    path = Path(entry_path).resolve(strict=True)
    with store.lock(), _engine.translated():
        recovery = _engine.load("lib.native_join_recovery")
        native._require(not recovery.present(store), recovery.REFUSED)
        activation, children, receipts = handoff.claim_locked(store, store.read_index(), path, token)
        owner = IndependentConvergenceRun(store, core, native, activation)
        owner._generation = 1
        owner._children.update(children)
        owner._receipts.update(receipts)
        return owner


def convergence_recovery_commitment(bearer: str, *, trace_id: str) -> str:
    """Bind a fresh authority-held bearer to a single original run before launch."""
    with _engine.translated():
        return _engine.load("lib.native_join_recovery").commitment(bearer, trace_id)


def recover_claimed_convergence(
    cache_dir: PathArg, *, entry_path: PathArg, expected: ClaimedConvergenceRecoveryObservation,
    consume: Callable[[ClaimedConvergenceRecoveryObservation], str],
) -> IndependentConvergenceRun:
    """Publish a replacement owner under the original parent lock.

    A trusted Host reserves the external grant before this call. The callback
    commits the exact grant and releases its private bearer after verifying
    the operator, original process exit and assigned successor.
    """
    if type(expected) is not ClaimedConvergenceRecoveryObservation or not callable(consume):
        raise UsageError("CONVERGENCE_RECOVERY_UNAVAILABLE", "An exact qualified recovery assignment is required.")
    core = _engine.load("lib.engine_core")
    native = _engine.load("lib.native_serial_convergence")
    handoff = _engine.load("lib.native_join_handoff")
    recovery = _engine.load("lib.native_join_recovery")
    store = core.RunStore(Path(cache_dir).resolve(strict=True))
    path = Path(entry_path).resolve(strict=True)
    with _engine.translated(), store.lock():
        observed, _, _, pin = _read_locked(store, path, core, handoff)
        native._require(observed == expected and pin is not None, recovery.REFUSED)
        bearer = consume(observed)
        latest, children, receipts, current_pin = _read_locked(store, path, core, handoff)
        native._require(latest == observed and pin == current_pin, handoff.CHANGED)
        owner_key = recovery.publish_locked(store, path, observed.index_sha256, bearer)
        published = store.read_index()
        native._require(handoff._index_cut(published) == observed.index_cut_sha256, handoff.CHANGED)
        recovery.check_generation(store, published, published.get(handoff.KEY), 2, owner_key)
        owner = IndependentConvergenceRun(store, core, native, observed.activation_sha256)
        owner._generation = 2
        owner._recovery_owner = owner_key
        owner._children.update(children)
        owner._receipts.update(receipts)
        return owner
