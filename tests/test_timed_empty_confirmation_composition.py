"""Keep empty confirmation menus and explicit timeout processing safely composed."""
import os
from hashlib import sha256

import pytest

from conftest import write_json
from test_confirmation_no_interface_and_empty import make_run, submit, observe, state_receipt


BASE = os.environ.get('SR_879_EXPECT')=='base'


@pytest.mark.parametrize('duration,reason,route,target', [
    pytest.param('0','timeout_range','edge','Edge',id='zero'),
    pytest.param('','timeout_syntax','exact','Default',id='empty'),
    pytest.param('missing_limit','timeout_binding_missing','edge','Edge',id='missing'),
])
def test_timed_empty_native_parameters(soulrun,agent,tmp_path,duration,reason,route,target):
    core,store,commit,frame,owner,source,samples,timers=make_run(
        soulrun,agent,tmp_path,timed=True,empty=True,routes=route,duration=duration)
    try:
        before=state_receipt(store)
        result=submit(commit,frame,empty=True)
        after=state_receipt(store)
        assert not after['gates'] and not after['tickets'] and not samples and not timers
        ix=store.read_index()
        entry=core._catalog_entry(ix,'Ask')
        path=core._cache_path_for(store,ix,entry,1)
        detail=None
        if BASE:
            assert result['status']=='REJECTED'
            assert result['errors'][0]['code']=='GATE_SHAPE_INVALID'
            assert before['current']==after['current'] and not path.exists()
        else:
            assert result['status']=='COMMITTED',result
            assert after['current']=={'name':target,'visit':1} and not ix['nodes'][target]['serves']
            record=store.read_json(path)
            assert record['payload']['status']=='FAIL' and record['payload']['error_type']=='confirm_argument_error'
            assert record['gate'] is None and not record['continuations']
            detail=record['machine']['native_confirmation_argument_failure']
            assert (detail['reason'],detail['node'],detail['step'])==(reason,'Ask','step1')
            assert detail['trace_id']==ix['trace_id'] and detail['visit']==1
            assert detail['document_sha256']==sha256(source.read_bytes()).hexdigest()
        write_json(tmp_path/'receipt.json',dict(duration=duration,result=result,after=after,detail=detail,
                                               clock_samples=len(samples),timer_count=len(timers)))
    finally:
        owner.close()


def test_positive_timed_empty_options_are_refusal_only(soulrun,agent,tmp_path):
    core,store,commit,frame,owner,source,samples,timers=make_run(
        soulrun,agent,tmp_path,timed=True,empty=True,routes='exact',duration='10')
    try:
        result=submit(commit,frame,empty=True)
        before=state_receipt(store)
        if BASE:
            assert result['status']=='REJECTED' and result['errors'][0]['code']=='GATE_SHAPE_INVALID'
            assert not before['gates'] and not samples and not timers
            write_json(tmp_path/'receipt.json',dict(result=result,after=before))
            return
        assert result['status']=='WAITING_USER'
        qid=result['gate']['question_id']
        assert len(before['gates'])==1 and not timers and len(samples)==1
        original=before['gates'][0]['raw']
        assert original['options']==[{'intent':'cancel','kind':'cancel','label':'Reject'}]
        assert original['confirmation_window']['native_labels']=={}
        assert original['confirmation_window']['start_ns'] is None and original['confirmation_window']['deadline_ns'] is None
        assert 'untimed_confirmation' not in original
        wrong=observe(core.mark_confirmation_ready,store.cache_dir,qid)
        assert wrong['code']=='CONFIRM_CLOCK_CAPABILITY_ERROR'
        early=owner.answer_gate(qid,'1')
        assert early['errors'][0]['code']=='CONFIRM_NOT_READY'
        assert before==state_receipt(store)
        ready=owner.mark_confirmation_ready(qid)
        assert int(ready['deadline_ns'])-int(ready['start_ns'])==10_000_000_000
        assert len(timers)==1 and timers[0].active
        bad=owner.answer_gate(qid,'approve')
        assert bad['reason']=='INVALID_ANSWER' and bad['question_id']==qid
        after_bad=state_receipt(store)
        assert len(after_bad['gates'])==1 and not after_bad['gates'][0]['raw']['answered_at']
        rejected=owner.answer_gate(qid,'1')
        assert rejected['status']=='REJECTED_BY_USER' and rejected['error_type']=='confirm_rejected'
        assert not timers[0].active and timers[0].joined==1
        final=state_receipt(store)
        assert final['state']=='ABANDONED'
        terminal=final['gates'][0]['raw']
        assert terminal['resolution_kind']=='cancel' and terminal['confirmation_window']['start_ns']==ready['start_ns']
        assert not terminal['confirmation_window'].get('selection_binding')
        write_json(tmp_path/'receipt.json',dict(result=result,before=before,early=early,ready=ready,unlisted=bad,
          after_unlisted=after_bad,rejected=rejected,after=final,clock_samples=len(samples),timer=vars(timers[0])))
    finally:
        owner.close()


@pytest.mark.parametrize('variant', ['fake-execute','wrong-question'])
def test_wrong_timed_empty_menu_never_establishes_occurrence(soulrun,agent,tmp_path,variant):
    core,store,commit,frame,owner,source,samples,timers=make_run(
        soulrun,agent,tmp_path,timed=True,empty=True,routes='edge',duration='0')
    try:
        if variant=='fake-execute':
            result=submit(commit,frame,empty=False)
        else:
            result=submit(commit,frame,empty=True,question='A different question.')
        after=state_receipt(store)
        assert result['status']=='REJECTED' and not after['gates'] and not after['tickets']
        assert after['current']=={'name':'Ask','visit':1} and not samples and not timers
        write_json(tmp_path/'receipt.json',dict(variant=variant,result=result,after=after,clock_samples=0,timer_count=0))
    finally:
        owner.close()
