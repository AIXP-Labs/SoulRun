"""Exact pure local root convergence under one original SDK owner."""
from contextlib import contextmanager
from contextvars import ContextVar
import os
import stat

from . import program_guard, stop_state
from .run_store import dumps, os_path, sha256_bytes, strict_loads


KEY = "native_serial_convergence"
FILE = "_native_serial_convergence.json"
_ACTIVE = ContextVar("original_convergence_owner", default=None)


def _require(ok, code):
    if not ok:
        from . import engine_core as core
        raise core.EngineError(code, "The original convergence scope or native receipt is unavailable.", field="node")


def _claim_present(path):
    try:
        info = os.lstat(os_path(path))
    except FileNotFoundError:
        return False
    except OSError as exc:
        from . import engine_core as core
        raise core.EngineError("CONVERGENCE_CLAIM_UNAVAILABLE",
                               "The original convergence claim could not be inspected.", field="node") from exc
    reparse = (getattr(info, "st_file_attributes", None) or 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    _require(stat.S_ISREG(info.st_mode) and not reparse, "CONVERGENCE_CLAIM_UNAVAILABLE")
    return True


def _claim_bytes(store, path):
    _require(_claim_present(path), "CONVERGENCE_PROOF_CHANGED")
    try:
        return store.read_bytes(path)
    except OSError as exc:
        from . import engine_core as core
        raise core.EngineError("CONVERGENCE_CLAIM_UNAVAILABLE",
                               "The original convergence claim could not be read.", field="node") from exc


def _write_claim(store, path, record):
    raw = dumps(record).encode("utf-8")
    try:
        with open(os_path(path), "xb") as out:
            out.write(raw)
            out.flush()
            os.fsync(out.fileno())
    except OSError as exc:
        from . import engine_core as core
        raise core.EngineError("CONVERGENCE_CLAIM_UNAVAILABLE",
                               "The original convergence claim could not be written.", field="node") from exc
    _require(_claim_bytes(store, path) == raw, "CONVERGENCE_PROOF_CHANGED")
    return sha256_bytes(raw)


def _single_successor(nodes, name):
    candidate = nodes.get(name)
    if type(candidate) is dict and candidate.keys() == {"next"} and len(candidate["next"]) == 1:
        return candidate["next"][0]
    return None


def _topology(program, fork):
    from . import engine_core as core

    if (program is None or program.aisp_entry is not None or program.execution_loading_mode != "normal"
            or program.entry.system.get("flow_format") != "jsonflow"
            or program.entry.system.get("protocol") != "AISOP V1.0.0"
            or set(program.entry.tasks) != {"main"}):
        return None
    graph = program.entry.tasks["main"]
    nodes, kinds = graph["nodes"], graph["node_types"]
    root = nodes.get(fork)
    if (not root or root.keys() != {"next"} or kinds.get(fork) != "fork"
            or len(root["next"]) != 2 or graph["order"][0] != fork):
        return None
    branches = root["next"]
    sync = _single_successor(nodes, branches[0])
    if (sync is None or sync != _single_successor(nodes, branches[1])
            or kinds.get(sync) != "join" or nodes[sync].keys() != {"wait_for", "next"}
            or nodes[sync]["wait_for"] != branches or len(nodes[sync]["next"]) != 1):
        return None
    after = nodes[sync]["next"][0]
    end = _single_successor(nodes, after)
    business = [fork, *branches, sync, after]
    all_names = {*business, end}
    if (end is None or len(all_names) != 6 or set(nodes) != all_names
            or kinds.get(end) != "end" or nodes[end]
            or any(kinds.get(name) != "process" for name in (*branches, after))
            or all_names.intersection(core.program_loader.ENGINE_NODES)
            or set(program.entry.functions) != set(business)):
        return None
    for name in business:
        authored = program.entry.functions[name]
        if type(authored) is not dict or authored.keys() != {"step1"}:
            return None
        entry = core.program_loader.business_entry(name, 0)
        view = core._view_for(program, entry)
        steps = view["steps"]
        if (view["module"] is not None or view["module_unresolved"] or view["unsupported_reserved"]
                or core._declared_mode(program, entry) != "inline" or len(steps) != 1
                or steps[0]["mode"] != "natural_language" or steps[0].get("sys")
                or steps[0].get("assert") or steps[0].get("mixed")):
            return None
    return {"fork": fork, "branches": branches, "sync": sync, "after": after}


def _original_first_occurrence(index):
    from . import engine_core as core

    current = index.get("current") or {}
    return (current.get("visit") == 1 and len(index["completed"]) == 2
            and [row["name"] for row in index["completed"]] == [core.NODE_MATCH, core.NODE_SETUP])

def arm(store, index, entry_path, reverse, *, independent=False, recovery_commitment=None):
    from . import engine_core as core

    program_guard.assert_run_version(index, writable=True)
    run_input = core._read_run_input(store)
    program = core._load_routed_program(run_input)
    current = index.get("current") or {}
    shape = _topology(program, current.get("name"))
    path = store.cache_dir / FILE
    _require(type(reverse) is bool and run_input.get("program_binding_policy") == 1
             and index["run_state"] == "RUNNING" and index["gate"]["state"] == "CLEAR"
             and _original_first_occurrence(index) and not index["call_stack"]
             and not index["nodes"].get(current.get("name"), {}).get("serves") and KEY not in index
             and not _claim_present(path)
             and stop_state.stop_fence(store.cache_dir) is None and program is not None
             and (program.dir / program.entry_file).resolve(strict=True) == entry_path
             and shape is not None, "CONVERGENCE_SCOPE_UNAVAILABLE")
    record = {"schema_version": 1, "trace_id": index["trace_id"], "session_id": index["session_id"],
              "engine_build_sha256": index["engine_build_sha256"], "source_sha256": program.entry.source_sha256,
              "entry_path": str(entry_path), "prefix": index["completed"], "reverse": reverse, "shape": shape}
    if independent:
        record["independent"] = True
    if recovery_commitment is not None:
        from . import native_join_recovery
        native_join_recovery.require_commitment(independent, recovery_commitment)
        record["recovery_commitment"] = recovery_commitment
    activation = _write_claim(store, path, record)
    index[KEY] = activation
    core._write_index(store, index)
    return activation


@contextmanager
def scope(store, activation, *, generation=0, recovery_owner=None):
    token = _ACTIVE.set((store.cache_dir.resolve(), activation, generation, recovery_owner))
    try:
        yield
    finally:
        _ACTIVE.reset(token)


def bound(store, index, *, agent_ticket=None):
    path = store.cache_dir / FILE
    activation = index.get(KEY)
    if activation is None:
        # A crash between exclusive claim and the index bind must never fall back to scalar execution.
        if _original_first_occurrence(index):
            _require(not _claim_present(path), "CONVERGENCE_OWNER_REQUIRED")
        return None
    owner = _ACTIVE.get()
    _require(not agent_ticket and owner is not None and owner[:2] == (store.cache_dir.resolve(), activation),
             "CONVERGENCE_OWNER_REQUIRED")
    _require(stop_state.stop_fence(store.cache_dir) is None, "RUN_STOPPED_BY_HUMAN")
    raw = _claim_bytes(store, path)
    _require(sha256_bytes(raw) == activation, "CONVERGENCE_PROOF_CHANGED")
    record = strict_loads(raw.decode("utf-8"))
    _require(type(record["reverse"]) is bool and record["trace_id"] == index["trace_id"]
             and record["session_id"] == index["session_id"] and record["engine_build_sha256"] == index["engine_build_sha256"]
             and index["completed"][:len(record["prefix"])] == record["prefix"],
             "CONVERGENCE_PROOF_CHANGED")
    if record.get("independent"):
        from . import native_join_handoff

        native_join_handoff.check_generation(store, index, owner[2], owner[3])
    return record


def _order(record):
    parts = record["shape"]
    if record.get("independent"):
        return [parts["fork"], parts["sync"], parts["after"]]
    branches = parts["branches"][::-1] if record["reverse"] else parts["branches"]
    return [parts["fork"], *branches, parts["sync"], parts["after"]]


def _position(index, record):
    order = _order(record)
    prefix = len(record["prefix"])
    observed = index["completed"][prefix:]
    covered = min(len(observed), len(order) - 1)
    expected = [{"name": name, "visit": 1} for name in order[:covered]]
    _require(observed[:covered] == expected, "CONVERGENCE_OCCURRENCE_CHANGED")
    if len(observed) < len(order) - 1:
        _require(index["current"] == {"name": order[len(observed)], "visit": 1}
                 and index["run_state"] == "RUNNING" and index["gate"]["state"] == "CLEAR"
                 and not index["call_stack"], "CONVERGENCE_OCCURRENCE_CHANGED")
    return len(observed)


def _marker(index, position, order, references, *, failed=False):
    return {"activation": index[KEY], "position": position, "node": order[position], "visit": 1,
            "next": None if failed else order[position + 1], "prior": references}


def _prior(store, index, record, position):
    from . import engine_core as core

    ledger = core._read_ledger(store)
    _require(not core.ledger_errors(ledger), "CONVERGENCE_LEDGER_CHANGED")
    references = []
    outputs = {}
    order = _order(record)
    for ordinal, name in enumerate(order[:position]):
        events = [event for event in ledger if (event["kind"], event["node"], event["visit"]) == ("commit", name, 1)]
        _require(len(events) == 1, "CONVERGENCE_RECEIPT_REQUIRED")
        event = events[0]
        entry = core._catalog_entry(index, name)
        row = index["nodes"].get(core._node_key(name, 1), {})
        _require(entry and entry["depth"] == 0 and entry["kind"] == "business" and entry["task"] == "main"
                 and event["trace_id"] == record["trace_id"] and event["status"] == "PASS"
                 and row.get("status") == "COMMITTED" and row.get("cache_sha256") == event["cache_sha256"]
                 and (not references or event["sequence"] == references[-1]["sequence"] + 1),
                 "CONVERGENCE_RECEIPT_CHANGED")
        raw = store.read_bytes(core._cache_path_for(store, index, entry, 1))
        _require(sha256_bytes(raw) == event["cache_sha256"], "CONVERGENCE_RECEIPT_CHANGED")
        receipt = strict_loads(raw.decode("utf-8"))
        _require(receipt["node"] == name and receipt["visit"] == 1 and not receipt["continuations"]
                 and receipt["payload"]["status"] == "PASS"
                 and receipt["machine"]["trace_id"] == record["trace_id"]
                 and receipt["machine"].get(KEY) == _marker(index, ordinal, order, references),
                 "CONVERGENCE_RECEIPT_CHANGED")
        references = [*references, {key: event[key] for key in ("node", "sequence", "entry_hash", "cache_sha256")}]
        outputs[name] = receipt["payload"]["output"]
    return references, outputs


def _basis(store, index, record, *, try_child_lock=False):
    position = _position(index, record)
    order = _order(record)
    _require(position == len(order) - 2, "CONVERGENCE_BOTH_REQUIRED")
    references, outputs = _prior(store, index, record, position)
    branches = record["shape"]["branches"]
    if record.get("independent"):
        from . import native_join_children

        arrival, receipts = native_join_children.ordered(store, index, record, try_lock=try_child_lock)
        return _marker(index, position, order, references) | {
            "authored_order": branches, "actual_order": arrival, "independent_children": receipts,
            "output": {"results": [row["output"] for row in receipts]},
        }
    return _marker(index, position, _order(record), references) | {
        "authored_order": branches, "actual_order": [row["node"] for row in references[1:]],
        "output": {"results": [outputs[name] for name in branches]},
    }


def read_basis(store):
    with store.inspection_lock():
        index = store.read_index()
        record = bound(store, index)
        _require(record is not None, "CONVERGENCE_OWNER_REQUIRED")
        return _basis(store, index, record)


def _guard_hsaw_continuation(index, current):
    gate = index["gate"]
    _require(not (gate.get("node") == current and gate.get("source") == "hsaw_doubt" and gate.get("answered_at")),
             "CONVERGENCE_CONTINUATION_UNSUPPORTED")


def guard_serve(store, index, *, agent_ticket=None):
    record = bound(store, index, agent_ticket=agent_ticket)
    if record is None or index["run_state"] != "RUNNING":
        return
    current = (index.get("current") or {}).get("name")
    if current not in _order(record)[:-1]:
        return
    _guard_hsaw_continuation(index, current)
    if current == record["shape"]["sync"]:
        _basis(store, index, record)
    elif current in record["shape"]["branches"]:
        _prior(store, index, record, _position(index, record))


def guard_payload(store, index, payload):
    if KEY not in index:
        return
    record = bound(store, index)
    current = (index.get("current") or {}).get("name")
    if current not in _order(record)[:-1]:
        return
    _guard_hsaw_continuation(index, current)
    _position(index, record)
    _require(not any(payload.get(key) for key in ("gate", "module_control", "revisit", "vars", "target_aiap_dir"))
             and not payload.get("user_messages") and not any(payload["evidence"].values()),
             "CONVERGENCE_PURE_OCCURRENCE_REQUIRED")


def transition(store, index, program, entry, payload):
    if KEY not in index:
        return None
    record = bound(store, index)
    position = _position(index, record)
    order = _order(record)
    if position >= len(order) - 1:
        return None
    source = (program.dir / program.entry_file).resolve()
    _require(_topology(program, record["shape"]["fork"]) == record["shape"] and str(source) == record["entry_path"]
             and program.entry.source_sha256 == record["source_sha256"] and entry["name"] == order[position]
             and stop_state.stop_fence(store.cache_dir) is None,
             "CONVERGENCE_OCCURRENCE_CHANGED")
    guard_payload(store, index, payload)
    if not record.get("independent") and payload["status"] == "FAIL" and position in (1, 2):
        _require(not payload.get("next_hint"), "CONVERGENCE_BRANCH_HINT")
        references, _ = _prior(store, index, record, position)
        return _marker(index, position, order, references, failed=True)
    _require(payload["status"] == "PASS", "CONVERGENCE_BRANCH_STATUS")
    if record.get("independent"):
        authored_successor = order[position + 1]
    else:
        authored_successor = order[1] if position == 0 else order[3] if position in (1, 2) else order[4]
    _require(payload.get("next_hint") in (None, authored_successor), "CONVERGENCE_BRANCH_HINT")
    if position == len(order) - 2:
        from . import engine_core as core
        proof = _basis(store, index, record)
        _require(core._canon_json(payload["output"]) == core._canon_json(proof["output"]), "CONVERGENCE_OUTPUT_CHANGED")
        return proof
    references, _ = _prior(store, index, record, position)
    return _marker(index, position, order, references)


def advance(index, entry, transition_record):
    from . import engine_core as core

    next_entry = core.program_loader.business_entry(transition_record["next"], entry["ordinal"] + 1)
    core._splice(index, entry["ordinal"], [next_entry], drop_planned=True)
    core._set_current(index, next_entry["name"])
