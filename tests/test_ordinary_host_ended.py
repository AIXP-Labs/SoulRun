"""Report a host-ended ordinary wait without a clock, human decision or replay."""
import pytest

from conftest import write_json
from test_confirmation_no_interface_and_empty import make_run, observe, state_receipt, submit


@pytest.mark.parametrize("presentation", ["pending", "delivered", "ready"])
def test_reportable_host_end_retires_the_original_wait(soulrun, agent, tmp_path, presentation):
    core, store, commit, frame, _, _, samples, timers = make_run(
        soulrun, agent, tmp_path, routes="exact", local_success=True,
    )
    cache = store.cache_dir
    opened = submit(commit, frame, empty=False)
    assert opened["status"] == "WAITING_USER"
    qid = opened["gate"]["question_id"]
    if presentation == "delivered":
        assert core.mark_delivered(cache, qid)["status"] == "DELIVERED"
    if presentation == "ready":
        assert core.mark_confirmation_ready(cache, qid)["wait_kind"] == "untimed"
    result = core.end_confirmation(cache, qid, reason="host_ended")
    assert result["status"] == "CONFIRM_TIMEOUT"
    assert result["reason"] == "host_ended" and result["wait_kind"] == "untimed"
    assert result["error_type"] == "confirm_timeout" and result["answer_valid"] is False
    assert result["question_id"] == qid and result["next"]["node"] == "TimeoutExact"
    assert result["failure"]["monotonic_ns"] is None and not samples and not timers
    finished = state_receipt(store)
    assert finished["gates"][0]["raw"]["answered_at"] is None
    assert finished["gates"][0]["raw"]["consumed_by_commit"] is False
    assert finished["tickets"][0]["state"] == "RETIRED"
    assert core.end_confirmation(cache, qid, reason="host_ended") == result
    status = core.answer_gate(cache, qid, "2", by="host")
    assert status["status"] == "REJECTED"
    assert state_receipt(store) == finished
    ledger = core._read_ledger(store)
    assert not core.ledger_errors(ledger)
    assert [row["reason"] for row in ledger if row["kind"] == "confirmation_wait_end"] == ["host_ended"]
    assert not any(row["kind"] == "gate_answer" for row in ledger)
    assert core.serve(cache)["node"]["name"] == "TimeoutExact"


def test_whole_run_stop_is_never_reported_as_wait_end(soulrun, agent, tmp_path):
    core, store, commit, frame, *_ = make_run(soulrun, agent, tmp_path, routes="exact", local_success=True)
    cache = store.cache_dir
    qid = submit(commit, frame, empty=False)["gate"]["question_id"]
    assert core.mark_confirmation_ready(cache, qid)["status"] == "DELIVERED"
    write_json(cache / "_host_lifecycle.json", {"stop": {"stop_id": "s-1", "state": "OPEN"}})
    before = state_receipt(store)
    refusal = observe(core.end_confirmation, cache, qid, reason="host_ended")
    assert refusal["code"] == "CONFIRM_WAIT_STOPPED"
    assert state_receipt(store) == before
    assert not any(row["kind"] == "confirmation_wait_end" for row in core._read_ledger(store))


def test_host_end_does_not_take_ownership_of_the_timed_api(soulrun, agent, tmp_path):
    core, store, commit, frame, owner, _, samples, timers = make_run(
        soulrun, agent, tmp_path, timed=True, empty=True, routes="exact",
    )
    try:
        qid = submit(commit, frame, empty=True)["gate"]["question_id"]
        before = state_receipt(store)
        original_clock_reads = len(samples)
        result = observe(core.end_confirmation, store.cache_dir, qid, reason="host_ended")
        assert result["code"] == "CONFIRM_END_REASON_INVALID"
        assert state_receipt(store) == before and len(samples) == original_clock_reads and not timers
    finally:
        owner.close()
