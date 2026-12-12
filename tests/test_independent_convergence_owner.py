"""Real SDK independent roots, native Collect and original forward recovery."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys
from threading import Barrier, Event

import pytest

from helpers import route_payload
from soulrun import SoulRunError, host
from test_serial_convergence_owner import _frozen, _proposal, _start


REPORT = (
    "The separately owned ordinary branch used its original local authored step and its exact "
    "assigned input in a separate SDK cache. The local Work result has one original native "
    "commit, and the native run has emitted accounting and its terminal answer. This local "
    "fixture did not request any tools, use external accounts, use the network, or make any "
    "external effect. The parent retains its own original authority and may qualify this "
    "receipt through the SDK once. The separate terminal ticket preserves both the original "
    "branch result and the independently written evidence ledger. The report is a local "
    "fixture and is not a replacement for the original native evidence."
)


def _owner(soulrun, agent, tmp_path):
    core, store, ctx, path = _start(soulrun, agent, tmp_path, unbound=True)
    owner = host.bind_independent_convergence(ctx, entry_path=path)
    assert owner.commit("Fork", _proposal(owner, "Fork", {"local": "fork"}))["next"]["node"] == "Sync"
    return core, store, owner


def _land(branch):
    first = branch.serve()
    assert first["node"]["name"] == "Router.match"
    assert branch.commit("Router.match", route_payload(first, "owned_join_branch"))["status"] == "COMMITTED"
    start = branch.serve()["payload_skeleton"]
    start.update(output="Work", outer_nodes_in_path=["Work"], user_summary="Plan this original branch.")
    routed = branch.commit("Router.cache-setup", start)
    if routed["status"] != "COMMITTED":
        pytest.fail(json.dumps(routed, ensure_ascii=True))
    return _proposal(branch, "Work", None)


def _finish(branch, work, value):
    work["output"] = value
    worked = branch.commit("Work", work)
    if worked["status"] != "COMMITTED":
        pytest.fail(json.dumps(worked, ensure_ascii=True))
    report = branch.serve()["payload_skeleton"]
    report.update(user_summary=REPORT, explain="Preserve original work.")
    report["semantics"].update(intent="Local branch.", result_summary="Original evidence.", functional_status="PASS")
    for row in report["semantics"]["per_node"]:
        row.update(material_action="Preserve original work.", result="Committed.")
    assert branch.commit("Engine.execute-report", report)["status"] == "COMMITTED"
    final = branch.serve()["payload_skeleton"]
    final["semantics"]["final_answer"] = REPORT
    assert branch.commit("Engine.final-answer", final)["status"] == "COMMITTED"


def _pair(core, owner):
    left = owner.launch_branch("Left")
    right = owner.launch_branch("Right")
    with pytest.raises(SoulRunError, match="CONVERGENCE_BRANCH_NOT_AVAILABLE"):
        owner.launch_branch("Left")
    with pytest.raises(SoulRunError, match="CONVERGENCE_CHILD_NOT_COMPLETED"):
        owner.receive_branch("Right")
    cache = owner._children["Right"].cache
    with pytest.raises(core.EngineError, match="CONVERGENCE_CHILD_OWNER_REQUIRED"):
        core.serve(cache)
    with pytest.raises(core.EngineError, match="CONVERGENCE_CHILD_OWNER_REQUIRED"):
        core.commit(cache, "Router.match", "{}")
    barrier = Barrier(3)
    right_recorded = Event()

    def exercise(side, handle, value):
        work = _land(handle)
        barrier.wait(timeout=30)
        if side == "Left":
            assert right_recorded.wait(timeout=30)
        _finish(handle, work, value)
        receipt = owner.receive_branch(side)
        if side == "Right":
            with pytest.raises(SoulRunError, match="CONVERGENCE_BOTH_REQUIRED"):
                owner.serve()
            right_recorded.set()
        return receipt

    with ThreadPoolExecutor(max_workers=2) as pool:
        work_left = pool.submit(exercise, "Left", left, {"value": 7})
        work_right = pool.submit(exercise, "Right", right, {"array": [13, None]})
        barrier.wait(timeout=30)
        right_pin = work_right.result(timeout=30)
        left_pin = work_left.result(timeout=30)
    assert left_pin["trace_id"] != right_pin["trace_id"]
    with pytest.raises(SoulRunError, match="CONVERGENCE_BRANCH_NOT_AVAILABLE"):
        owner.receive_branch("Right")
    basis = owner.basis()
    assert basis["actual_order"] == ["Right", "Left"]
    assert basis["authored_order"] == ["Left", "Right"]
    assert basis["output"] == {"results": [{"value": 7}, {"array": [13, None]}]}
    return basis


def test_actual_independent_fork_commits_once_in_author_order(soulrun, agent, tmp_path):
    core, store, owner = _owner(soulrun, agent, tmp_path)
    basis = _pair(core, owner)
    payload = _proposal(owner, "Sync", basis["output"])
    rejected = dict(payload, output={"results": basis["output"]["results"][::-1]})
    assert owner.commit("Sync", rejected)["errors"][0]["code"] == "CONVERGENCE_OUTPUT_CHANGED"
    assert owner.commit("Sync", payload)["next"]["node"] == "After"
    stable = _frozen(store)
    assert owner.commit("Sync", payload)["errors"][0]["code"] == "NODE_MISMATCH"
    assert _frozen(store) == stable
    assert owner.serve()["node"]["name"] == "After"
    ledger = core._read_ledger(store)
    assert not core.ledger_errors(ledger)
    assert [row["node"] for row in ledger if row["kind"] == "commit"][-2:] == ["Fork", "Sync"]
    assert all(node not in store.read_index()["nodes"] for node in ("Left", "Right"))


def test_original_independent_recovery_and_stop_priority(soulrun, agent, tmp_path, monkeypatch, subprocess_env):
    core, store, owner = _owner(soulrun, agent, tmp_path)
    basis = _pair(core, owner)
    payload = _proposal(owner, "Sync", basis["output"])
    original = core._write_index

    def cut(active, index):
        if active.cache_dir == store.cache_dir and index["current"]["name"] == "After":
            raise OSError("isolated independent index cut")
        return original(active, index)

    with monkeypatch.context() as patch:
        patch.setattr(core, "_write_index", cut)
        with pytest.raises(OSError, match="isolated independent index cut"):
            owner.commit("Sync", payload)
    index = store.read_index()
    assert index["current"]["name"] == "Sync"
    partial = host.engine("lib.partial_commit")
    intent = partial.original_intent(store, index)
    assert intent and partial.proof(store.cache_dir, index, intent) is None
    with owner._scope():
        assert partial.proof(store.cache_dir, index, intent)
    original_ledger = store.evidence_path.read_bytes()
    monkeypatch.setenv("SOULBOT_RESUME_INTERRUPTED_RUNS", "1")
    with pytest.raises(core.EngineError, match="CONVERGENCE_OWNER_REQUIRED"):
        core.serve(store.cache_dir)
    fresh = """
import sys
from soulrun import host
core = host.engine('lib.engine_core')
for action in (lambda: core.serve(sys.argv[1]), lambda: core.commit(sys.argv[1], "Sync", "{}")):
    try:
        action()
    except core.EngineError as error:
        assert error.code == "CONVERGENCE_OWNER_REQUIRED"
        print(error.code)
    else:
        raise RuntimeError("a fresh process had original recovery authority")
"""
    held = _frozen(store)
    witness = subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", fresh, str(store.cache_dir)],
                             env=subprocess_env, capture_output=True, timeout=18)
    assert witness.returncode == 0, witness.stderr
    assert witness.stdout.splitlines() == [b"CONVERGENCE_OWNER_REQUIRED"] * 2
    assert _frozen(store) == held
    assert owner.serve()["node"]["name"] == "After"
    assert store.evidence_path.read_bytes() == original_ledger


def test_late_child_and_parent_stop_fence(soulrun, agent, tmp_path):
    core, store, owner = _owner(soulrun, agent, tmp_path)
    left = owner.launch_branch("Left")
    work = _land(left)
    original = owner._children["Left"]
    child = core.RunStore(original.cache)
    saved = _frozen(child)
    stop = host.stop(store.cache_dir, "original-owner-stop")
    assert stop["action"] == "STOPPED"
    parent = _frozen(store)
    with pytest.raises(SoulRunError, match="RUN_STOPPED_BY_HUMAN"):
        left.commit("Work", work)
    with pytest.raises(SoulRunError, match="RUN_STOPPED_BY_HUMAN"):
        owner.receive_branch("Left")
    with pytest.raises(SoulRunError, match="RUN_STOPPED_BY_HUMAN"):
        owner.launch_branch("Right")
    assert _frozen(store) == parent and _frozen(child) == saved



def test_child_raw_entries_stay_fenced_if_parent_claim_is_missing(soulrun, agent, tmp_path):
    core, parent, owner = _owner(soulrun, agent, tmp_path)
    owner.launch_branch("Left")
    child = core.RunStore(owner._children["Left"].cache)
    assert not child.exists_path(child.evidence_path)
    before = child.read_bytes(child.index_path)
    claim = parent.cache_dir / "_native_serial_convergence.json"
    moved = claim.with_suffix(".retained.json")
    claim.rename(moved)
    try:
        with pytest.raises(core.EngineError, match="CONVERGENCE_CHILD_OWNER_REQUIRED"):
            core.serve(child.cache_dir)
        with pytest.raises(core.EngineError, match="CONVERGENCE_CHILD_OWNER_REQUIRED"):
            core.commit(child.cache_dir, "Router.match", "{}")
        with pytest.raises(core.EngineError, match="CONVERGENCE_CHILD_OWNER_REQUIRED"):
            core.answer_gate(child.cache_dir, "q000", "1")
        assert child.read_bytes(child.index_path) == before
        assert not child.exists_path(child.evidence_path)
    finally:
        moved.rename(claim)


def test_native_hsaw_refuses_independent_collection_after_continue(soulrun, agent, tmp_path):
    from test_convergence_hsaw_boundary import _answer_native_freeze

    core, store, owner = _owner(soulrun, agent, tmp_path)
    _pair(core, owner)
    _answer_native_freeze(core, store, owner, "Sync", "1")
    stable = _frozen(store)
    with pytest.raises(SoulRunError, match="CONVERGENCE_CONTINUATION_UNSUPPORTED"):
        owner.serve()
    with pytest.raises(SoulRunError, match="CONVERGENCE_CONTINUATION_UNSUPPORTED"):
        owner.receive_branch("Left")
    assert _frozen(store) == stable


def test_child_commit_that_already_holds_native_lock_precedes_stop(soulrun, agent, tmp_path, monkeypatch):
    core, parent, owner = _owner(soulrun, agent, tmp_path)
    left = owner.launch_branch("Left")
    child = core.RunStore(owner._children["Left"].cache)
    work = _land(left)
    work["output"] = {"approved_test_value": "already holding native lock"}
    work_holds_lock = Event()
    stop_entered = Event()
    release = Event()
    original_commit = core._commit_locked
    stop_flow = host.engine("lib.stop_flow")
    original_lock = stop_flow.lifecycle_lock

    def observed_commit(store, index, run_input, program, name, payload, *args, **kwargs):
        if store.cache_dir == child.cache_dir and name == "Work":
            work_holds_lock.set()
            assert release.wait(15)
        return original_commit(store, index, run_input, program, name, payload, *args, **kwargs)

    def observed_stop_lock(cache_dir):
        if Path(cache_dir) == parent.cache_dir:
            stop_entered.set()
        return original_lock(cache_dir)

    monkeypatch.setattr(core, "_commit_locked", observed_commit)
    monkeypatch.setattr(stop_flow, "lifecycle_lock", observed_stop_lock)
    with ThreadPoolExecutor(max_workers=2) as pool:
        request = pool.submit(left.commit, "Work", work)
        assert work_holds_lock.wait(15)
        stop = pool.submit(host.stop, parent.cache_dir, "competing-stop")
        try:
            assert stop_entered.wait(15)
            assert not stop.done()
        finally:
            release.set()
        committed = request.result(timeout=15)
        assert committed["status"] == "COMMITTED", committed
        assert stop.result(timeout=15)["action"] == "STOPPED"
    assert child.read_index()["current"]["name"] == "Engine.execute-report"
    stable = _frozen(child)
    with pytest.raises(SoulRunError, match="RUN_STOPPED_BY_HUMAN"):
        left.serve()
    assert _frozen(child) == stable
