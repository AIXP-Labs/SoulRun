"""Check the original protected browser menu with synthetic refusal and zero effects."""
from copy import deepcopy
from hashlib import sha256
import json

import pytest

from helpers import QUESTION, route_payload
from soulrun import SoulRunError
from test_guarded_confirmation import guarded as guarded_fixture, reject
from test_timed_confirmation_retry import open_wait, timed_run as timed_run_fixture

guarded = guarded_fixture
timed_run = timed_run_fixture


MENU = {"question":"Accept the prepared record?","options":[
    {"intent":"accept","kind":"execute","label":"Accept this record"},
    {"intent":"cancel","kind":"cancel","label":"Cancel"},
], "closing":"Choose by number.","recommendation":"cancel",
    "advice":"The prepared record is fixed.","explanation":"This is an isolated confirmation probe."}


@pytest.fixture
def browser_guard(guarded):
    from soulrun import host
    core, ctx, program=guarded
    clock=[10]
    with host.bind_guarded_confirmation(ctx,entry_path=program,clock_ns=lambda:clock[0]) as owner:
        assert owner.inspect_guarded_browser_offer() is None
        route=route_payload(owner.serve(),"demo_aiap")
        assert owner.commit("Router.match",route)["status"]=="COMMITTED"
        plan=owner.serve()["payload_skeleton"]
        plan.update(output="Confirm",outer_nodes_in_path=["Confirm"],user_summary="Plan one confirmation.")
        assert owner.commit("Router.cache-setup",plan)["status"]=="COMMITTED"
        frame=owner.serve()
        menu=deepcopy(MENU)
        owner.authorize_current(node="Confirm",visit=1,input_sha256=sha256(QUESTION.encode()).hexdigest(),
                                plan_sha256=sha256(b"fixed synthetic plan").hexdigest(),menu=menu,valid_for_ns=5)
        payload=frame["payload_skeleton"]
        payload.update(gate=menu,output="Prepared record.",user_summary="Confirm the prepared record.",
                       steps={"done":[],"not_applicable":[],"remaining":["step1"]})
        outcome=owner.commit("Confirm",payload)
        assert outcome["status"]=="WAITING_USER", outcome
        store=core.RunStore(ctx.cache_dir)
        qid=outcome["gate"]["question_id"]
        yield owner,store,qid,clock,core


def snapshot(store,qid):
    return tuple(path.read_bytes() for path in (store.index_path,store.gate_path(qid),store.evidence_path))


def show(owner, store, qid):
    offer=owner.inspect_guarded_browser_offer()
    raw=(store.public_dir / f"menu.{qid}.txt").read_bytes()
    index=store.read_index()
    assert offer == {"menu":raw.decode("utf-8"),"witness":{
        "trace_id":index["trace_id"],"question_id":qid,"node":"Confirm","visit":1,
        "menu_sha256":sha256(raw).hexdigest(),
    }}
    return offer["witness"]


def answer_events(core,store,qid):
    return [event for event in core.verify_evidence_ledger(store.cache_dir)["events"]
            if event.get("kind")=="gate_answer" and event.get("question_id")==qid]


def test_exact_original_ready_and_numbered_refusal(browser_guard):
    owner,store,qid,_,core=browser_guard
    before=snapshot(store,qid)
    witness=show(owner,store,qid)
    assert snapshot(store,qid)==before
    reject(owner.answer_guarded_browser(qid,"2",witness=witness),"CONFIRM_NOT_READY")
    wrong={**witness,"visit":True}
    with pytest.raises(SoulRunError,match="CONFIRM_HOST_INPUT_MISMATCH"):
        owner.mark_guarded_browser_ready(qid,witness=wrong)
    assert snapshot(store,qid)==before
    ready=owner.mark_guarded_browser_ready(qid,witness=witness)
    delivered=store.read_json(store.gate_path(qid))
    assert ready["status"]=="DELIVERED" and delivered["answered_at"] is None
    assert delivered["guarded_browser_binding"]=={
        "witness":witness,"scope_sha256":core._canonical_digest(delivered["guarded_confirmation"]),
    }
    ready_state=snapshot(store,qid)
    assert not answer_events(core,store,qid)
    assert owner.mark_guarded_browser_ready(qid,witness=witness)==ready
    reject(owner.answer_gate(qid,"2"),"CONFIRM_HOST_INPUT_REQUIRED")
    with pytest.raises(SoulRunError,match="CONFIRM_HOST_INPUT_REQUIRED"):
        owner.mark_delivered(qid)
    reject(owner.answer_guarded_browser(qid,"Cancel",witness=witness),"CONFIRM_HOST_INPUT_MISMATCH")
    reject(owner.answer_guarded_browser(qid,"3",witness=witness),"CONFIRM_HOST_INPUT_MISMATCH")
    assert snapshot(store,qid)==ready_state
    done=owner.answer_guarded_browser(qid,"2",witness=witness)
    assert done["status"]=="ROUTED" and done["cancelled"] is True,done
    settled=store.read_json(store.gate_path(qid))
    assert settled["resolution_kind"]==settled["chosen_intent"]=="cancel"
    assert settled["guarded_browser_binding"]==delivered["guarded_browser_binding"]
    assert len(answer_events(core,store,qid))==1
    final=snapshot(store,qid)
    reject(owner.answer_guarded_browser(qid,"2",witness=witness),"CONFIRM_HOST_INPUT_MISMATCH")
    assert snapshot(store,qid)==final and owner.inspect_guarded_browser_offer() is None


@pytest.mark.parametrize("change",["display","scope","expired"])
def test_current_guard_scope_is_rechecked_at_reply(browser_guard,change):
    owner,store,qid,clock,core=browser_guard
    witness=show(owner,store,qid)
    assert owner.mark_guarded_browser_ready(qid,witness=witness)["status"]=="DELIVERED"
    if change=="display":
        path=store.public_dir / f"menu.{qid}.txt"
        path.write_bytes(path.read_bytes()+b"Changed synthetic display.")
    elif change=="scope":
        path=store.gate_path(qid)
        record=store.read_json(path)
        record["guarded_confirmation"]["plan_sha256"]="f"*64
        path.write_text(json.dumps(record),encoding="utf-8")
    else:
        clock[0]=15
    saved=snapshot(store,qid)
    code="CONFIRM_HOST_INPUT_MISMATCH" if change=="display" else "CONFIRM_HOST_PROOF_REQUIRED"
    reject(owner.answer_guarded_browser(qid,"2",witness=witness),code)
    assert snapshot(store,qid)==saved and not answer_events(core,store,qid)


def test_legacy_delivery_stays_legacy(browser_guard):
    owner,store,qid,_,core=browser_guard
    witness=show(owner,store,qid)
    assert owner.mark_delivered(qid)["status"]=="DELIVERED"
    before=snapshot(store,qid)
    with pytest.raises(SoulRunError,match="CONFIRM_HOST_INPUT_MISMATCH"):
        owner.inspect_guarded_browser_offer()
    with pytest.raises(SoulRunError,match="CONFIRM_HOST_INPUT_MISMATCH"):
        owner.mark_guarded_browser_ready(qid,witness=witness)
    assert snapshot(store,qid)==before and not answer_events(core,store,qid)
    assert owner.answer_gate(qid,"2")["status"]=="ROUTED"


def test_other_question_does_not_replace_original_guarded_witness(browser_guard):
    owner,store,qid,_,_=browser_guard
    witness=show(owner,store,qid)
    wrong="q001-ffffffff" if qid!="q001-ffffffff" else "q001-eeeeeeee"
    before=snapshot(store,qid)
    with pytest.raises(SoulRunError,match="GATE_MISMATCH"):
        owner.mark_guarded_browser_ready(wrong,witness=witness)
    reject(owner.answer_guarded_browser(wrong,"2",witness=witness),"CONFIRM_HOST_INPUT_MISMATCH")
    assert snapshot(store,qid)==before and show(owner,store,qid)==witness


def test_ordered_timed_owner_cannot_use_the_guarded_callback(timed_run):
    owner,_,_,_=timed_run(ordered_ingress=True)
    qid=open_wait(owner,1)
    assert owner.inspect_guarded_browser_offer() is None
    witness=owner.inspect_timed_confirmation_offer()["witness"]
    with pytest.raises(SoulRunError,match="CONFIRM_HOST_INPUT_UNSUPPORTED"):
        owner.mark_guarded_browser_ready(qid,witness=witness)
    with pytest.raises(SoulRunError,match="CONFIRM_HOST_INPUT_UNSUPPORTED"):
        owner.answer_guarded_browser(qid,"2",witness=witness)
    assert owner.mark_confirmation_ready(qid,host_input=witness)["status"]=="DELIVERED"
    assert owner.answer_gate(qid,"2",host_input=witness)["status"]=="REJECTED_BY_USER"



def test_guarded_owner_does_not_downgrade_after_a_lost_delivery_marker(browser_guard):
    owner,store,qid,_,core=browser_guard
    witness=show(owner,store,qid)
    owner.mark_guarded_browser_ready(qid,witness=witness)
    path=store.gate_path(qid)
    current=store.read_json(path)
    removed=current.pop("guarded_browser_binding")
    path.write_text(json.dumps(current),encoding="utf-8")
    before=snapshot(store,qid)
    reject(owner.answer_gate(qid,"2"),"CONFIRM_HOST_INPUT_REQUIRED")
    reject(owner.answer_guarded_browser(qid,"2",witness=witness),"CONFIRM_HOST_INPUT_MISMATCH")
    assert snapshot(store,qid)==before and not answer_events(core,store,qid)
    current["guarded_browser_binding"]=removed
    path.write_text(json.dumps(current),encoding="utf-8")
    assert owner.answer_guarded_browser(qid,"2",witness=witness)["cancelled"] is True


def test_original_only_recovers_a_guarded_gate_write_interruption(browser_guard,monkeypatch):
    owner,store,qid,_,core=browser_guard
    witness=show(owner,store,qid)
    before=snapshot(store,qid)
    def fail(*_):
        raise OSError("simulated guarded record write interruption")
    with monkeypatch.context() as patch:
        patch.setattr(core,"_write_json",fail)
        with pytest.raises(OSError,match="simulated"):
            owner.mark_guarded_browser_ready(qid,witness=witness)
    assert snapshot(store,qid)==before
    reject(owner.answer_gate(qid,"2"),"CONFIRM_HOST_INPUT_REQUIRED")
    with pytest.raises(SoulRunError,match="CONFIRM_HOST_INPUT_REQUIRED"):
        owner.mark_delivered(qid)
    assert snapshot(store,qid)==before
    assert owner.mark_guarded_browser_ready(qid,witness=witness)["status"]=="DELIVERED"
    assert owner.answer_guarded_browser(qid,"2",witness=witness)["cancelled"] is True
    assert len(answer_events(core,store,qid))==1
