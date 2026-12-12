"""Settle an explicitly submitted, original native AISOP input or selection."""
from __future__ import annotations

import re

from . import confirm_choice_policy, confirm_clock, confirm_timeout_policy, dispatch_identity, engine_core as core, stop_state


CALLS = {"sys.io.input": "input", "sys.io.select": "select"}
END_REASONS = frozenset({"no_interface", "cancelled", "host_ended"})


def _require(condition, code, message):
    if not condition:
        raise core.EngineError(code, message, field="question_id")


def declaration(store, view, gate):
    """Bind a compatible, single literal call to the original local host."""
    adapter = confirm_clock.active_for(store.cache_dir)
    if adapter is None or not adapter.native_input:
        return None
    contract = _contract(view, gate)
    return {**contract, "domain": adapter.domain} if contract is not None else None


def _contract(view, gate):
    if (view is None or view["module"] or view["module_unresolved"]
            or view["unsupported_reserved"] or len(view["steps"]) != 1
            or any(value is not None for key, value in view["reserved"].items() if key != "on_error")
            or gate.get("conditional_reply")):
        return None
    step = view["steps"][0]
    call = step.get("sys") or {}
    kind = CALLS.get(call.get("name"))
    sources = [item for item in view["gate_sources"] if item["required"]]
    if (kind is None or step.get("mixed") or call.get("valid") is not True
            or len(sources) != 1 or sources[0]["source"] != "sys_io_call"
            or sources[0]["kind"] != kind or sources[0]["step"] != step["key"]):
        return None
    args = call["args"]
    slots = list(confirm_timeout_policy._argument_slots(args))
    receiver = call.get("store")
    if receiver is not None:
        _require(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", receiver) is not None
                 and receiver not in {"null", "true", "false"}, "INPUT_ARGUMENT_ERROR",
                 "The native result requires a portable receiver.")
    _require(confirm_choice_policy.same_literal_prompt(args, gate["question"]), "INPUT_ARGUMENT_ERROR",
             "The presented question must match the authored literal prompt.")
    if kind == "input":
        _require(len(slots) == 1 and confirm_choice_policy.literal_string_arguments(args) == [gate["question"]],
                 "INPUT_ARGUMENT_ERROR", "The native input requires exactly one literal prompt.")
        labels = []
    else:
        _require(len(slots) == 2 and re.match(r"\s*options\s*=", slots[1][0]) is not None,
                 "INPUT_ARGUMENT_ERROR", "The native selection requires a literal options array.")
        labels = []
    _require(bool(gate["options"]) and gate["options"][-1]["kind"] == "cancel", "INPUT_ARGUMENT_ERROR",
             "The independent refusal must follow the authored rows.")
    try:
        if kind == "select":
            labels = confirm_choice_policy.parse_selection(
                args, receiver, allow_empty=True, allow_repeated_labels=True)
        confirm_choice_policy.verify_menu(labels, gate["options"], allow_repeated_labels=True)
    except confirm_choice_policy.ChoiceError as exc:
        raise core.EngineError("INPUT_ARGUMENT_ERROR", str(exc), field="gate.options") from exc
    return {"kind": kind, "step": step["key"], "store": receiver, "labels": labels}


def _original(store, index, record):
    """Verify the original root program and immutable pause under the RunStore lock."""
    prepared = core._read_run_input(store)
    entry = core._catalog_entry(index, record["node"])
    _require(entry and entry["kind"] == "business" and entry["depth"] == 0 and entry.get("parent") is None
             and not index["call_stack"] and index["program"].get("execution_loading_mode") == "normal"
             and prepared.get("program_binding_policy") == 1 and prepared.get("routed")
             and not any(record.get(key) for key in ("guarded_confirmation", "hsaw", "conditional_reply", "confirmation_window")),
             "INPUT_EVIDENCE_CHANGED", "The original root occurrence changed.")
    program = core._load_routed_program(prepared)
    _require(program is not None and program.aisp_entry is None
             and program.entry.system.get("protocol") == "AISOP V1.0.0",
             "INPUT_EVIDENCE_CHANGED", "The original AISOP program is unavailable.")
    view = core._view_for(program, entry)
    pause = core._confirmation_retry_payload(store, index, entry, record)
    declared = _contract(view, pause["gate"])
    shown = _contract(view, record)
    native = record.get("native_input") or {}
    _require(declared is not None and declared == shown
             and {key: value for key, value in native.items() if key != "domain"} == declared
             and record.get("source") == "sys_io_call" and record.get("kind") == declared["kind"]
             and record["options"] == pause["gate"]["options"],
             "INPUT_EVIDENCE_CHANGED", "The original input prompt or options changed.")
    rows = core._read_ledger(store)
    pauses = [item for item in rows if item["kind"] == "pause" and item.get("question_id") == record["question_id"]]
    state = index["nodes"][core._node_key(record["node"], record["visit"])]
    _require(not core.ledger_errors(rows) and len(pauses) == 1 and pauses[0]["trace_id"] == index["trace_id"]
             and pauses[0]["node"] == record["node"] and pauses[0]["visit"] == record["visit"]
             and pauses[0]["cache_sha256"] == state["cache_sha256"]
             and pauses[0].get("native_input_sha256") == core._canonical_digest(native),
             "INPUT_EVIDENCE_CHANGED", "The original native pause evidence changed.")
    return entry, program, view, rows, pauses[0]["entry_hash"]


def _active(store, index, question_id, *, require_publication=True):
    _require(type(question_id) is str and index["run_state"] == "WAITING_USER"
             and index["gate"]["state"] == "WAITING_USER" and question_id == index["gate"]["question_id"],
             "INPUT_OCCURRENCE_MISMATCH", "The question is not the currently waiting native input.")
    record = store.read_json(store.gate_path(question_id))
    ticket = next((row for row in index["tickets"] if row["question_id"] == question_id), None)
    _require(record["question_id"] == question_id and ticket is not None and ticket["state"] == "READY"
             and index["current"] == {"name": record["node"], "visit": record["visit"]},
             "INPUT_OCCURRENCE_MISMATCH", "The original active input ticket changed.")
    native = record.get("native_input")
    adapter = confirm_clock.active_for(store.cache_dir)
    _require(type(native) is dict and adapter is not None and adapter.native_input and native.get("domain") == adapter.domain,
             "INPUT_HOST_REQUIRED", "This input requires the original bound local host.")
    _require(stop_state.stop_fence(store.cache_dir) is None,
             "INPUT_WAIT_STOPPED", "A whole-run Stop fences this input.")
    _require((not require_publication or not core._unshown_stop(store, index, record))
             and not core.program_guard.record(store, index)
             and not dispatch_identity.record(store, index) and not core.dispatch_budget.record(store, index)
             and not any((state.get("dispatch") or {}).get("state") in ("ISSUED", "CLAIMED")
                         for state in index["nodes"].values()),
             "INPUT_WAIT_STOPPED", "Another native operation owns this occurrence.")
    return record, ticket


def _offer(store, index, record):
    question_id = record["question_id"]
    _require(re.fullmatch(r"q[0-9]{1,16}-[0-9a-f]{8}", question_id),
             "INPUT_HOST_INPUT_MISMATCH", "The native input question id is invalid.")
    try:
        menu, raw = core._read_original_wait_menu(store, question_id)
        expected = core.render.menu_block(record, user_language=index.get("user_language"))
    except (core.RunStoreError, OSError, ValueError) as exc:
        raise core.EngineError("INPUT_HOST_INPUT_MISMATCH", "The published original input is unavailable.") from exc
    _require(menu == expected, "INPUT_HOST_INPUT_MISMATCH", "The published original input differs from its native record.")
    prompt = {"question": record["question"], "kind": record["kind"], "options": record["options"]}
    witness = {"trace_id": index["trace_id"], "question_id": question_id, "node": record["node"],
               "visit": record["visit"], "kind": record["kind"], "menu_sha256": core.sha256_bytes(raw),
               "prompt_sha256": core._canonical_digest(prompt)}
    return {**prompt, "menu": menu, "witness": witness}


def _matches(witness, expected):
    return type(witness) is dict and type(witness.get("visit")) is int and witness == expected


def _bound_witness(index, record, original, *, allow_pending=False):
    rows = original[3]
    receipts = [row for row in rows if row["kind"] == "native_input_witness"
                and row.get("question_id") == record["question_id"]]
    witness = record.get("native_input_host_binding")
    _require(len(receipts) <= 1, "INPUT_EVIDENCE_CHANGED", "The original input witness was recorded twice.")
    if receipts:
        receipt = receipts[0]
        _require(_matches(witness, receipt.get("witness")) and receipt["trace_id"] == index["trace_id"]
                 and receipt["node"] == record["node"] and receipt["visit"] == record["visit"]
                 and receipt.get("pause_hash") == original[4]
                 and receipt["at"] == record.get("native_input_ready_at")
                 and receipt["delivered_at"] == record.get("delivered_at"),
                 "INPUT_EVIDENCE_CHANGED", "The original input witness receipt changed.")
    else:
        _require(witness is None or allow_pending,
                 "INPUT_EVIDENCE_CHANGED", "The original input witness receipt was not completed.")
    return witness, bool(receipts)


def _failure_record(record, original):
    receipts = [row for row in original[3] if row["kind"] == "native_input_failure"
                and row.get("question_id") == record["question_id"]]
    result = record.get("native_input_failure") or {}
    _require(not receipts or (len(receipts) == 1 and bool(result)
                              and all(receipts[0].get(key) == value for key, value in result.items())
                              and receipts[0].get("host_input") == result.get("host_input")),
             "INPUT_EVIDENCE_CHANGED", "The original terminal input receipt changed.")
    return result


def _verify_host_input(store, index, record, original, host_input, *, may_bind=False, allow_pending=False):
    bound, published = _bound_witness(index, record, original, allow_pending=allow_pending)
    failure = _failure_record(record, original)
    expected = bound if bound is not None else failure.get("host_input")
    if host_input is None:
        _require(expected is None, "INPUT_HOST_INPUT_REQUIRED", "Use the original native input witness for this operation.")
        return None, published
    if expected is None:
        _require(may_bind and not record.get("native_input_ready_at") and not failure,
                 "INPUT_HOST_INPUT_MISMATCH", "An already opened local wait cannot gain a Host witness.")
    else:
        _require(_matches(host_input, expected), "INPUT_HOST_INPUT_MISMATCH", "The original input witness changed.")
    offer = _offer(store, index, record)
    _require(_matches(host_input, offer["witness"]),
             "INPUT_HOST_INPUT_MISMATCH", "The witness does not name the current native input.")
    return offer["witness"], published


def inspect_offer(cache_dir, question_id):
    """Read the native offer without enabling or settling the interaction."""
    store = core.RunStore(cache_dir)
    with store.inspection_lock():
        index = store.read_index()
        core.program_guard.assert_run_version(index)
        record, _ = _active(store, index, question_id, require_publication=False)
        original = _original(store, index, record)
        _require(not record.get("answered_at") and not _failure_record(record, original),
                 "INPUT_ALREADY_SETTLED", "The original input already ended.")
        bound, _ = _bound_witness(index, record, original, allow_pending=True)
        _require(bound is not None or not record.get("native_input_ready_at"),
                 "INPUT_HOST_INPUT_MISMATCH", "An already opened local wait cannot gain a Host witness.")
        offer = _offer(store, index, record)
        _require(bound is None or _matches(bound, offer["witness"]),
                 "INPUT_HOST_INPUT_MISMATCH", "The original input witness changed.")
        return offer


def ready(cache_dir, question_id, *, host_input=None):
    store = core.RunStore(cache_dir)
    with store.lock():
        index = store.read_index()
        core.program_guard.assert_run_version(index)
        record, _ = _active(store, index, question_id, require_publication=host_input is None)
        original = _original(store, index, record)
        _require(not record.get("answered_at") and not record.get("native_input_failure"),
                 "INPUT_ALREADY_SETTLED", "The original input already ended.")
        witness, published = _verify_host_input(store, index, record, original, host_input,
                                                may_bind=True, allow_pending=True)
        recorded, indexed = record.get("delivered_at"), index["gate"].get("delivered_at")
        _require(not (recorded and indexed and recorded != indexed),
                 "INPUT_EVIDENCE_CHANGED", "The gate and index disagree on original delivery.")
        delivered = recorded or indexed or core.now_iso()
        if not record.get("native_input_ready_at"):
            record.update(delivered_at=delivered, native_input_ready_at=core.now_iso())
            if witness is not None:
                record["native_input_host_binding"] = witness
            core._write_json(store.gate_path(question_id), record)
        if witness is not None and not published:
            core._ledger_append(store, index, {
                "kind": "native_input_witness", "engine_version": core.ENGINE_VERSION,
                "at": record["native_input_ready_at"], "delivered_at": delivered, "trace_id": index["trace_id"],
                "node": record["node"], "visit": record["visit"], "question_id": question_id,
                "witness": witness, "pause_hash": original[4],
            })
        if indexed != delivered:
            index["gate"]["delivered_at"] = delivered
            core._write_index(store, index)
        return {"status": "DELIVERED", "question_id": question_id, "kind": record["kind"],
                "ready_at": record["native_input_ready_at"]}


def _answer_value(native, text):
    """Resolve an exact value or an authored row number, excluding the refusal row."""
    if native["kind"] == "input":
        return text
    labels = native["labels"]
    if text in labels:
        return text
    if re.fullmatch(r"[1-9][0-9]{0,7}", text):
        number = int(text)
        if number <= len(labels):
            return labels[number - 1]
    return None


def _proved_ready(index, record):
    return (record.get("native_input_ready_at") and record.get("delivered_at")
            and record["delivered_at"] == index["gate"].get("delivered_at"))


def submit(cache_dir, question_id, text, *, host_input=None):
    _require(type(text) is str, "INPUT_ARGUMENT_ERROR", "Provide the explicitly submitted text.")
    try:
        raw = text.encode("utf-8")
    except UnicodeError as exc:
        raise core.EngineError("INPUT_ARGUMENT_ERROR", "The submitted text is not valid Unicode.") from exc
    store = core.RunStore(cache_dir)
    with store.lock():
        index = store.read_index()
        core.program_guard.assert_run_version(index)
        record, ticket = _active(store, index, question_id, require_publication=host_input is None)
        original = _original(store, index, record)
        _require(_proved_ready(index, record), "INPUT_NOT_READY", "The original host has not made this input ready.")
        witness, _ = _verify_host_input(store, index, record, original, host_input)
        value = _answer_value(record["native_input"], text)
        if value is None:
            return _end(store, index, record, ticket, original, "invalid_choice", core.sha256_bytes(raw), witness)
        _require(not record.get("native_input_failure"), "INPUT_ALREADY_SETTLED", "The original input already ended.")
        if record.get("answered_at"):
            _require(record.get("answer_text_original") == text, "INPUT_ALREADY_SETTLED",
                     "Only the original submitted text may finish an interrupted settlement.")
        return core._answer_locked(
            store, index, original[1], question_id, text, "host",
            _recorded=record if record.get("answered_at") else None, _native_input=True)


def end(cache_dir, question_id, *, reason, host_input=None):
    _require(type(reason) is str and reason in END_REASONS, "INPUT_ARGUMENT_ERROR", "Unknown native input ending.")
    store = core.RunStore(cache_dir)
    with store.lock():
        index = store.read_index()
        core.program_guard.assert_run_version(index)
        record, ticket = _active(store, index, question_id, require_publication=host_input is None)
        original = _original(store, index, record)
        witness, _ = _verify_host_input(store, index, record, original, host_input, may_bind=True)
        if reason == "cancelled":
            _require(_proved_ready(index, record), "INPUT_NOT_READY", "Only a ready input can be cancelled.")
        elif reason == "no_interface":
            _require(not (record.get("delivered_at") or index["gate"].get("delivered_at")
                          or record.get("native_input_ready_at")),
                     "INPUT_ALREADY_READY", "A delivered input cannot end as unavailable before display.")
        return _end(store, index, record, ticket, original, reason, None, witness)


def _end(store, index, record, ticket, original, reason, value_sha256, witness):
    """Finish source-bound, non-approval failure once, including interrupted write recovery."""
    _require(not record.get("answered_at"), "INPUT_ALREADY_SETTLED", "The input already has a submitted value.")
    entry, program, view, rows, pause_hash = original
    qid = record["question_id"]
    graph = core._graph_for(program, entry)
    candidate = core._error_handler(view, {"error_type": "input_unavailable"})
    handler = (candidate if candidate != entry["name"] and candidate in graph["nodes"]
               and graph["node_types"].get(candidate) != "end" else None)
    expected = {"trace_id": index["trace_id"], "node": record["node"], "visit": record["visit"],
                "question_id": qid, "step": record["native_input"]["step"], "error_type": "input_unavailable",
                "reason": reason, "submission_sha256": value_sha256, "pause_hash": pause_hash,
                "route": handler}
    if witness is not None:
        expected["host_input"] = witness
    fact = record.get("native_input_failure")
    if fact is None:
        fact = {**expected, "at": core.now_iso()}
        record["native_input_failure"] = fact
        core._write_json(store.gate_path(qid), record)
    _require(fact == {**expected, "at": fact.get("at")} and bool(fact.get("at")),
             "INPUT_ALREADY_SETTLED", "The original input already has another terminal decision.")
    event = {"kind": "native_input_failure", "engine_version": core.ENGINE_VERSION, **fact,
             "gate_sha256": core.sha256_bytes(store.read_bytes(store.gate_path(qid)))}
    matches = [row for row in rows if row["kind"] == event["kind"] and row.get("question_id") == qid]
    _require(not matches or (len(matches) == 1 and all(matches[0].get(k) == v for k, v in event.items())),
             "INPUT_EVIDENCE_CHANGED", "The terminal evidence chain does not match the original input.")
    if not matches:
        core._ledger_append(store, index, event)
    ticket["state"] = "RETIRED"
    index["gate"]["state"] = "CLEAR"
    index["nodes"][core._node_key(record["node"], record["visit"])]["status"] = "FAILED"
    if handler is not None:
        index["completed"].append({"name": entry["name"], "visit": record["visit"]})
        successor = core._sibling_entry(entry, handler, entry["ordinal"] + 1)
        core._splice(index, entry["ordinal"], [successor], drop_planned=True)
        core._set_current(index, handler)
        index["run_state"] = "RUNNING"
    else:
        message = f"input_unavailable/{reason} at gate {qid}"
        core.close_dispatch_tickets(store, index, message)
        core._terminate(index, kind="fatal", by="engine", reason=message)
    core._write_index(store, index)
    return {"status": "INPUT_UNAVAILABLE", "question_id": qid, "error_type": "input_unavailable",
            "reason": reason, "run_state": index["run_state"],
            **({"next": {"node": handler, "kind": "business"}} if handler is not None else {})}


def evidence(record, text):
    """Return a typed native result from an explicit accepted submission."""
    native = record["native_input"]
    value = _answer_value(native, text)
    _require(value is not None, "INPUT_EVIDENCE_CHANGED", "The submitted value was outside the original choices.")
    return {"name": native["store"], "value": value, "step": native["step"]}


def has_authored_receipt(store, question_id):
    return any(row["kind"] == "pause" and row.get("question_id") == question_id
               and row.get("native_input_sha256") is not None for row in core._read_ledger(store))


def result_digest(record, text, value):
    settled = {"answer": text, "binding": value}
    if record.get("native_input_host_binding") is not None:
        settled["host_input"] = record["native_input_host_binding"]
    return core._canonical_digest(settled)


def binding(store, index, record):
    """Give only the verified, node-local original result to an occurrence."""
    original_pause = _original(store, index, record)
    _bound_witness(index, record, original_pause)
    original = record.get("answer_text_original")
    _require(type(original) is str and record.get("resolution_kind") == "free_text"
             and record.get("answered_by") == "host" and record.get("answered_at")
             and record.get("native_input_ready_at") and not record.get("native_input_failure"),
             "INPUT_EVIDENCE_CHANGED", "The original input result is unavailable.")
    expected = evidence(record, original)
    events = [row for row in core._read_ledger(store)
              if row["kind"] == "gate_answer" and row.get("question_id") == record["question_id"]]
    _require(record.get("native_input_result") == expected and len(events) == 1
             and events[0].get("native_input_sha256")
             == result_digest(record, original, expected),
             "INPUT_EVIDENCE_CHANGED", "The original native binding changed.")
    return expected if expected["name"] is not None else None
