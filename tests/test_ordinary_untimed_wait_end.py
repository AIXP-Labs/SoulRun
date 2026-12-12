"""Original ordinary wait closure and the separate empty-list boundary."""
import pytest
from test_confirmation_no_interface_and_empty import make_run, observe, state_receipt, submit


@pytest.mark.parametrize("route,handler,reason", [
    ("exact","TimeoutExact","cancelled"),
    ("default","Default","cancelled"),
    ("edge","Edge","cancelled"),
    ("edge","Edge","no_interface"),
])
def test_original_untimed_wait_ends_without_a_clock(soulrun,agent,tmp_path,route,handler,reason):
    core,store,commit,frame,_,_,samples,timers=make_run(soulrun,agent,tmp_path,routes=route,local_success=True)
    opened=submit(commit,frame,empty=False)
    assert opened["status"]=="WAITING_USER"
    qid=opened["gate"]["question_id"]
    before=state_receipt(store)
    if reason=="cancelled":
        early=observe(core.end_confirmation,store.cache_dir,qid,reason=reason)
        assert early["code"]=="CONFIRM_NOT_READY" and state_receipt(store)==before
        ready=core.mark_confirmation_ready(store.cache_dir,qid)
        assert ready["status"]=="DELIVERED" and ready["wait_kind"]=="untimed"
        assert core.mark_confirmation_ready(store.cache_dir,qid)==ready
    result=core.end_confirmation(store.cache_dir,qid,reason=reason)
    assert result["status"]=="CONFIRM_TIMEOUT" and result["reason"]==reason
    assert result["question_id"]==qid and result["wait_kind"]=="untimed"
    assert result["next"]["node"]==handler and not samples and not timers
    final=state_receipt(store)
    assert final["current"]["name"]==handler and len(final["gates"])==1
    assert final["gates"][0]["raw"]["confirmation_failure"]["monotonic_ns"] is None
    assert not final["gates"][0]["raw"]["answered_at"]
    assert core.serve(store.cache_dir)["node"]["name"]==handler
    assert len([row for row in core._read_ledger(store)
                if row["kind"]=="confirmation_wait_end" and row["question_id"]==qid])==1
