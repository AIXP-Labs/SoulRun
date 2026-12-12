"""Machine receipt for one explicitly bound subgraph completion.

The engine owns the call record and selected terminal. A proposal contributes
only the completion value; it never supplies the frame identity or receipt.
"""

from copy import deepcopy
import json
import re

from .aisop_parse import STEP_KEY_RE
from .run_store import _regular_path, _write_guard, dumps, sha256_bytes, strict_loads


_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
_GRAPH_NODE = re.compile(r"\w+\Z")
_SEGMENT = r"\w[\w.-]*"
_QUALIFIED = re.compile(rf"{_SEGMENT}(?:/{_SEGMENT})*\Z")
_HASH = re.compile(r"[0-9a-f]{64}\Z")
_OUTCOMES = frozenset(("PASS", "DEGRADED", "FAIL", "CANCELLED"))


class CompletionError(ValueError):
    """No matching accepted completion can authorize this caller occurrence."""


def _canonical(value) -> bytes:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
        raise CompletionError("A module completion must use plain JSON values.") from exc


def _digest(value) -> str:
    return sha256_bytes(_canonical(value))


def _run_identity(store, index) -> str:
    trace, start = index.get("trace_id"), index.get("started_at")
    if not isinstance(trace, str) or not trace or not isinstance(start, str) or not start:
        raise CompletionError("A completion requires the original run identity.")
    return _digest([str(store.cache_dir.resolve()), trace, start, index.get("session_id")])


def _positive_int(value):
    return type(value) is int and value > 0


def _identifier(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _qualified(node):
    return _identifier(_QUALIFIED, node) and not any(segment.endswith(".") for segment in node.split("/"))


def _node_key(node, visit):
    if not _qualified(node) or not _positive_int(visit):
        raise CompletionError("A completion requires a qualified node and positive visit.")
    return node if visit == 1 else f"{node}@v{visit}"


def _frame_fields(frame):
    return {key: frame.get(key) for key in ("parent", "parent_visit", "doc", "task", "ns", "dir")}


def bind_call(store, index, frame, *, step, receiver, source_sha256, terminals) -> dict:
    """Build the call identity before opening a frame, from the selected program graph.

    Each terminal name maps to whether it has authored work. The engine persists
    this identity with the parent module and frame.
    """
    parent, visit = frame.get("parent"), frame.get("parent_visit")
    _node_key(parent, visit)
    if (index.get("run_state") != "RUNNING" or index.get("current") != {"name": parent, "visit": visit}
            or frame.get("dir") != store.frame_dir_rel(parent)
            or not _qualified(frame.get("ns")) or "/" in frame["ns"]
            or any(not isinstance(frame.get(key), str) or not frame[key] for key in ("doc", "task"))
            or not _identifier(STEP_KEY_RE, step) or not _identifier(_IDENTIFIER, receiver)
            or not _identifier(_HASH, source_sha256)):
        raise CompletionError("The bound call does not match the current parent or program.")
    if (not isinstance(terminals, dict)
            or any(not _identifier(_GRAPH_NODE, node) or type(authored) is not bool
                   for node, authored in terminals.items())):
        raise CompletionError("The bound call has invalid terminal definitions.")
    return {"run": _run_identity(store, index), "frame": _frame_fields(frame),
            "step": step, "receiver": receiver, "source_sha256": source_sha256,
            "terminals": dict(terminals)}


def receipt_path(store, call):
    return store.cache_dir / f"_module_completion.{_digest(call)}.json"


def _require_lock(store):
    lock = _write_guard(store.index_path)
    if lock is None or lock.path != store.cache_dir / store.LOCK:
        raise CompletionError("Read or seal a module completion under its run lock.")


def _verify_parent(store, index, call):
    frame = call["frame"]
    parent, visit = frame["parent"], frame["parent_visit"]
    if call.get("run") != _run_identity(store, index):
        raise CompletionError("The module call belongs to a different run.")
    if index.get("run_state") != "RUNNING":
        raise CompletionError("A terminal or stopped run cannot authorize a resumed caller.")
    parent_record = index.get("nodes", {}).get(_node_key(parent, visit), {})
    module = parent_record.get("module") or {}
    if module.get("call_binding") != call or any(module.get(k) != frame[k] for k in ("doc", "task", "ns", "dir")):
        raise CompletionError("The module call differs from the parent occurrence binding.")
    return module


def _value_from(payload):
    variables = payload.get("vars", {})
    if not isinstance(variables, dict):
        raise CompletionError("A terminal payload has invalid node-local variables.")
    if "module_completion" not in variables:
        return {"present": False}
    completion = variables["module_completion"]
    if not isinstance(completion, dict) or set(completion) != {"value"}:
        raise CompletionError("The explicit completion envelope requires exactly one value member.")
    value = completion["value"]
    return {"present": True, "value": deepcopy(value), "value_sha256": _digest(value)}


def _input_bytes(store, path):
    if not _regular_path(path):
        raise CompletionError("A completion receipt or terminal cache is redirected.")
    try:
        return store.read_bytes(path)
    except FileNotFoundError as exc:
        raise CompletionError("A completion receipt or terminal cache is missing.") from exc


def _json_object(raw):
    try:
        record = strict_loads(raw.decode("utf-8"))
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise CompletionError("A completion receipt or terminal cache is not strict JSON.") from exc
    if not isinstance(record, dict):
        raise CompletionError("A completion receipt or terminal cache is not a JSON object.")
    return record


def _accepted_terminal(store, index, call, terminal, visit):
    frame = call["frame"]
    local = f"{frame['ns']}.{terminal}"
    node = f"{frame['parent']}/{local}"
    accepted = index.get("nodes", {}).get(_node_key(node, visit), {})
    digest = accepted.get("cache_sha256")
    catalog = next((entry for entry in index.get("catalog", []) if entry.get("name") == node), None)
    if catalog is None:
        catalog = index.get("catalog_history", {}).get(node, {})
    if (accepted.get("status") != "COMMITTED" or not _identifier(_HASH, digest)
            or not _positive_int(accepted.get("visit")) or accepted["visit"] != visit
            or accepted.get("parent") != frame["parent"] or not _positive_int(accepted.get("parent_visit"))
            or accepted.get("parent_visit") != frame["parent_visit"]
            or any(catalog.get(key) != value for key, value in
                   (("kind", "sub"), ("parent", frame["parent"]), ("doc", frame["doc"]),
                    ("task", frame["task"]), ("node", terminal)))):
        raise CompletionError("No accepted terminal cache matches this module occurrence.")
    path = store.sub_cache_path(frame["parent"], local, visit)
    raw = _input_bytes(store, path)
    if sha256_bytes(raw) != digest:
        raise CompletionError("The accepted terminal cache differs from its index digest.")
    record = _json_object(raw)
    if (record.get("node") != node or record.get("kind") != "sub"
            or not _positive_int(record.get("visit")) or record["visit"] != visit):
        raise CompletionError("The terminal cache identity differs from its accepted occurrence.")
    continuations = record.get("continuations", [])
    if not isinstance(continuations, list):
        raise CompletionError("The terminal cache has invalid continuation history.")
    latest = continuations[-1] if continuations else record
    payload = latest.get("payload") if isinstance(latest, dict) else None
    if not isinstance(payload, dict) or payload.get("node") != node or payload.get("status") != "PASS":
        raise CompletionError("Only the latest successful terminal proposal can complete this call.")
    return ({"node": node, "visit": visit, "cache_sha256": digest, "revision": len(continuations)},
            _value_from(payload))


def _receipt(store, index, call, outcome, terminal, terminal_visit):
    if not isinstance(outcome, str) or outcome not in _OUTCOMES:
        raise CompletionError("Unknown module completion outcome.")
    accepted, value = None, {"present": False}
    if outcome == "PASS":
        if not isinstance(terminal, str) or terminal not in call["terminals"]:
            raise CompletionError("Successful closure requires a terminal from the original graph.")
        if call["terminals"][terminal]:
            if not _positive_int(terminal_visit):
                raise CompletionError("The authored terminal must be accepted before closing the frame.")
            accepted, value = _accepted_terminal(store, index, call, terminal, terminal_visit)
        elif terminal_visit is not None:
            raise CompletionError("A terminal without work cannot supply an accepted completion.")
    elif terminal is not None or terminal_visit is not None:
        raise CompletionError("Failed, degraded or cancelled calls cannot claim a terminal value.")
    return {"schema_version": 1, "call": call, "outcome": outcome, "terminal": terminal,
            "terminal_visit": terminal_visit, "accepted": accepted, "completion": value}


def seal_locked(store, index, call, outcome, *, terminal=None, terminal_visit=None, recover=False):
    """Write once, or verify the identical orphan receipt during an index transition replay."""
    _require_lock(store)
    module = _verify_parent(store, index, call)
    frame = call["frame"]
    stack = index.get("call_stack", [])
    current = index.get("current", {})
    active = current.get("name")
    prefix = f"{frame['parent']}/{frame['ns']}."
    if (module.get("state") != "OPEN" or not stack
            or _frame_fields(stack[-1]) != frame or stack[-1].get("call_binding") != call
            or not isinstance(active, str) or not active.startswith(prefix)
            or "/" in active[len(prefix):] or not _positive_int(current.get("visit"))):
        raise CompletionError("Only the active bound frame can seal a module completion.")
    if terminal_visit is not None and current != {"name": prefix + str(terminal), "visit": terminal_visit}:
        raise CompletionError("The completion terminal is no longer the current occurrence.")
    receipt = _receipt(store, index, call, outcome, terminal, terminal_visit)
    path = receipt_path(store, call)
    if not _regular_path(path):
        raise CompletionError("The module completion receipt path is redirected.")
    if recover and store.exists_path(path):
        raw = _input_bytes(store, path)
        if raw != dumps(receipt).encode("utf-8"):
            raise CompletionError("The orphan module completion differs from its original terminal evidence.")
        return sha256_bytes(raw)
    return store.write_json_once(path, receipt)


def read_locked(store, index, call) -> dict:
    """Verify the closed receipt and its original cache for the current parent visit."""
    _require_lock(store)
    module = _verify_parent(store, index, call)
    frame = call["frame"]
    if (module.get("state") != "CLOSED" or
            index.get("current") != {"name": frame["parent"], "visit": frame["parent_visit"]}):
        raise CompletionError("Only the current parent occurrence can read its closed completion.")
    digest = module.get("completion_sha256")
    raw = _input_bytes(store, receipt_path(store, call))
    if not _identifier(_HASH, digest) or sha256_bytes(raw) != digest:
        raise CompletionError("The module completion receipt differs from its parent index digest.")
    receipt = _json_object(raw)
    outcome = receipt.get("outcome")
    expected = _receipt(store, index, call, outcome, receipt.get("terminal"), receipt.get("terminal_visit"))
    if outcome != module.get("status") or _canonical(receipt) != _canonical(expected):
        raise CompletionError("The module completion receipt does not match its original terminal evidence.")
    return deepcopy(receipt["completion"])
