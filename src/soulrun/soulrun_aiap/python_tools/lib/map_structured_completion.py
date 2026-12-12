"""Read one original ordinary structured child and settle its native parent."""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, asdict
import os
import re
from pathlib import Path

from . import aisp_entry, fault_reentry, map_first_dispatch as first, map_item_launch, program_guard, tool_faults
from .run_store import RunStore, _regular_path, dumps, sha256_bytes, strict_loads


_SCOPED_CHILDREN = ContextVar("structured_map_owned_children", default=None)
_HASH = re.compile(r"[a-f0-9]{64}")
_INTENT = re.compile(r"[a-f0-9]{16}\.json")
_WORK = {"name": "Work", "visit": 1}
_REPORT = {"name": "Engine.execute-report", "visit": 1}
_FINAL = {"name": "Engine.final-answer", "visit": 1}


@dataclass(frozen=True)
class OwnedChild:
    parent_cache: Path
    claim: Path
    claim_sha256: str
    launch: Path
    launch_sha256: str
    cache: Path
    source: Path
    source_sha256: str
    trace_id: str
    session_id: str
    input_sha256: str


@contextmanager
def permit_original_children(parent_cache, children):
    token = _SCOPED_CHILDREN.set((parent_cache, children))
    try:
        yield
    finally:
        _SCOPED_CHILDREN.reset(token)


def _require(ok, code):
    if not ok:
        raise first.FirstDispatchError(code)


def _native_bytes(store, path):
    reader = aisp_entry._read_windows if os.name == "nt" else aisp_entry._read_posix
    try:
        parts = aisp_entry._components(path.relative_to(store.cache_dir).as_posix())
        return reader(store.cache_dir,parts,64 * 1024)
    except (aisp_entry.AispEntryError,OSError,ValueError) as exc:
        raise first.FirstDispatchError("MAP_STRUCTURED_CHILD_EVIDENCE_CHANGED") from exc


def _native_object(store, path):
    raw = _native_bytes(store,path)
    obj = strict_loads(raw.decode("utf-8"))
    _require(type(obj) is dict, "MAP_STRUCTURED_CHILD_EVIDENCE_CHANGED")
    return obj, sha256_bytes(raw)


def _owner(store, consumer):
    scope = _SCOPED_CHILDREN.get()
    child = scope[1].get(first._key(consumer)) if scope and scope[0] == store.cache_dir else None
    _require(type(child) is OwnedChild and child.parent_cache == store.cache_dir,
             "MAP_STRUCTURED_CHILD_OWNER_REQUIRED")
    return child


def _original_work_request(store, core, child, record, work_path):
    directory = store.cache_dir / "_commit_intents"
    _require(directory.is_dir() and not directory.is_symlink(), "MAP_STRUCTURED_CHILD_INTENT_MISSING")
    paths = [path for path in directory.iterdir() if _INTENT.fullmatch(path.name)]
    _require(len(paths) <= 8, "MAP_STRUCTURED_CHILD_INTENT_MISSING")
    rows = [(path, *_native_object(store, path)) for path in paths]
    matches = [(path, row, pin) for path, row, pin in rows if row.get("progress_mark", {}).get("node") == "Work"]
    _require(len(matches) == 1, "MAP_STRUCTURED_CHILD_INTENT_MISSING")
    path, row, pin = matches[0]
    observation = row["write_observation"]
    request = observation["request"]
    transition = observation["forward_commit"]
    raw_record = dict(payload=record["payload"], machine=record["machine"], gate_answer=record.get("gate_answer"))
    canonical = dumps({key: value for key, value in row.items() if key != "sha256"}).encode()
    progress = {"node":"Work", "visit":1, "completed":2}
    _require(row["schema_version"] == 1 and row["owner"] == "execute_engine_commit_intent"
             and row["operation_id"] == path.stem and row["sha256"] == sha256_bytes(canonical)
             and row["trace_id"] == child.trace_id and row["session_id"] == child.session_id
             and row["progress_mark"] == progress and observation["tool"] == "node_commit"
             and request["node"] == "Work" and request["agent_ticket"] is None and not request["interpretation"]
             and transition["node"] == "Work" and transition["visit"] == 1
             and transition["identity"]["progress_mark"] == progress
             and transition["before_cache_sha256"] == "ABSENT"
             and transition["cache_ref"] == work_path.relative_to(store.cache_dir).as_posix()
             and transition["last_sha256"] == sha256_bytes(dumps(raw_record).encode()),
             "MAP_STRUCTURED_CHILD_INTENT_CHANGED")
    original = fault_reentry.original_request(store, {"write_observation":observation})
    _require(original is not None, "MAP_STRUCTURED_CHILD_INTENT_MISSING")
    proposal = strict_loads(store.read_bytes(store.cache_dir / original["payload_ref"]).decode("utf-8"))
    _require(type(proposal) is dict and proposal["status"] == "PASS" and proposal["node"] == "Work",
             "MAP_STRUCTURED_CHILD_INTENT_CHANGED")
    return proposal, original["payload_sha256"], pin


def _verify_terminal(child, origin):
    from . import engine_core as core

    _require(_regular_path(child.cache / "_index.json"), "MAP_STRUCTURED_CHILD_EVIDENCE_CHANGED")
    store = RunStore(child.cache)
    with store.lock():
        index, final_index_pin = _native_object(store, store.index_path)
        _require(index.get("run_state") == "COMPLETED"
                 and (index.get("run_termination") or {}).get("kind") == "success",
                 "MAP_STRUCTURED_CHILD_NOT_COMPLETED")
        _require(index["trace_id"] == child.trace_id and index["session_id"] == child.session_id
                 and index["engine_build_sha256"] == program_guard.current_build_digest()
                 and index["completed"][-3:] == [_WORK, _REPORT, _FINAL] and len(index["completed"]) == 5
                 and not index["call_stack"] and not index["gate"]["history"],
                 "MAP_STRUCTURED_CHILD_EVIDENCE_CHANGED")
        run_input, _ = _native_object(store, store.cache_dir / "_run_input.json")
        binding = run_input["map_item_launch"]
        _require(index["map_item_launch_sha256"] == child.input_sha256 == sha256_bytes(dumps(binding).encode())
                 and binding["origin"] == origin and binding["trace_id"] == child.trace_id
                 and binding["author_sha256"] == child.source_sha256
                 and sha256_bytes(map_item_launch.canonical(binding["value"])) == origin["item_sha256"]
                 and run_input["program_binding_policy"] == 1,
                 "MAP_STRUCTURED_CHILD_INPUT_CHANGED")
        program = core._load_routed_program(run_input)
        _require(program and (program.dir / program.entry_file).resolve() == child.source
                 and program.entry.source_sha256 == child.source_sha256
                 and _regular_path(child.source) and sha256_bytes(child.source.read_bytes()) == child.source_sha256,
                 "MAP_STRUCTURED_CHILD_AUTHOR_CHANGED")
        entry = core._catalog_entry(index, "Work")
        work_path = core._cache_path_for(store,index,entry,1)
        work, work_sha256 = _native_object(store, work_path)
        ledger = core._read_ledger(store)
        rows = [row for row in ledger if row.get("node") == "Work" and row["kind"] == "commit"]
        _require(work["node"] == "Work" and work["visit"] == 1 and work["kind"] == "business"
                 and work["payload"]["status"] == "PASS" and work.get("gate_answer") is None
                 and not work.get("continuations") and not core.ledger_errors(ledger)
                 and ledger[-1]["kind"] == "final" and len(rows) == 1
                 and rows[0]["visit"] == 1 and rows[0]["trace_id"] == child.trace_id and rows[0]["status"] == "PASS"
                 and rows[0]["cache_sha256"] == work_sha256 == index["nodes"]["Work"]["cache_sha256"]
                 and work["machine"]["map_item_launch"] == map_item_launch.witness(binding),
                 "MAP_STRUCTURED_CHILD_WORK_CHANGED")
        final_sha = sha256_bytes(_native_bytes(store,store.cache_dir / "_final_user_answer.txt"))
        _require(final_sha == index["final_answer_sha256"] == ledger[-1]["final_answer_sha256"],
                 "MAP_STRUCTURED_CHILD_FINAL_ANSWER_CHANGED")
        proposal, proposal_sha256, intent_sha256 = _original_work_request(store,core,child,work,work_path)
        output = work["payload"].get("output")
        mark = work["machine"].get("typed_mapped_output")
        mapping = core._view_for(program,entry)["reserved"].get("output_mapping")
        if mapping is None:
            _require(mark is None and output == {} and proposal.get("output") == {},
                     "MAP_STRUCTURED_CHILD_OUTPUT_UNPROVEN")
            cell = {"status":"no_value"}
        else:
            expected = [binding["value"], None]
            _require(mapping == "iterator_result" and type(output) is list and
                     map_item_launch.canonical(output) == map_item_launch.canonical(expected)
                     and map_item_launch.canonical(proposal["output"]) == map_item_launch.canonical(output)
                     and map_item_launch.canonical(index["context"][mapping]) == map_item_launch.canonical(output)
                     and mark == {"mapping":mapping, "source_sha256":child.source_sha256, "value_type":"array",
                                  "value_sha256":sha256_bytes(dumps(output).encode())},
                     "MAP_STRUCTURED_CHILD_OUTPUT_UNPROVEN")
            cell = {"status":"value", "value":output}
        return dict(child_trace=child.trace_id, child_session=child.session_id, work_sha256=work_sha256,
                    final_index_sha256=final_index_pin, final_answer_sha256=final_sha,
                    terminal_ledger_hash=ledger[-1]["entry_hash"],
                    work_ledger_hash=rows[0]["entry_hash"], proposal_sha256=proposal_sha256,
                    work_intent_sha256=intent_sha256, cell=cell)


def _verified_locked(store, index, consumer):
    child = _owner(store,consumer)
    _, accepted, observation, identity = first._inspect_locked(store,index,consumer)
    _require(accepted.item_count == 1 and observation.item_error_policy == "fail",
             "MAP_STRUCTURED_CHILD_EVIDENCE_CHANGED")
    claim, claim_pin = _native_object(store,child.claim)
    launch, launch_pin = _native_object(store,child.launch)
    item, = strict_loads(accepted.value_json.decode("utf-8"))
    _require(type(item) is dict and claim_pin == child.claim_sha256 and launch_pin == child.launch_sha256
             and launch["claim_sha256"] == claim_pin and launch["child_trace"] == child.trace_id
             and launch["session_id"] == child.session_id and launch["structured_input_sha256"] == child.input_sha256
             and claim["activation"] == identity and claim["author_sha256"] == child.source_sha256
             and claim["author_path"] == child.source.as_posix() and claim["session_id"] == child.session_id,
             "MAP_STRUCTURED_CHILD_EVIDENCE_CHANGED")
    expected = dict(parent_trace=consumer.trace_id,parent_node=consumer.node,parent_visit=consumer.visit,
                    position=0,producer_sha256=accepted.producer.cache_sha256,producer_ledger_sha256=accepted.ledger_entry_hash,
                    collection_sha256=accepted.collection_sha256,
                    item_sha256=sha256_bytes(map_item_launch.canonical(item)),item_type="object")
    _require(claim["origin"] == expected, "MAP_STRUCTURED_CHILD_EVIDENCE_CHANGED")
    terminal = _verify_terminal(child, {**expected, "claim_sha256":claim_pin})
    return claim_pin, accepted.collection_sha256, identity, dict(terminal=terminal, claim_sha256=claim_pin, launch_sha256=launch_pin)


def _path(store, consumer):
    return store.cache_dir / f"_map_bounded_child.{first._key(consumer)}.terminal.json"


def settlement_locked(store, index, consumer, pin):
    _require(type(pin) is str and _HASH.fullmatch(pin), "MAP_STRUCTURED_CHILD_TERMINAL_PIN_REQUIRED")
    claim_pin, collection_sha, identity, record = _verified_locked(store,index,consumer)
    retained, actual = _native_object(store,_path(store,consumer))
    _require(actual == pin and retained == record, "MAP_STRUCTURED_CHILD_TERMINAL_CHANGED")
    return dict(schema_version=1, consumer=asdict(consumer), activation_sha256=identity, collection_sha256=collection_sha,
                item_count=1, claim_sha256=claim_pin, receipt_sha256=pin, passed=True, terminal_positions=[0],
                item_outcomes=[True],item_error_policy="fail",private_cells=[record["terminal"]["cell"]],
                second_claim_sha256=None,second_receipt_sha256=None,structured_child_sha256=pin)


def settle(store, consumer):
    with store.lock():
        index = store.read_index()
        tool_faults.require_clear(store.cache_dir,index)
        _, _, _, record = _verified_locked(store,index,consumer)
        path = _path(store,consumer)
        if path.exists() or path.is_symlink():
            retained, pin = _native_object(store,path)
            _require(retained == record, "MAP_STRUCTURED_CHILD_TERMINAL_CHANGED")
        else:
            pin = first._write_exclusive(path,record)
        proof = settlement_locked(store,index,consumer,pin)
        return first._commit_settlement_locked(store,index,consumer,proof,None)
