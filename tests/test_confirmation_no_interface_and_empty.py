"""Observe only the native no-interface, empty-menu, rejection and cancellation paths."""
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path

import pytest

from conftest import AIAP_DOC, write_json
from helpers import HOST, QUESTION, route_payload
from soulrun import host


PROMPT = 'Review the synthetic record.'
EXEC = {'intent': 'continue', 'kind': 'execute', 'label': 'Proceed with the synthetic record'}
REFUSE = {'intent': 'cancel', 'kind': 'cancel', 'label': 'Reject'}
TARGETS = {'exact': ({'confirm_timeout': 'TimeoutExact', 'confirm_rejected': 'RejectExact', 'default': 'Default'}, 'Edge'),
           'default': ({'default': 'Default'}, 'Edge'), 'edge': ({}, 'Edge'), 'none': ({}, None)}

class Timer:
    def __init__(self):
        self.active = False
        self.started = 0
        self.cancelled = 0
        self.joined = 0
    def start(self):
        self.started += 1
        self.active = True
    def cancel(self):
        self.active = False
        self.cancelled += 1
    def join(self, _):
        assert not self.active
        self.joined += 1
    def is_alive(self):
        return self.active


def make_run(soulrun, agent, tmp_path, *, timed=False, empty=False, routes='exact', local_success=False, duration='10'):
    pkg = agent / 'aiap/demo_aiap'
    doc = deepcopy(AIAP_DOC)
    doc[0]['content'].update(protocol='AISOP V1.0.0',flow_format='jsonflow')
    arguments = [f"'{PROMPT}'"]
    if empty:
        arguments.append('options=[]')
    if timed:
        arguments.append('timeout='+duration)
    rule, error_edge = TARGETS[routes]
    ask = {'next': ['Protected']}
    if error_edge:
        ask['error'] = error_edge
    methods = {'Ask': {'step1':f"sys.io.confirm({', '.join(arguments)})"+(' -> selected' if empty else ''),
                       'on_error':rule},
               'Protected': {'step1':'Record the synthetic success; should never be reached.'}}
    if local_success:
        methods["Protected"]["step1"] = "sys.io.print('Success effect must remain absent.')"
    graph = {'Ask':ask,'Protected':{'next':['End']},'End':{}}
    for node in ['TimeoutExact','RejectExact','Default','Edge']:
        graph[node] = {'next':['End']}
        methods[node] = {'step1':f"sys.io.print('Verified local diagnostic for {node}.')"}
    doc[1]['content'].update(instruction='RUN aisop.main', aisop={'main':graph}, functions=methods)
    source = pkg/'main.aisop.json'
    write_json(source,doc)
    obj = soulrun(user_message=QUESTION, aiap=pkg, session_id='confirm-interface', channel='cli',
                  soulrun_cache_dir=tmp_path/'cache', **HOST)
    cache = Path(obj.cache_dir)
    core = host.engine('lib.engine_core')
    store = core.RunStore(cache)
    timers=[]
    samples=[]
    def clock():
        samples.append(1_000_000)
        return samples[-1]
    def timer(*unused):
        value=Timer()
        timers.append(value)
        return value
    owner = host.bind_timed_confirmation(obj, clock_ns=clock, timer_factory=timer) if timed else None
    def commit(name,payload):
        return owner.commit(name,payload) if owner else core.commit(cache,name,json.dumps(payload))
    def serve():
        return owner.serve() if owner else core.serve(cache)
    assert commit('Router.match',route_payload(serve(),'demo_aiap'))['status']=='COMMITTED'
    plan=serve()['payload_skeleton']
    plan.update(output='Ask > Protected',outer_nodes_in_path=['Ask','Protected'],
                user_summary='Plan one synthetic confirmation.')
    assert commit('Router.cache-setup',plan)['status']=='COMMITTED'
    return core,store,commit,serve(),owner,source,samples,timers


def submit(commit, frame, *, empty, question=PROMPT):
    options = [REFUSE] if empty else [EXEC, REFUSE]
    proposal=deepcopy(frame['payload_skeleton'])
    proposal.update(status='PARTIAL', output='Await the synthetic decision.',
                    user_summary='Present only the original confirmation.',
                    steps={'done':[],'not_applicable':[],'remaining':['step1']},
                    gate={'question':question,'options':deepcopy(options),'closing':'Choose by number.',
                          'recommendation':options[0]['intent'],'advice':'Read the available action.',
                          'explanation':'This local fixture has no external operation.'})
    return commit('Ask',proposal)


def observe(operation,*args,**kwargs):
    try:
        return operation(*args,**kwargs)
    except Exception as exc:
        if not hasattr(exc,'code'):
            raise
        return {'status':'ERROR','code':exc.code,'message':str(exc)}


def state_receipt(store):
    state=store.read_index()
    assert not state['context'].get('selected')
    assert not any(item.get('serves') for key,item in state['nodes'].items() if key.startswith('Protected'))
    assert all(h.get('resolution_kind') != 'chosen' for h in state['gate']['history'])
    records=[]
    for g in store.cache_dir.glob('_gate.*.json'):
        raw=g.read_bytes()
        value=json.loads(raw)
        assert value.get('resolution_kind') != 'chosen'
        assert not (value.get('confirmation_window') or {}).get('selection_binding')
        assert not (value.get('untimed_selection') or {}).get('selection_binding')
        records.append({'file':g.name,'sha256':sha256(raw).hexdigest(),'raw':value})
    return {'state':state['run_state'],'current':state['current'],'ask':state['nodes']['Ask'],
            'tickets':state['tickets'],'gates':records,'completed':state['completed']}


@pytest.mark.parametrize('route',tuple(TARGETS))
def test_no_interface(soulrun,agent,tmp_path,route):
    core,store,commit,frame,owner,source,samples,timers=make_run(soulrun,agent,tmp_path,timed=True,routes=route)
    try:
        opened=submit(commit,frame,empty=False)
        assert opened['status']=='WAITING_USER',opened
        qid=opened['gate']['question_id']
        old=state_receipt(store)
        result=owner.end_confirmation(qid,reason='no_interface')
        final=state_receipt(store)
        assert (result['error_type'],result['reason'])==('confirm_timeout','no_interface')
        window=final['gates'][0]['raw']['confirmation_window']
        assert not window['start_ns'] and not window['deadline_ns'] and window['terminal_ns'] is None
        assert not final['gates'][0]['raw']['answered_at'] and not timers
        assert len(samples)==1 and final['state']=='FAILED'
        inspected=observe(owner.inspect_failure_route) if hasattr(owner,'inspect_failure_route') else None
        write_json(tmp_path/'receipt.json',dict(opened=opened,before=old,terminal=result,after=final,inspection=inspected,
                                               clock_samples=len(samples),timer_count=len(timers)))
    finally:
        owner.close()


def test_timed_cancellation_after_readiness(soulrun,agent,tmp_path):
    core,store,commit,frame,owner,source,samples,timers=make_run(soulrun,agent,tmp_path,timed=True)
    try:
        opened=submit(commit,frame,empty=False)
        assert opened['status']=='WAITING_USER',opened
        qid=opened['gate']['question_id']
        early=observe(owner.end_confirmation,qid,reason='cancelled')
        assert early['status']=='ERROR' and early['code']=='CONFIRM_NOT_READY',early
        ready=owner.mark_confirmation_ready(qid)
        terminal=owner.end_confirmation(qid,reason='cancelled')
        final=state_receipt(store)
        assert (terminal['error_type'],terminal['reason'])==('confirm_timeout','cancelled')
        assert not final['gates'][0]['raw']['answered_at']
        assert len(timers)==1 and not timers[0].active
        write_json(tmp_path/'receipt.json',dict(opened=opened,early=early,ready=ready,terminal=terminal,after=final,
                                    clock_samples=len(samples),timers=[vars(t) for t in timers]))
    finally:
        owner.close()


@pytest.mark.parametrize('case',('fabricated-menu','rejection-only','bare-cancel','empty-cancel'))
def test_empty_or_untimed(soulrun,agent,tmp_path,case):
    empty=case!='bare-cancel'
    core,store,commit,frame,_,source,samples,timers=make_run(soulrun,agent,tmp_path,empty=empty)
    opened=submit(commit,frame,empty=case in ('rejection-only','empty-cancel'))
    before=state_receipt(store)
    receipt=dict(opened=opened,before=before)
    if opened['status']=='WAITING_USER' and case!='fabricated-menu':
        qid=opened['gate']['question_id']
        if case=='rejection-only':
            early=observe(core.answer_gate,store.cache_dir,qid,'1',by='host')
            receipt['early_rejection']=early
            if state_receipt(store)['state']=='WAITING_USER':
                ready=observe(core.mark_confirmation_ready,store.cache_dir,qid)
                receipt['ready']=ready
                if ready['status']!='DELIVERED':
                    receipt['presentation']=core.mark_delivered(store.cache_dir,qid)
                receipt['unlisted']=observe(core.answer_gate,store.cache_dir,qid,'99',by='host')
                after_invalid=state_receipt(store)
                receipt['after_unlisted']=after_invalid
                if (after_invalid['state']=='WAITING_USER' and
                        any(g['raw']['question_id']==qid and not g['raw']['answered_at'] for g in after_invalid['gates'])):
                    receipt['rejection']=observe(core.answer_gate,store.cache_dir,qid,'1',by='host')
        else:
            receipt['cancelled']=observe(core.end_confirmation,store.cache_dir,qid,reason='cancelled')
    final=state_receipt(store)
    assert not samples and not timers
    if os.environ.get('SR_873_CAND', '1') == '1':
        if case=='fabricated-menu':
            assert opened['status']=='REJECTED' and opened['errors'][0]['code']=='CONFIRM_ARGUMENT_ERROR'
            assert not final['gates']
        elif case=='rejection-only':
            assert opened['status']=='WAITING_USER'
            assert receipt['early_rejection']['errors'][0]['code']=='CONFIRM_NOT_READY'
            assert receipt['ready']['status']=='DELIVERED'
            assert receipt['unlisted']['reason']=='INVALID_ANSWER'
            assert receipt['after_unlisted']['state']=='WAITING_USER'
            assert receipt['rejection']['status']=='ROUTED' and final['current']['name']=='RejectExact'
            assert len(final['gates'])==1 and not final['gates'][0]['raw'].get('confirmation_window')
        elif case=='empty-cancel':
            terminal=receipt['cancelled']
            assert terminal['code']=='CONFIRM_NOT_READY'
            assert final['gates'][0]['raw']['answered_at'] is None
    receipt.update(after=final,clock_samples=len(samples),timer_count=len(timers))
    write_json(tmp_path/'receipt.json',receipt)

def test_empty_selection_keeps_presentation_distinct_from_input_ready(soulrun,agent,tmp_path):
    core,store,commit,frame,_,source,samples,timers=make_run(soulrun,agent,tmp_path,empty=True)
    forged=submit(commit,frame,empty=True,question='A different question.')
    assert forged['status']=='REJECTED' and forged['errors'][0]['code']=='CONFIRM_ARGUMENT_ERROR'
    assert not state_receipt(store)['gates']
    opened=submit(commit,frame,empty=True)
    assert opened['status']=='WAITING_USER'
    qid=opened['gate']['question_id']
    start=state_receipt(store)
    wrong=observe(core.mark_confirmation_ready,store.cache_dir,'q999-aaaaaaaa')
    assert wrong['code']=='GATE_MISMATCH' and state_receipt(store)==start
    shown=core.mark_delivered(store.cache_dir,qid)
    assert shown['status']=='DELIVERED'
    displayed=state_receipt(store)
    record=displayed['gates'][0]['raw']
    assert record['delivered_at'] and record['untimed_confirmation']['ready_at'] is None
    assert record['untimed_selection']=={'step':'step1','store':'selected','native_labels':{}}
    refused=core.answer_gate(store.cache_dir,qid,'1',by='host')
    assert refused['errors'][0]['code']=='CONFIRM_NOT_READY'
    assert state_receipt(store)==displayed
    ready=core.mark_confirmation_ready(store.cache_dir,qid)
    assert ready['ready_at'] and ready['delivered_at']==shown['delivered_at']
    first_ready=state_receipt(store)
    repeated=core.mark_confirmation_ready(store.cache_dir,qid)
    assert repeated==ready and state_receipt(store)==first_ready
    assert not samples and not timers
    no_answer=first_ready['gates'][0]['raw']
    assert not no_answer['answered_at'] and not no_answer['consumed_by_commit']
    write_json(tmp_path/'receipt.json',dict(opened=opened,wrong=wrong,shown=shown,ready=ready,
                refused=refused,before=displayed,after=first_ready,clock_samples=0,timer_count=0))
