"""Fence a planned trusted Host handoff of an intact first independent Collect."""
import hashlib
import hmac
from pathlib import Path
import re
from secrets import token_hex

from . import native_join_children as children
from . import native_serial_convergence as convergence
from . import stop_state
from .run_store import dumps, sha256_bytes, strict_loads


KEY = "native_join_handoff"
FILE = "_native_join_handoff.json"
REFUSED = "CONVERGENCE_HANDOFF_UNAVAILABLE"
CHANGED = "CONVERGENCE_HANDOFF_EVIDENCE_CHANGED"
FENCED = "CONVERGENCE_HANDOFF_OWNER_FENCED"


def _require(ok, code=REFUSED):
    convergence._require(ok, code)


def _digest(value):
    return sha256_bytes(dumps(value).encode("utf-8"))


def _index_cut(index):
    return _digest({key: value for key, value in index.items() if key != KEY})


def _message_digest(token, intent):
    return hmac.new(bytes.fromhex(token), dumps(intent).encode("utf-8"), hashlib.sha256).hexdigest()


def check_generation(store, index, generation, recovery_owner=None):
    from . import native_join_recovery
    anchor = index.get(KEY)
    if native_join_recovery.present(store) or (anchor is not None and "recovery_sha256" in anchor):
        native_join_recovery.check_generation(store, index, anchor, generation, recovery_owner)
        return
    _require(recovery_owner is None, FENCED)
    path = store.cache_dir / FILE
    present = convergence._claim_present(path)
    if anchor is None and not present:
        _require(generation == 0, FENCED)
        return
    _require(anchor is not None and present, FENCED)
    _require(sha256_bytes(convergence._claim_bytes(store, path)) == anchor["intent_sha256"], FENCED)
    _require(anchor["state"] == "claimed" and generation == anchor["generation"], FENCED)


def _ready(store, index, record, entry_path):
    from . import engine_core as core, partial_commit, program_guard, tool_faults

    program_guard.assert_run_version(index, writable=True)
    _require(record.get("independent") and convergence._position(index, record) == 1)
    sync = record["shape"]["sync"]
    convergence._guard_hsaw_continuation(index, sync)
    _require(not stop_state.stop_fence(store.cache_dir), "RUN_STOPPED_BY_HUMAN")
    _require(not program_guard.record(store, index) and not core.dispatch_budget.record(store, index))
    tool_faults.require_clear(store.cache_dir, index)
    program = core._load_routed_program(core._read_run_input(store))
    _require(program is not None and entry_path == Path(record["entry_path"])
             and (program.dir / program.entry_file).resolve(strict=True) == entry_path
             and program.entry.source_sha256 == record["source_sha256"]
             and convergence._topology(program, record["shape"]["fork"]) == record["shape"], CHANGED)
    entry = core._catalog_entry(index, sync)
    _require(entry is not None and not index["nodes"].get(sync, {}).get("serves")
             and not store.exists_path(core._cache_path_for(store, index, entry, 1))
             and partial_commit.original_intent(store, index) is None)
    ledger = core._read_ledger(store)
    _require(not core.ledger_errors(ledger)
             and not any(row.get("kind") == "commit" and row.get("node") == sync for row in ledger))
    return sync


def _lifecycle_sha(store):
    path = store.cache_dir / "_host_lifecycle.json"
    if not convergence._claim_present(path):
        return None
    return sha256_bytes(convergence._claim_bytes(store, path))


def prepare_locked(store, index, record, prepared_children):
    path = store.cache_dir / FILE
    _require(KEY not in index and not convergence._claim_present(path))
    sync = _ready(store, index, record, Path(record["entry_path"]))
    basis = convergence._basis(store, index, record, try_child_lock=True)
    names = record["shape"]["branches"]
    intent = dict(
        schema_version=1, parent_cache=str(store.cache_dir), trace=index["trace_id"], session=index["session_id"],
        build=index["engine_build_sha256"], activation=index[convergence.KEY], collect=sync, visit=1,
        index_cut=_index_cut(index), lifecycle_sha256=_lifecycle_sha(store),
        ledger_sha256=sha256_bytes(store.read_bytes(store.evidence_path)),
        authored_order=names, received_order=basis["actual_order"],
        child_claims=[prepared_children[name].claim_sha for name in names],
        basis_sha256=_digest(basis), generation=1,
    )
    token = token_hex(32)
    pin = convergence._write_claim(store, path, {"intent": intent, "authenticator": _message_digest(token, intent)})
    # The intent already fences the original owner. A missing index update fails closed.
    index[KEY] = {"state": "offered", "generation": 1, "intent_sha256": pin}
    store.write_index(index)
    _require(store.read_index().get(KEY) == index[KEY], CHANGED)
    return token


def _child_from_original(store, record, branch, expected_pin):
    slot = record["shape"]["branches"].index(branch)
    root = store.cache_dir / children.DIRECTORY / f"slot-{slot}"
    claim = root / "issued.json"
    source = root / "agent/aiap/owned_join_branch/main.aisop.json"
    cache = root / "cache/.execution_cache/1"
    claim_raw = convergence._claim_bytes(store, claim)
    _require(sha256_bytes(claim_raw) == expected_pin, CHANGED)
    issued = strict_loads(claim_raw.decode("utf-8"))
    _require(Path(issued["source"]) == source and source.resolve(strict=True) == source
             and Path(issued["cache"]) == cache and cache.resolve(strict=True) == cache, CHANGED)
    return children.Child(branch, issued["child_trace"], issued["child_session"], cache, source,
                          issued["source_sha"], issued["input_sha"], claim, expected_pin)


def claim_locked(store, index, entry_path, token):
    _require(type(token) is str and re.fullmatch("[a-f0-9]{64}", token) is not None)
    anchor = index.get(KEY)
    _require(anchor is not None and anchor["state"] == "offered")
    raw = convergence._claim_bytes(store, store.cache_dir / FILE)
    _require(sha256_bytes(raw) == anchor["intent_sha256"], CHANGED)
    signed = strict_loads(raw.decode("utf-8"))
    intent = signed["intent"]
    _require(hmac.compare_digest(_message_digest(token, intent), signed["authenticator"]))
    activation = index.get(convergence.KEY)
    claim_raw = convergence._claim_bytes(store, store.cache_dir / convergence.FILE)
    _require(sha256_bytes(claim_raw) == activation == intent["activation"], CHANGED)
    record = strict_loads(claim_raw.decode("utf-8"))
    sync = _ready(store, index, record, entry_path)
    names = record["shape"]["branches"]
    _require(intent["schema_version"] == 1 and intent["generation"] == anchor["generation"] == 1
             and intent["parent_cache"] == str(store.cache_dir) and intent["trace"] == index["trace_id"] == record["trace_id"]
             and intent["session"] == index["session_id"] == record["session_id"]
             and intent["build"] == index["engine_build_sha256"] == record["engine_build_sha256"]
             and intent["collect"] == sync and intent["visit"] == 1
             and intent["index_cut"] == _index_cut(index) and intent["lifecycle_sha256"] == _lifecycle_sha(store)
             and intent["ledger_sha256"] == sha256_bytes(store.read_bytes(store.evidence_path))
             and intent["authored_order"] == names and sorted(intent["received_order"]) == sorted(names)
             and len(intent["child_claims"]) == len(names), CHANGED)

    by_name = {name: _child_from_original(store, record, name, pin)
               for name, pin in zip(names, intent["child_claims"], strict=True)}
    receipts = {name: children.receive(store, index, record, by_name[name], try_lock=True)
                for name in intent["received_order"]}
    with children.parent_scope(store, by_name, receipts):
        _require(_digest(convergence._basis(store, index, record, try_child_lock=True)) == intent["basis_sha256"], CHANGED)
    # This is the only consumption point. An interrupted caller cannot use the token again.
    index[KEY] = {**anchor, "state": "claimed"}
    store.write_index(index)
    _require(store.read_index().get(KEY) == index[KEY], CHANGED)
    return activation, by_name, receipts
