"""Close one ordinary AISOP confirmation on its original wait without a clock."""
from copy import deepcopy

from . import engine_core as core, stop_state


def _require(ok, code, text):
    if not ok:
        raise core.EngineError(code,text,field="question_id")


def _original_step(store, index, record, *, allow_selection=False):
    """Recognize one authored literal prompt or a verified literal menu without a timeout."""
    selection = record.get("untimed_selection")
    if (record.get("confirmation_window") is not None or (selection is not None and not allow_selection)
            or record.get("source")!="sys_io_call" or record.get("kind")!="confirm"
            or record.get("guarded_confirmation") or record.get("hsaw") or record.get("conditional_reply")
            or index.get("call_stack") or index["program"].get("execution_loading_mode")!="normal"):
        return None
    entry=core._catalog_entry(index,record["node"])
    if not entry or entry["kind"]!="business" or entry["depth"]!=0 or entry.get("parent") is not None:
        return None
    prepared=core._read_run_input(store)
    if prepared.get("program_binding_policy")!=1 or not prepared.get("routed"):
        return None
    program=core._load_routed_program(prepared)
    if program is None or program.aisp_entry is not None or program.entry.system.get("protocol")!="AISOP V1.0.0":
        return None
    view=core._view_for(program,entry)
    if (view["module"] or view["module_unresolved"] or view["unsupported_reserved"] or len(view["steps"])!=1
            or any(value is not None for key,value in view["reserved"].items() if key!="on_error")):
        return None
    step=view["steps"][0]
    call=step.get("sys") or {}
    gates=[item for item in view["gate_sources"] if item["required"]]
    if (step.get("mixed") or call.get("name")!="sys.io.confirm" or call.get("valid") is not True
            or len(gates)!=1 or gates[0]["step"]!=step["key"]):
        return None
    arguments = call["args"]
    if selection is None:
        if (call.get("store") is not None
                or core.confirm_choice_policy.literal_string_arguments(arguments) != [record["question"]]):
            return None
    else:
        _require_native_menu(view, record, arguments, step["key"])
    return entry,step["key"]


def _require_native_menu(view, record, arguments, step):
    selection = record["untimed_selection"]
    wait = record.get("untimed_confirmation")
    try:
        _require(core.confirm_timeout_policy.parse_timeout_argument(arguments) is None,
                 "CONFIRM_FAILURE_EVIDENCE_INVALID", "The original call did not omit its timeout.")
        if core.confirm_choice_policy.declares_empty_selection(arguments):
            expected = core._empty_native_selection(view, record, eligible=True)
        else:
            expected = core._fixed_native_selection(view, record, timed=False)
    except (core.EngineError, core.confirm_timeout_policy.ConfirmTimeoutError,
            core.confirm_choice_policy.ChoiceError, KeyError, TypeError) as error:
        raise core.EngineError("CONFIRM_FAILURE_EVIDENCE_INVALID",
                               "The original options no longer match the authored call.",
                               field="question_id") from error
    _require(type(expected) is dict and selection == expected
             and type(wait) is dict and set(wait) == {"step", "ready_at", "terminal_reason"}
             and wait["step"] == step,
             "CONFIRM_FAILURE_EVIDENCE_INVALID", "The original selection or wait differs from its authored call.")


def _original(store,index,record,entry):
    """Qualify the intact original cache and its ledger pause before allowing a transition."""
    qid=record["question_id"]
    history=[item for item in index["gate"]["history"] if item["question_id"]==qid and item.get("resolution_kind")!="invalid_retry"]
    rows=core._read_ledger(store)
    _require(not core.ledger_errors(rows),"CONFIRM_FAILURE_EVIDENCE_INVALID","The original evidence chain changed.")
    pauses=[row for row in rows if row["kind"]=="pause" and row.get("question_id")==qid]
    state=index["nodes"][core._node_key(record["node"],record["visit"])]
    _require(len(history)==len(pauses)==1 and history[0]["source"]=="sys_io_call"
             and history[0]["answer_ref"]==f"_gate.{qid}.json"
             and pauses[0]["node"]==record["node"] and pauses[0]["visit"]==record["visit"]
             and pauses[0]["trace_id"]==index["trace_id"] and pauses[0]["cache_sha256"]==state["cache_sha256"],
             "CONFIRM_FAILURE_EVIDENCE_INVALID","The original pause was not established.")
    original = core._confirmation_retry_payload(store,index,entry,record)
    if record.get("untimed_selection") is not None:
        keys = ("question", "options", "closing", "recommendation", "advice", "explanation")
        _require(all(original["gate"].get(key) == record.get(key) for key in keys),
                 "CONFIRM_FAILURE_EVIDENCE_INVALID", "The original paused menu differs from its native record.")
    return pauses[0]["entry_hash"]


def _stop(store):
    _require(stop_state.stop_fence(store.cache_dir) is None,"CONFIRM_WAIT_STOPPED",
             "A whole-run Stop fences this confirmation.")


def mark_ready(store,index,record):
    plain=_original_step(store,index,record)
    if plain is None:
        return None
    _stop(store)
    core._require_timed_occurrence(index,record)
    _original(store,index,record,plain[0])
    qid=record["question_id"]
    prior=record.get("untimed_confirmation") or {"step":plain[1],"ready_at":None,"terminal_reason":None}
    _require(prior["step"]==plain[1] and prior["terminal_reason"] is None and not record.get("answered_at"),
             "RUN_STATE_FORBIDS_COMMIT","This original confirmation is already closed.")
    recorded,indexed=record.get("delivered_at"),index["gate"].get("delivered_at")
    _require(not (recorded and indexed and recorded!=indexed),"DELIVERY_EVIDENCE_CONFLICT",
             "The original gate and index disagree on delivery.")
    delivered=recorded or indexed or core.now_iso()
    if not prior["ready_at"] or not recorded:
        record["delivered_at"]=delivered
        record["untimed_confirmation"]={**prior,"ready_at":prior["ready_at"] or core.now_iso()}
        core._write_json(store.gate_path(qid),record)
    if indexed!=delivered:
        index["gate"]["delivered_at"]=delivered
        core._write_index(store,index)
    return {"status":"DELIVERED","question_id":qid,"delivered_at":delivered,
            "wait_kind":"untimed","ready_at":record["untimed_confirmation"]["ready_at"]}


def read_failure(index,record):
    wait=record.get("untimed_confirmation") or {}
    fact=record.get("confirmation_failure")
    selection = record.get("untimed_selection")
    expected={"schema_version":1,"trace_id":index["trace_id"],"question_id":record["question_id"],
        "node":record["node"],"visit":record["visit"],"step":wait.get("step"),"parent_frames":[],
        "error_type":"confirm_timeout","reason":wait.get("terminal_reason"),"monotonic_ns":None}
    _require(fact==expected and fact["reason"] in ("cancelled","no_interface","host_ended") and fact["step"]
             and isinstance(record.get("untimed_wait_ended_at"),str) and bool(record["untimed_wait_ended_at"])
             and not any(record.get(k) for k in ("answered_at","answer_text","chosen_intent","resolution_kind"))
             and record.get("consumed_by_commit") is False and record.get("confirmation_window") is None
             and (selection is None or (type(selection) is dict and "selection_binding" not in selection)),
             "CONFIRM_FAILURE_EVIDENCE_INVALID","The original untimed closure changed.")
    return fact


def _reply(index,fact,event):
    result={"status":"CONFIRM_TIMEOUT","question_id":fact["question_id"],"error_type":"confirm_timeout",
            "reason":fact["reason"],"failure":fact,"confirmation_failure":fact,"wait_kind":"untimed",
            "run_state":index["run_state"],"answer_valid":False}
    if (event["handler"] and index["run_state"]=="RUNNING"
            and index["current"]=={"name":event["handler"]["node"],"visit":1}):
        result["next"]={"node":event["handler"]["node"],"kind":"business"}
        result["route_source"]=event["handler"]["source"]
    return result


def end(store,index,question_id,reason):
    if index["gate"]["question_id"]!=question_id:
        return None
    path=store.gate_path(question_id)
    record=store.read_json(path)
    if record.get("question_id")!=question_id:
        return None
    original = _original_step(store, index, record, allow_selection=True)
    if original is None:
        return None
    _stop(store)
    entry, step = original
    _require(not (record.get("answered_at") or record.get("resolution_kind") or index["gate"].get("answered_at")),
             "CONFIRM_DECISION_RECORDED","The original confirmation already contains a human decision.")
    pause_hash=_original(store,index,record,entry)
    rows=core._read_ledger(store)
    landed=[row for row in rows if row["kind"]=="confirmation_wait_end" and row.get("question_id")==question_id]
    _require(len(landed)<=1,"CONFIRM_FAILURE_EVIDENCE_INVALID","The original closure was duplicated.")
    if record.get("untimed_wait_end") is True:
        fact=read_failure(index,record)
        _require(fact["reason"]==reason,"CONFIRM_DECISION_RECORDED","The original wait already ended for another reason.")
        ticket=next(row for row in index["tickets"] if row["question_id"]==question_id)
        if ticket["state"]=="RETIRED":
            _require(bool(landed) and landed[0]["gate_sha256"]==core.sha256_bytes(store.read_bytes(path))
                     and landed[0]["pause_hash"]==pause_hash,
                     "CONFIRM_FAILURE_EVIDENCE_INVALID","A retired wait has no original closure.")
            return _reply(index,fact,landed[0])
    else:
        core._require_timed_occurrence(index,record)
        wait=record.get("untimed_confirmation") or {"step":step,"ready_at":None,"terminal_reason":None}
        _require(wait["step"]==step and wait["terminal_reason"] is None,
                 "CONFIRM_FAILURE_EVIDENCE_INVALID","The original untimed wait does not match its authored step.")
        if reason=="cancelled":
            _require(bool(wait["ready_at"]) and record.get("delivered_at")==index["gate"].get("delivered_at")
                     and bool(record.get("delivered_at")),"CONFIRM_NOT_READY","Only an active original wait can be cancelled.")
        elif reason=="no_interface":
            _require(not any((wait["ready_at"],record.get("delivered_at"),index["gate"].get("delivered_at"))),
                     "CONFIRM_ALREADY_READY","No-interface applies only before original delivery and readiness.")
        else:
            _require(record.get("delivered_at")==index["gate"].get("delivered_at"),
                     "DELIVERY_EVIDENCE_CONFLICT","The original gate and index disagree on delivery.")
        record["untimed_confirmation"]={**wait,"terminal_reason":reason}
        record["untimed_wait_end"]=True
        record["untimed_wait_ended_at"]=core.now_iso()
        fact={"schema_version":1,"trace_id":index["trace_id"],"question_id":question_id,"node":record["node"],
              "visit":record["visit"],"step":step,"parent_frames":[],"error_type":"confirm_timeout",
              "reason":reason,"monotonic_ns":None}
        record["confirmation_failure"]=fact
        core._write_json(path,record)

    core._require_timed_occurrence(index,record)
    ticket=next(row for row in index["tickets"] if row["question_id"]==question_id)
    ticket["state"]="RETIRED"
    index["gate"]["state"]="CLEAR"
    index["nodes"][core._node_key(record["node"],record["visit"])]["status"]="FAILED"
    message=f"confirm_timeout/{reason} at gate {question_id}"
    candidate=deepcopy(index)
    core._terminate(candidate,kind="fatal",by="engine",reason=message)
    report=None
    if not any((state.get("dispatch") or {}).get("state") in ("ISSUED","CLAIMED") for state in index["nodes"].values()):
        try:
            report=core._qualify_confirmation_report(store,candidate,record)
        except (core.EngineError,core.program_loader.ProgramError,core.RunStoreError,OSError,ValueError,TypeError,KeyError):
            # Preserve the original wait ending when a diagnostic cannot be qualified.
            report=None
    handler=None if report is None else {"node":report["handler_node"],"source":report["route_source"]}
    event={"kind":"confirmation_wait_end","at":record["untimed_wait_ended_at"],
           "trace_id":index["trace_id"],"engine_version":core.ENGINE_VERSION,"node":record["node"],
           "visit":record["visit"],"revision":0,"question_id":question_id,"reason":reason,
           "pause_hash":pause_hash,"gate_sha256":core.sha256_bytes(store.read_bytes(path)),
           "handler":handler,"answer_valid":False}
    if landed:
        _require(all(landed[0].get(k)==v for k,v in event.items()),"CONFIRM_FAILURE_EVIDENCE_INVALID",
                 "Original closure evidence disagrees with its gate.")
    else:
        core._ledger_append(store,index,event)
    if handler:
        index["completed"].append({"name":record["node"],"visit":record["visit"]})
        successor=core._sibling_entry(entry,handler["node"],entry["ordinal"]+1)
        core._splice(index,entry["ordinal"],[successor],drop_planned=True)
        core._set_current(index,successor["name"])
        index["run_state"]="RUNNING"
    else:
        core.close_dispatch_tickets(store,index,message)
        core._terminate(index,kind="fatal",by="engine",reason=message)
    core._write_index(store,index)
    return _reply(index,fact,event)
