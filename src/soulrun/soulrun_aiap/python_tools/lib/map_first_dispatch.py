"""Isolated native hand-off for one fixed pure map iterator."""
import base64
from contextlib import contextmanager
from copy import deepcopy
from contextvars import ContextVar
from dataclasses import asdict
import os
from pathlib import Path
import re
import subprocess
import sys

from . import accepted_map_collection as collection, aisop_parse, map_iterator_preflight as preflight, program_guard
from . import map_native_activation as activation
from .run_store import dumps, os_path, sha256_bytes, strict_loads


_SCOPE = ContextVar("native_map_first_probe", default=None)
_ASSERTION = re.compile(r"sys\.assert\('(current_item == (?:0|[1-9][0-9]{0,2}))'\)")
_OUTPUT_STEP = "Emit JSON null when current_item is 2, a one-item JSON array when it is 3, and no business output otherwise."
_DIGEST = re.compile(r"[a-f0-9]{64}")
_WORKER_SOURCE = Path(__file__).resolve().parents[4]
_MAX_RESPONSE = 8 * 1024
_RESPONSE_TIMEOUT = 15
_CLEANUP_DRAIN_TIMEOUT = 5
_CLEANUP_WAIT_TIMEOUT = 1
_WORKER_CODE = """
import sys
sys.path.insert(0, sys.argv[1])
from soulrun import host
host.engine("lib.map_first_dispatch")._worker_main()
"""


class FirstDispatchError(ValueError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


@contextmanager
def permit_probe(store, trace_id, source_sha256, *, entry_path=None):
    """Trusted local test owner only. This scope is neither serialized nor supplied in commits."""
    if type(trace_id) is not str or not trace_id or type(source_sha256) is not str or not _DIGEST.fullmatch(source_sha256):
        raise FirstDispatchError("MAP_OWNER_SCOPE_INVALID")
    token = _SCOPE.set((store.cache_dir, trace_id, source_sha256, entry_path))
    try:
        yield
    finally:
        _SCOPE.reset(token)


def admitted_driver(store, index, program):
    from . import map_parent_step

    scope = _SCOPE.get()
    if not program or scope is None or scope[:3] != (store.cache_dir, index["trace_id"], program.entry.source_sha256):
        return None
    if scope[3] is not None and (program.dir / program.entry_file).resolve() != scope[3]:
        return None
    if (program.aisp_entry is not None or len(program.docs) != 1
            or program.loading_mode != "normal" or program.execution_loading_mode != "normal"
            or program.entry.system.get("protocol") != "AISOP V1.0.0"
            or program.entry.requires_e3 or "host_guarded_confirmation" in (program.runtime or {})):
        return None
    nodes = (program.entry.tasks.get("main") or {}).get("nodes", {})
    authored = [(name, aisop_parse.split_function(fn)) for name, fn in program.entry.functions.items()
                if type(fn) is dict and "map" in fn]
    if len(authored) != 1:
        return None
    name, fn = authored[0]
    if name not in nodes or not map_parent_step.supports(fn["steps"], fn["reserved"]) or fn["extra"]:
        return None
    return name


def is_driver(program, entry):
    if not program or entry["kind"] != "business":
        return False
    definition = program.entry.functions.get(entry["name"])
    return isinstance(definition, dict) and "map" in definition


def publish_activation(store, index, program, entry, *, agent_ticket):
    """Run under the normal serve lock, leaving the actual driver active with no model steps."""
    from . import engine_core as ec, stop_state
    from .run_store import RunStore, now_iso

    fence = stop_state.stop_fence(store.cache_dir)
    if fence is not None:
        raise ec.EngineError(fence["code"], fence["message"])

    if (agent_ticket or admitted_driver(store, index, program) != entry["name"]
            or index["call_stack"] or index["gate"]["history"]):
        raise ec.EngineError("MAP_ISOLATED_OWNER_REQUIRED", "The isolated native driver requires its original host scope.")
    visit = index["current"]["visit"]
    state = index["nodes"].setdefault(ec._node_key(entry["name"], visit), RunStore.new_node_entry(visit))
    if state.get("dispatch") or state["status"] not in ("PLANNED", "ACTIVE"):
        raise ec.EngineError("MAP_ISOLATED_ACTIVATION_INVALID", "The original driver state is not eligible.")
    if state["status"] != "ACTIVE" or not state.get("serves"):
        state.update(status="ACTIVE", serves=1, ready_at=state.get("ready_at") or now_iso())
        ec._write_index(store, index)
    return {
        "schema_version": 1, "run": {"trace_id": index["trace_id"], "state": index["run_state"]},
        "node": {"name": entry["name"], "kind": "business", "visit": visit},
        "steps": [], "map_first_use": {"state": "awaiting_host", "position": 0},
    }


def _inspect_locked(store, index, consumer, *, required_concurrency=1, allow_item_limit=False):
    from . import dispatch_budget, engine_core as ec, gate_delivery, stop_state

    program_guard.assert_run_version(index)
    if (type(consumer) is not collection.CollectionConsumer or index["run_state"] != "RUNNING"
            or consumer.trace_id != index["trace_id"] or type(consumer.visit) is not int
            or index["current"] != {"name": consumer.node, "visit": consumer.visit}
            or index["call_stack"] or index["gate"]["history"]):
        raise FirstDispatchError("MAP_ACTIVATION_UNAVAILABLE")
    program = ec._load_routed_program(ec._read_run_input(store))
    if admitted_driver(store, index, program) != consumer.node:
        raise FirstDispatchError("MAP_ACTIVATION_UNAVAILABLE")
    if stop_state.stop_fence(store.cache_dir) is not None:
        raise FirstDispatchError("RUN_STOPPED_BY_HUMAN")
    if gate_delivery.current(store.cache_dir, index) or any(store.cache_dir.glob("_gate.q*.json")):
        raise FirstDispatchError("MAP_NATIVE_GATE_UNRESOLVED")
    entry = ec._catalog_entry(index, consumer.node)
    if required_concurrency is None:
        config = ec._view_for(program, entry)["reserved"].get("map")
        required_concurrency = config.get("concurrency", 1) if type(config) is dict else None
        if type(required_concurrency) is not int or required_concurrency not in (1, 2):
            raise FirstDispatchError("MAP_ITEM_LIMIT_EVIDENCE_CHANGED")
    if dispatch_budget.preflight(deepcopy(index), program, entry, store=store):
        raise FirstDispatchError("MAP_NATIVE_DISPATCH_BLOCKED")
    try:
        parent = activation.read_locked(store, index, program, consumer, required_concurrency=required_concurrency)
        accepted = collection._resolve_locked(store, index, consumer, parent.source_path,
                                              expected_producer=parent.predecessor)
        observation = preflight._observe(program.entry, parent.proposal, parent.source_path, accepted.value_json,
                                         allow_continuing_policies=True, allow_parent_mapping=True,
                                         required_concurrency=required_concurrency)
        if allow_item_limit and observation.diagnostic == "MAP_MAX_ITEMS_EXCEEDED":
            limit = program.entry.functions[consumer.node]["map"]["max_items"]
            if (type(limit) is not int or accepted.item_count <= limit
                    or observation.item_count != accepted.item_count or observation.collection_sha256 != accepted.collection_sha256
                    or accepted.ledger_entry_hash != parent.predecessor_ledger_hash or accepted.producer != parent.predecessor):
                raise FirstDispatchError("MAP_ITEM_LIMIT_EVIDENCE_CHANGED")
            identity = sha256_bytes(dumps({"activation":asdict(parent),"collection":accepted.collection_sha256,
                                           "available":accepted.item_count,"max_items":limit}).encode("utf-8"))
            return program, accepted, observation, identity
        if observation.result not in ("no_items", "syntax_ready"):
            raise FirstDispatchError(observation.diagnostic or "MAP_ITERATOR_UNAVAILABLE")
        if observation.result == "syntax_ready":
            identity = activation.bind_receipts(parent, accepted, observation).digest()
        else:
            if (accepted.item_count != 0 or accepted.value_json != b"[]"
                    or accepted.ledger_entry_hash != parent.predecessor_ledger_hash
                    or observation.collection_sha256 != accepted.collection_sha256):
                raise FirstDispatchError("MAP_EMPTY_RECEIPT_UNVERIFIED")
            identity = sha256_bytes(dumps({"activation": asdict(parent),
                                           "empty_collection": accepted.collection_sha256}).encode("utf-8"))
    except activation.MapActivationError as exc:
        code = "MAP_DRIVER_SCOPE_UNAVAILABLE" if exc.code == "MAP_NATIVE_DECLARATION_UNAVAILABLE" else exc.code
        raise FirstDispatchError(code) from exc
    return program, accepted, observation, identity


def _operation(program, observation, accepted, *, position=0):
    definition = aisop_parse.describe_function(observation.iterator, program.entry.functions[observation.iterator],
                                              program.entry.system["protocol"])
    steps = definition["steps"]
    if not steps or len(steps) > 2 or definition["gate_sources"]:
        raise FirstDispatchError("MAP_WORKER_OPERATION_UNAVAILABLE")
    explicit = steps[-1]["text"] == _OUTPUT_STEP
    assertion = steps[0] if len(steps) == 2 or not explicit else None
    if (len(steps) == 2 and not explicit) or (explicit and [step["key"] for step in steps] != [f"step{i}" for i in range(1, len(steps) + 1)]):
        raise FirstDispatchError("MAP_WORKER_OPERATION_UNAVAILABLE")
    expression = None
    if assertion:
        native = assertion.get("sys") or {}
        match = _ASSERTION.fullmatch(assertion["text"])
        if (not match or native.get("name") != "sys.assert" or not native.get("valid")
                or native.get("store") or assertion.get("assert") or assertion.get("mixed")):
            raise FirstDispatchError("MAP_WORKER_OPERATION_UNAVAILABLE")
        expression = match[1]
    values = strict_loads(accepted.value_json.decode("utf-8"))
    if type(position) is not int or not 0 <= position < len(values):
        raise FirstDispatchError("MAP_WORKER_ITEM_UNAVAILABLE")
    value = values[position]
    if type(value) is not int or not -999 <= value <= 999:
        raise FirstDispatchError("MAP_WORKER_ITEM_UNAVAILABLE")
    operation = {"expression": expression, "item": value, "step_sha256": sha256_bytes(steps[0]["text"].encode("utf-8"))}
    if explicit:
        operation["output_step"] = steps[-1]["text"]
    return operation


def _write_exclusive(path, value):
    raw = dumps(value).encode("utf-8")
    try:
        with open(os_path(path), "xb") as out:
            out.write(raw)
            out.flush()
            os.fsync(out.fileno())
    except FileExistsError as exc:
        raise FirstDispatchError("MAP_FIRST_ALREADY_CLAIMED") from exc
    if path.is_symlink() or path.read_bytes() != raw:
        raise FirstDispatchError("MAP_FIRST_RECEIPT_UNVERIFIED")
    return sha256_bytes(raw)


def _key(consumer):
    return sha256_bytes(dumps(asdict(consumer)).encode("utf-8"))


def _receipt_paths(store, consumer):
    key = _key(consumer)
    return tuple(store.cache_dir / f"_map_first.{key}.{kind}.json" for kind in ("claim", "result"))


def _claim(consumer, accepted, observation, identity, operation):
    claim = {
        "schema_version": 1, "consumer": asdict(consumer), "position": 0,
        "program_sha256": accepted.program_source_sha256, "producer": asdict(accepted.producer),
        "ledger_entry_hash": accepted.ledger_entry_hash, "source_path": accepted.source_path,
        "collection_sha256": accepted.collection_sha256, "item_sha256": observation.item_sha256,
        "iterator": observation.iterator, "step_sha256": operation["step_sha256"],
        "item_error_policy": observation.item_error_policy,
        "engine_build_sha256": program_guard.current_build_digest(), "activation_sha256": identity,
    }
    if "output_step" in operation:
        claim["output_step_sha256"] = sha256_bytes(operation["output_step"].encode("utf-8"))
    return claim


def dispatch_first(store, consumer):
    """Validate the actual first item, then allow one bounded process launch for its occurrence."""
    from . import tool_faults

    with store.lock():
        index = store.read_index()
        tool_faults.require_clear(store.cache_dir, index)
        program, accepted, observation, identity = _inspect_locked(store, index, consumer)
        if observation.result == "no_items":
            return {"state": "no_items", "launched": False}
        operation = _operation(program, observation, accepted)
        claim = _claim(consumer, accepted, observation, identity, operation)
        return _dispatch_first_locked(store, consumer, claim, operation)


def _dispatch_first_locked(store, consumer, claim, operation):
    claim_path, result_path = _receipt_paths(store, consumer)
    if result_path.exists() or result_path.is_symlink():
        raise FirstDispatchError("MAP_FIRST_ALREADY_CLAIMED")
    claim_sha = _write_exclusive(claim_path, claim)
    return _launch_once(result_path, claim_sha, operation, claim["engine_build_sha256"])


def _receipt_bytes(path):
    from . import aisp_entry

    reader = aisp_entry._read_windows if os.name == "nt" else aisp_entry._read_posix
    try:
        return reader(path.parent, aisp_entry._components(path.name), _MAX_RESPONSE)
    except (aisp_entry.AispEntryError, OSError, ValueError) as exc:
        raise FirstDispatchError("MAP_FIRST_RECEIPT_UNVERIFIED") from exc


def _verify_worker_receipt(claim_path, result_path, claim, receipt_sha, *, operation=None):
    if type(receipt_sha) is not str or not _DIGEST.fullmatch(receipt_sha):
        raise FirstDispatchError("MAP_FIRST_RECEIPT_PIN_REQUIRED")
    claim_raw = _receipt_bytes(claim_path)
    raw = _receipt_bytes(result_path)
    if (claim_raw != dumps(claim).encode("utf-8") or sha256_bytes(raw) != receipt_sha):
        raise FirstDispatchError("MAP_FIRST_RECEIPT_UNVERIFIED")
    result = strict_loads(raw.decode("utf-8"))
    claim_sha = sha256_bytes(claim_raw)
    typed = "output_step_sha256" in claim
    keys = {"schema_version", "claim_sha256", "launched", "pid", "exit_code", "responded", "assertion", "state",
            "stdout_sha256", "stderr_sha256"}
    if typed:
        keys.add("stdout_payload_b64")
    if (type(result) is not dict or raw != dumps(result).encode("utf-8")
            or set(result) != keys or type(result["schema_version"]) is not int or result["schema_version"] != (2 if typed else 1)
            or result["claim_sha256"] != claim_sha or result["launched"] is not True
            or result["responded"] is not True or type(result["pid"]) is not int or result["pid"] < 1
            or type(result["exit_code"]) is not int):
        raise FirstDispatchError("MAP_FIRST_RECEIPT_UNVERIFIED")
    cell = {"status": "no_value"}
    if typed:
        if (not operation or operation.get("output_step") != _OUTPUT_STEP or operation["step_sha256"] != claim["step_sha256"]
                or sha256_bytes(operation["output_step"].encode("utf-8")) != claim["output_step_sha256"]
                or sha256_bytes(dumps(operation["item"]).encode("utf-8")) != claim["item_sha256"]):
            raise FirstDispatchError("MAP_FIRST_RECEIPT_UNVERIFIED")
        reply = _typed_worker_reply(result["pid"], claim_sha, claim["engine_build_sha256"], operation)
        try:
            stdout = base64.b64decode(result["stdout_payload_b64"], validate=True)
        except (TypeError, ValueError) as exc:
            raise FirstDispatchError("MAP_FIRST_RECEIPT_UNVERIFIED") from exc
        if (stdout != dumps(reply).encode("utf-8") or result["assertion"] is not reply["assertion"]
                or result["stdout_payload_b64"] != base64.b64encode(stdout).decode("ascii")):
            raise FirstDispatchError("MAP_FIRST_RECEIPT_UNVERIFIED")
        delivered = strict_loads(stdout.decode("utf-8"))
        if "output" in delivered:
            cell = {"status": "value", "value": delivered["output"]}
        passed = delivered["assertion"] is not False
    else:
        if type(result["assertion"]) is not bool:
            raise FirstDispatchError("MAP_FIRST_RECEIPT_UNVERIFIED")
        passed = result["assertion"]
        stdout = dumps({"pid": result["pid"], "claim_sha256": claim_sha,
                        "engine_build_sha256": claim["engine_build_sha256"], "assertion": passed}).encode("utf-8")
    if (result["state"] != ("passed" if passed else "assertion_failed")
            or result["exit_code"] != (0 if passed else 3)
            or result["stdout_sha256"] != sha256_bytes(stdout) or result["stderr_sha256"] != sha256_bytes(b"")):
        raise FirstDispatchError("MAP_FIRST_RECEIPT_UNVERIFIED")
    return claim_sha, passed, cell if passed else None


def settlement_locked(store, index, consumer, receipt_sha, second_receipt_sha=None):
    """Recalculate proof from original position receipts and the still-current native parent."""
    from . import map_second_dispatch as second
    program, accepted, observation, identity = _inspect_locked(store, index, consumer)
    claim_sha = None
    second_claim_sha = None
    positions = []
    outcomes = []
    verified_values = []
    policy = observation.item_error_policy
    passed = True
    if accepted.item_count > 2 or (accepted.item_count != 2 and second_receipt_sha is not None):
        raise FirstDispatchError("MAP_FIRST_SETTLEMENT_SCOPE_UNAVAILABLE")
    if accepted.item_count == 0:
        if receipt_sha is not None or any(path.exists() or path.is_symlink() for path in _receipt_paths(store, consumer)):
            raise FirstDispatchError("MAP_EMPTY_RECEIPT_UNVERIFIED")
    else:
        operation = _operation(program, observation, accepted)
        claim = _claim(consumer, accepted, observation, identity, operation)
        claim_sha, passed, value = _verify_worker_receipt(*_receipt_paths(store, consumer), claim, receipt_sha, operation=operation)
        positions.append(0)
        outcomes.append(passed)
        verified_values.append(value)
        if accepted.item_count == 2:
            paths = second._next_paths(store, consumer)
            if passed or policy != "fail":
                if second_receipt_sha is None:
                    raise FirstDispatchError("MAP_FIRST_SETTLEMENT_SCOPE_UNAVAILABLE")
                operation = _operation(program, observation, accepted, position=1)
                next_claim = second._next_claim(claim, claim_sha, receipt_sha, operation)
                second_claim_sha, passed, value = _verify_worker_receipt(*paths, next_claim, second_receipt_sha, operation=operation)
                positions.append(1)
                outcomes.append(passed)
                verified_values.append(value)
            elif second_receipt_sha is not None or any(path.exists() or path.is_symlink() for path in paths):
                raise FirstDispatchError("MAP_SECOND_RECEIPT_UNEXPECTED")
    passed = all(outcomes) or policy != "fail"
    private_cells = None
    if passed:
        private_cells = []
        for outcome, value in zip(outcomes, verified_values, strict=True):
            if outcome:
                private_cells.append(value)
            elif policy == "skip":
                private_cells.append({"status": "skipped"})
            else:
                private_cells.append({"status": "error", "error": {"type": "assertion_error"}})
    return {"schema_version": 1, "consumer": asdict(consumer), "activation_sha256": identity,
            "collection_sha256": accepted.collection_sha256, "item_count": accepted.item_count,
            "claim_sha256": claim_sha, "receipt_sha256": receipt_sha, "passed": passed,
            "terminal_positions": positions, "item_outcomes": outcomes, "item_error_policy": policy,
            "private_cells": private_cells,
            "second_claim_sha256": second_claim_sha,
            "second_receipt_sha256": second_receipt_sha}


def settle_first(store, consumer, *, receipt_sha256=None, second_receipt_sha256=None, parent_receipt_sha256=None):
    """Commit a bounded isolated driver using its ordered host-pinned receipts."""
    from . import tool_faults

    with store.lock():
        index = store.read_index()
        tool_faults.require_clear(store.cache_dir, index)
        proof = settlement_locked(store, index, consumer, receipt_sha256, second_receipt_sha256)
        return _commit_settlement_locked(store, index, consumer, proof, parent_receipt_sha256)


def item_limit_failure_locked(store,index,consumer):
    """Recheck one excessive original collection before native error routing."""
    from . import map_paired_dispatch, map_parent_step

    program, accepted, observation, identity = _inspect_locked(
        store,index,consumer,required_concurrency=None,allow_item_limit=True)
    function = program.entry.functions[consumer.node]
    config = function["map"]
    limit = config.get("max_items")
    key = _key(consumer)
    pair_group,pair_paths = map_paired_dispatch._paths(store,consumer)
    paths = (*_receipt_paths(store,consumer),*store.cache_dir.glob(f"_map_bounded_child.{key}.*"),
             store.cache_dir / f"_map_bounded_child.{key}.json",pair_group,*pair_paths[0],*pair_paths[1],
             *map_parent_step._paths(store,consumer))
    pair = (config.get("concurrency") == 2 and limit == 2 and observation.item_error_policy == "collect"
            and set(function) in ({"map","output_mapping","step1","step2"},
                                    {"map","output_mapping","step1","step2","on_error"}))
    single = (set(function) <= {"map","on_error"} and type(limit) is int and 0 <= limit <= 1)
    if (observation.diagnostic != "MAP_MAX_ITEMS_EXCEEDED" or not (single or pair)
            or any(path.exists() or path.is_symlink() for path in paths)):
        raise FirstDispatchError("MAP_ITEM_LIMIT_EVIDENCE_CHANGED")
    return dict(schema_version=1,consumer=asdict(consumer),activation_sha256=identity,
                collection_sha256=accepted.collection_sha256,item_count=accepted.item_count,
                claim_sha256=None,receipt_sha256=None,passed=False,terminal_positions=[],item_outcomes=[],
                item_error_policy=observation.item_error_policy,private_cells=None,second_claim_sha256=None,
                second_receipt_sha256=None,item_limit_failure={"max_items":limit,"available":accepted.item_count})


def _commit_settlement_locked(store, index, consumer, proof, parent_receipt_sha256):
    from . import engine_core as ec, gate_delivery, map_parent_step, write_observation

    own = None if "item_limit_failure" in proof else map_parent_step.prepare_locked(
        store, index, consumer, proof, parent_receipt_sha256)
    run_input = ec._read_run_input(store)
    program = ec._load_routed_program(run_input)
    proof, terminal = map_parent_step.settlement_payload(program, consumer, proof, own)
    payload, _ = ec._payload_skeleton(consumer.node, [])
    payload.update(status=terminal['status'], steps=terminal['steps'], output=terminal['output'])
    if terminal['assertion_evidence']:
        payload['evidence']['sys_assert_results'] = terminal['assertion_evidence']
    payload["user_message"] = {"has": False, "items": [], "not_applicable": [],
                               "none_reason": "This isolated map occurrence has no user-facing result."}
    if terminal['status'] == 'PASS':
        payload.update(user_summary="The isolated map occurrence finished.",
                       explain="The original native map evidence was verified.")
    else:
        payload['error_type'] = terminal['error_type']
        if terminal['error_type'] == 'map_item_limit':
            payload.update(user_summary="The original map collection exceeded its item limit.",
                           explain="The source collection was verified before any iteration was claimed.")
        elif terminal['error_type'] == 'output_mapping_error':
            payload.update(user_summary="The mapped node produced no explicit result.",
                           explain="output_mapping_error: missing_output")
        else:
            failed = "The isolated map parent's assertion failed." if own and own['status'] == 'assertion_failed' else "The isolated map item's assertion failed."
            payload.update(user_summary=failed, explain="The original worker result recorded a failed assertion.")
    text = dumps(payload)
    with write_observation.suboperation("node_commit", store.cache_dir):
        write_observation.bind_request(node=consumer.node, agent_ticket=None, interpretation=False,
                                       payload_text=text, native_map_settlement=proof)
        result = ec._commit_locked(store, index, run_input, program, consumer.node, text,
                                   map_first_settlement=proof)
        gate_delivery.accepted(store, result)
        return result


def _start_worker(code):
    executable = sys.executable
    env = None
    if sys.platform == "win32" and sys.implementation.name == "cpython" and sys.prefix != sys.base_prefix:
        # As in multiprocessing.popen_spawn_win32, keep the venv but own the
        # interpreter process, not the redirector that would report a different PID.
        base = getattr(sys, "_base_executable", None)
        if not base or not Path(base).is_absolute() or not Path(executable).is_absolute():
            raise OSError("Missing absolute virtual environment interpreter path")
        if os.path.normcase(base) != os.path.normcase(executable):
            env = os.environ.copy()
            env["__PYVENV_LAUNCHER__"] = executable
            executable = base
    return subprocess.Popen([executable, "-I", "-B", "-X", "utf8", "-c", code, str(_WORKER_SOURCE)],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)


def _launch_once(result_path, claim_sha, operation, build):
    request = {"engine_build_sha256": build, "claim_sha256": claim_sha, "expression": operation["expression"], "item": operation["item"]}
    typed = "output_step" in operation
    if typed:
        request["output_step"] = operation["output_step"]
    inbound = dumps(request).encode("utf-8")
    result = dict(schema_version=2 if typed else 1, claim_sha256=claim_sha, launched=False, pid=None, exit_code=None,
                  responded=False, assertion=None, state="spawn_failed", stdout_sha256=None, stderr_sha256=None)
    try:
        worker = _start_worker(_WORKER_CODE)
    except OSError:
        _write_exclusive(result_path, result)
        return result
    result.update(launched=True, pid=worker.pid, state="worker_unverified")
    stdout, stderr, interruption = _collect_worker(worker, inbound, result)
    if result["state"] == "worker_unverified" and not stderr and len(stdout) <= _MAX_RESPONSE:
        try:
            reply = strict_loads(stdout.decode("utf-8"))
        except (ValueError, UnicodeError, RecursionError):
            reply = None
        if typed:
            expected = _typed_worker_reply(worker.pid, claim_sha, build, operation)
            passed = expected["assertion"] is not False
            result["stdout_payload_b64"] = base64.b64encode(stdout).decode("ascii")
            valid = stdout == dumps(expected).encode("utf-8") and worker.returncode == (0 if passed else 3)
        else:
            valid = (type(reply) is dict and set(reply) == {"pid", "claim_sha256", "engine_build_sha256", "assertion"}
                     and type(reply["pid"]) is int and reply["pid"] == worker.pid
                     and (reply["claim_sha256"], reply["engine_build_sha256"]) == (claim_sha, build)
                     and type(reply["assertion"]) is bool and worker.returncode == (0 if reply["assertion"] else 3))
            passed = valid and reply["assertion"]
        if valid:
            result.update(responded=True, assertion=reply["assertion"],
                          state="passed" if passed else "assertion_failed")
    _write_exclusive(result_path, result)
    if interruption is not None:
        raise interruption
    return result


def _collect_worker(worker, inbound, result):
    interruption = None
    try:
        stdout, stderr = worker.communicate(inbound, timeout=_RESPONSE_TIMEOUT)
    except subprocess.TimeoutExpired:
        result["state"] = "worker_timeout"
    except OSError:
        result["state"] = "worker_io_failed"
    except KeyboardInterrupt as exc:
        result["state"] = "worker_interrupted"
        interruption = exc
    else:
        _capture_worker(result, worker.returncode, stdout, stderr)
        return stdout, stderr, None

    # Popen still owns the original process handle. Never look up or reopen by PID.
    cleanup = {"trigger": result["state"], "termination": "not_requested",
               "streams": "unconfirmed", "exit_wait": "not_needed"}
    result["cleanup"] = cleanup
    try:
        if worker.poll() is None:
            worker.kill()
            cleanup["termination"] = "requested"
    except OSError:
        cleanup["termination"] = "request_failed"
    except KeyboardInterrupt as exc:
        cleanup["termination"] = "interrupted"
        interruption = interruption or exc
    try:
        stdout, stderr = worker.communicate(timeout=_CLEANUP_DRAIN_TIMEOUT)
        cleanup["streams"] = "collected"
    except (OSError, subprocess.TimeoutExpired):
        stdout = stderr = None
    except KeyboardInterrupt as exc:
        interruption = interruption or exc
        stdout = stderr = None
    exit_code = worker.returncode
    if exit_code is None:
        cleanup["exit_wait"] = "unconfirmed"
        try:
            exit_code = worker.wait(timeout=_CLEANUP_WAIT_TIMEOUT)
            cleanup["exit_wait"] = "confirmed"
        except (OSError, subprocess.TimeoutExpired):
            pass
        except KeyboardInterrupt as exc:
            interruption = interruption or exc
    if exit_code is None:
        result["state"] = "worker_exit_unconfirmed"
    _capture_worker(result, exit_code, stdout, stderr)
    return stdout, stderr, interruption


def _capture_worker(result, exit_code, stdout, stderr):
    result["exit_code"] = exit_code
    if stdout is not None:
        result["stdout_sha256"] = sha256_bytes(stdout)
    if stderr is not None:
        result["stderr_sha256"] = sha256_bytes(stderr)


def _typed_worker_reply(pid, claim_sha, build, operation):
    """Run the bounded authored output step only after any real assertion passes."""
    item = operation["item"]
    expression = operation["expression"]
    assertion = aisop_parse.eval_expression(expression, {"current_item": item}) if expression is not None else None
    result = {"pid": pid, "claim_sha256": claim_sha, "engine_build_sha256": build, "assertion": assertion}
    if assertion is not False:
        if item == 2:
            result["output"] = None
        elif item == 3:
            result["output"] = [item]
    return result


def _worker_main():
    request = strict_loads(sys.stdin.buffer.read(_MAX_RESPONSE + 1).decode("utf-8"))
    build = program_guard.current_build_digest()
    if type(request) is not dict:
        raise SystemExit(2)
    typed = "output_step" in request
    keys = {"engine_build_sha256", "claim_sha256", "expression", "item"}
    if typed:
        keys.add("output_step")
    if (set(request) != keys
            or request["engine_build_sha256"] != build or type(request["claim_sha256"]) is not str
            or not _DIGEST.fullmatch(request["claim_sha256"])
            or type(request["item"]) is not int or not -999 <= request["item"] <= 999):
        raise SystemExit(2)
    expression = request["expression"]
    if typed and request["output_step"] != _OUTPUT_STEP:
        raise SystemExit(2)
    if (not typed or expression is not None) and (type(expression) is not str
            or not re.fullmatch(r"current_item == (?:0|[1-9][0-9]{0,2})", expression)):
        raise SystemExit(2)
    if typed:
        reply = _typed_worker_reply(os.getpid(), request["claim_sha256"], build, request)
        sys.stdout.buffer.write(dumps(reply).encode("utf-8"))
        raise SystemExit(3 if reply["assertion"] is False else 0)
    value = aisop_parse.eval_expression(expression, {"current_item": request["item"]})
    if type(value) is not bool:
        raise SystemExit(2)
    reply = {"pid": os.getpid(), "claim_sha256": request["claim_sha256"],
             "engine_build_sha256": build, "assertion": value}
    sys.stdout.buffer.write(dumps(reply).encode("utf-8"))
    raise SystemExit(0 if value else 3)
