"""A trusted host's current native state read from accepted RunStore output."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
import re

from . import accepted_map_collection, confirm_choice_policy, module_input_context, program_guard, stop_state
from .run_store import sha256_bytes, strict_loads


_ACTIVE = ContextVar("bound_native_state_get", default=None)
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
_UNUSABLE = frozenset(("null", "true", "false", "module_completion"))
_JSON_TYPE = {dict: "object", list: "array", str: "string", int: "integer",
              float: "number", bool: "boolean", type(None): "null"}


def _reject(suffix, message):
    from .engine_core import EngineError

    raise EngineError("STATE_GET_" + suffix, message, field="state_get")


@dataclass(frozen=True)
class BoundRead:
    cache_dir: Path
    trace: str
    session: str
    entry_path: Path
    source_sha256: str
    node: str
    visit: int
    step: str
    key: str
    receiver: str
    producer: accepted_map_collection.ProducerPin
    ledger_hash: str
    value_json: bytes

    def value(self):
        return strict_loads(self.value_json.decode("utf-8"))

    def witness(self):
        return {
            "schema_version": 1, "trace_id": self.trace, "node": self.node, "visit": self.visit,
            "step": self.step, "key": self.key, "receiver": self.receiver,
            "source_sha256": self.source_sha256, "value_sha256": sha256_bytes(self.value_json),
            "producer": {
                "node": self.producer.node, "visit": self.producer.visit,
                "cache_sha256": self.producer.cache_sha256, "ledger_entry_hash": self.ledger_hash,
            },
        }


def _identifier(text):
    return type(text) is str and _IDENTIFIER.fullmatch(text) and text not in _UNUSABLE


def _lookup(store, index, program, caller, key):
    from . import engine_core as core

    state = index["context"]
    proof = accepted_map_collection
    try:
        producer = proof._latest_producer(index, program, key)
    except proof.CollectionSourceError as exc:
        if key not in state:
            _reject("MISSING", "The current run has no accepted output for the literal state key.")
        raise core.EngineError("STATE_GET_PROOF_CHANGED", "The state origin is not an accepted native output.",
                               field="state_get") from exc
    if key not in state or type(state[key]) not in _JSON_TYPE:
        _reject("PROOF_CHANGED", "The state view does not match the accepted output shape.")
    try:
        value = module_input_context._read_source(
            store, index, program, caller, key,
            {"node": producer.node, "visit": producer.visit, "sha256": producer.cache_sha256,
             "type": _JSON_TYPE[type(state[key])]},
        )
        ledger_hash = proof._producer_ledger_hash(store, index, producer)
        encoded = module_input_context._canonical(value)
        if encoded == module_input_context._canonical(state[key]):
            return producer, ledger_hash, encoded
    except (module_input_context.HostInputError, proof.CollectionSourceError) as exc:
        raise core.EngineError("STATE_GET_PROOF_CHANGED", "The state cache or ledger is unverified.",
                               field="state_get") from exc
    _reject("PROOF_CHANGED", "The run state and accepted output differ.")


def bind(store, index, entry_path, node, visit):
    from . import engine_core as core

    program_guard.assert_run_version(index)
    if stop_state.stop_fence(store.cache_dir) is not None:
        _reject("STOPPED", "The original run is stopped.")
    if (type(node) is not str or type(visit) is not int or visit < 1
            or index["current"] != {"name": node, "visit": visit} or index["run_state"] != "RUNNING"
            or index["gate"]["state"] != "CLEAR" or index["call_stack"]):
        _reject("SCOPE", "The original active root occurrence is required.")
    entry = core._catalog_entry(index, node)
    caller = index["nodes"].get(core._node_key(node, visit)) or {}
    if not entry or entry["kind"] != "business" or entry["depth"] != 0 or caller.get("dispatch"):
        _reject("SCOPE", "An original inline root node is required.")
    run_input = core._read_run_input(store)
    program = core._load_routed_program(run_input) if run_input.get("program_binding_policy") == 1 else None
    if (not program or program.aisp_entry is not None or program.execution_loading_mode != "normal"
            or program.loading_mode != "normal" or program.entry.system.get("protocol") != "AISOP V1.0.0"
            or program.entry.system.get("flow_format") != "jsonflow"
            or (program.dir / program.entry_file).resolve(strict=True) != entry_path
            or "host_guarded_confirmation" in (program.runtime or {})
            or any(doc.requires_e3 for doc in program.docs.values())
            or core._declared_mode(program, entry) != "inline"):
        _reject("SCOPE", "The original normal AISOP JSON Flow program is required.")
    view = core._view_for(program, entry)
    steps = core._served_steps(entry, program)
    first = steps[0] if steps else {}
    call = first.get("sys") or {}
    if call.get("name") != "sys.state.get" or not call.get("valid"):
        _reject("UNSUPPORTED", "Expected a leading valid literal state read.")
    try:
        args = confirm_choice_policy.literal_string_arguments(call["args"])
    except ValueError:
        _reject("UNSUPPORTED", "The literal state key cannot be decoded.")
    if (view["module"] is not None or view["module_unresolved"] or view["reserved"] or view["gate_sources"]
            or call.get("name") != "sys.state.get" or first.get("mixed") or not args or len(args) != 1
            or not _identifier(args[0]) or not _identifier(call.get("store"))
            or any(step["mode"] != "natural_language" or step.get("assert") for step in steps[1:])):
        _reject("UNSUPPORTED", "Expected a leading literal state read and only natural-language remaining steps.")
    key, = args
    producer, ledger_hash, value_json = _lookup(store, index, program, caller, key)
    return BoundRead(store.cache_dir, index["trace_id"], index["session_id"], entry_path,
                     program.entry.source_sha256, node, visit, first["key"], key, call["store"],
                     producer, ledger_hash, value_json)


@contextmanager
def activate(read):
    token = _ACTIVE.set(read)
    try:
        yield
    finally:
        _ACTIVE.reset(token)


def is_active() -> bool:
    return _ACTIVE.get() is not None


def preflight(store, index, agent_ticket, *, committing=False):
    read = _ACTIVE.get()
    if read is None:
        return None
    if (agent_ticket is not None or store.cache_dir != read.cache_dir or index["trace_id"] != read.trace
            or index["session_id"] != read.session or index["current"] != {"name": read.node, "visit": read.visit}):
        _reject("SCOPE", "A state read cannot transfer to another run or occurrence.")
    if stop_state.stop_fence(store.cache_dir) is not None:
        _reject("STOPPED", "The original run is stopped.")
    # Allow the normal engine to present its HSAW pause without serving this data.
    if index["run_state"] == "WAITING_USER":
        return None
    if committing:
        from . import engine_core as core

        occurrence = index["nodes"].get(core._node_key(read.node, read.visit)) or {}
        if not occurrence.get("serves"):
            _reject("SCOPE", "Serve the original state-bound node before submitting it.")
    if bind(store, index, read.entry_path, read.node, read.visit) != read:
        _reject("PROOF_CHANGED", "The state read no longer matches its pinned original evidence.")
    return read


def attach(index, entry, visit, reply):
    read = _ACTIVE.get()
    if (read and index["run_state"] == "RUNNING" and index["gate"]["state"] == "CLEAR"
            and (entry["name"], visit) == (read.node, read.visit)):
        variables = reply["input_authority"].setdefault("node_local_bindings", {})
        variables[read.receiver] = read.value()
        reply["input_authority"]["native_state_get"] = read.witness()
        reply["payload_rules"].append("Use the Node-local value from the engine's native state read as this step's binding; "
                                      "record its exact JSON value in vars and supply no tool receipt for this step.")


def observed_step(index, entry, visit, payload):
    read = _ACTIVE.get()
    if (read is None or index["run_state"] != "RUNNING" or index["gate"]["state"] != "CLEAR"
            or (entry["name"], visit) != (read.node, read.visit)):
        return None
    if read.step not in payload["steps"]["done"]:
        if payload["status"] == "PASS" or read.receiver in (payload.get("vars") or {}):
            _reject("BINDING_MISMATCH", "A success must complete its original native state read.")
        return None
    variables = payload.get("vars") or {}
    try:
        reported = module_input_context._canonical(variables[read.receiver]) if read.receiver in variables else None
    except module_input_context.HostInputError:
        _reject("BINDING_MISMATCH", "The submitted local binding is not canonical JSON.")
    if reported != read.value_json:
        _reject("BINDING_MISMATCH", "The submitted local binding differs from the pinned state value.")
    if any(item.get("step") == read.step or str(item.get("sys_call", "")).startswith("sys.state.get")
           for item in payload["evidence"]["tool_calls"]):
        _reject("BINDING_MISMATCH", "A tool receipt cannot replace or duplicate this native state read.")
    return read
