"""Native exact-once map settlement and original recovery on isolated worker evidence."""
from hashlib import sha256

import pytest

from soulrun import host
from test_map_first_dispatch import run_fixture


def _original_receipt(store):
    path, = store.cache_dir.glob("_map_first.*.result.json")
    return path, sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize("items,passed", [([], True), ([2], True), ([3], False)])
def test_actual_native_commit_once(soulrun, agent, tmp_path, monkeypatch, items, passed):
    with run_fixture(soulrun, agent, tmp_path, items=items, failure_path=not passed) as (core, dispatch, store, _, consumer, _):
        pin = None
        if items:
            worker = dispatch.dispatch_first(store, consumer)
            assert worker["assertion"] is passed and worker["exit_code"] == (0 if passed else 3)
            _, pin = _original_receipt(store)
        def refuse(*args, **kwargs):
            pytest.fail("Settlement must not launch a worker")
        monkeypatch.setattr(dispatch.subprocess, "Popen", refuse)
        committed = dispatch.settle_first(store, consumer, receipt_sha256=pin)
        assert committed["status"] == "COMMITTED"
        index = store.read_index()
        assert index["current"]["name"] == ("Engine.execute-report" if passed else "Recover")
        entry = core._catalog_entry(index, "Batch")
        cache = store.read_json(core._cache_path_for(store, index, entry, consumer.visit))
        assert cache["payload"]["status"] == ("PASS" if passed else "FAIL")
        assert cache["payload"].get("error_type") == (None if passed else "assertion_error")
        assert cache["payload"]["output"] == {}
        assert cache["machine"]["map_first_settlement"]["item_count"] == len(items)
        assert cache["machine"]["map_first_settlement"]["receipt_sha256"] == pin
        events = [row for row in core._read_ledger(store) if row.get("kind") == "commit" and row.get("node") == "Batch"]
        assert len(events) == 1
        with pytest.raises(dispatch.FirstDispatchError, match="MAP_ACTIVATION_UNAVAILABLE"):
            dispatch.settle_first(store, consumer, receipt_sha256=pin)
        assert len(list(store.cache_dir.glob("_map_first.*"))) == (2 if items else 0)


def test_pin_and_original_bytes_checked_before_native_commit(soulrun, agent, tmp_path):
    with run_fixture(soulrun, agent, tmp_path) as (core, dispatch, store, _, consumer, _):
        assert dispatch.dispatch_first(store, consumer)["state"] == "passed"
        result, pin = _original_receipt(store)
        raw = result.read_bytes()
        index = store.index_path.read_bytes()
        ledger = store.evidence_path.read_bytes()
        with pytest.raises(dispatch.FirstDispatchError, match="MAP_FIRST_RECEIPT_PIN_REQUIRED"):
            dispatch.settle_first(store, consumer)
        with pytest.raises(dispatch.FirstDispatchError, match="MAP_FIRST_RECEIPT_UNVERIFIED"):
            dispatch.settle_first(store, consumer, receipt_sha256="0" * 64)
        result.write_bytes(raw + b"\n")
        with pytest.raises(dispatch.FirstDispatchError, match="MAP_FIRST_RECEIPT_UNVERIFIED"):
            dispatch.settle_first(store, consumer, receipt_sha256=sha256(result.read_bytes()).hexdigest())
        result.write_bytes(raw)
        claim, = store.cache_dir.glob("_map_first.*.claim.json")
        claim.write_bytes(claim.read_bytes() + b"\n")
        with pytest.raises(dispatch.FirstDispatchError, match="MAP_FIRST_RECEIPT_UNVERIFIED"):
            dispatch.settle_first(store, consumer, receipt_sha256=pin)
        assert store.index_path.read_bytes() == index and store.evidence_path.read_bytes() == ledger
        assert core.serve(store.cache_dir)["node"]["name"] == "Batch"


def test_multiple_items_cannot_be_settled_after_first_only(soulrun, agent, tmp_path):
    with run_fixture(soulrun, agent, tmp_path, items=[2, 3], limit=2) as (core, dispatch, store, _, consumer, _):
        assert dispatch.dispatch_first(store, consumer)["state"] == "passed"
        _, pin = _original_receipt(store)
        with pytest.raises(dispatch.FirstDispatchError, match="MAP_FIRST_SETTLEMENT_SCOPE_UNAVAILABLE"):
            dispatch.settle_first(store, consumer, receipt_sha256=pin)
        assert core.serve(store.cache_dir)["node"]["name"] == "Batch"
        assert not any(e.get("node") == "Batch" for e in core._read_ledger(store))


def test_spawn_failure_is_retained_without_relaunch_or_settlement(soulrun, agent, tmp_path, monkeypatch):
    with run_fixture(soulrun, agent, tmp_path) as (core, dispatch, store, _, consumer, _):
        def unavailable(*args, **kwargs):
            raise OSError("Synthetic denial before creating a process")
        monkeypatch.setattr(dispatch.subprocess, "Popen", unavailable)
        assert dispatch.dispatch_first(store, consumer)["state"] == "spawn_failed"
        _, pin = _original_receipt(store)
        with pytest.raises(dispatch.FirstDispatchError, match="MAP_FIRST_RECEIPT_UNVERIFIED"):
            dispatch.settle_first(store, consumer, receipt_sha256=pin)
        with pytest.raises(dispatch.FirstDispatchError, match="MAP_FIRST_ALREADY_CLAIMED"):
            dispatch.dispatch_first(store, consumer)
        assert core.serve(store.cache_dir)["node"]["name"] == "Batch"


def test_native_partial_commit_rechecks_original_worker_before_recovery(soulrun, agent, tmp_path, monkeypatch):
    with run_fixture(soulrun, agent, tmp_path) as (core, dispatch, store, _, consumer, _):
        assert dispatch.dispatch_first(store, consumer)["state"] == "passed"
        result, pin = _original_receipt(store)
        raw = result.read_bytes()
        partial = host.engine("lib.partial_commit")
        def interrupt(*args, **kwargs):
            raise OSError("Synthetic interruption before native index replacement")
        with monkeypatch.context() as patch:
            patch.setattr(core, "_write_index", interrupt)
            with pytest.raises(OSError, match="before native index replacement"):
                dispatch.settle_first(store, consumer, receipt_sha256=pin)
        index = store.read_index()
        assert index["current"]["name"] == "Batch"
        row = partial.original_intent(store, index)
        assert row and partial.proof(store.cache_dir, index, row)
        result.write_bytes(raw + b"\n")
        assert partial.proof(store.cache_dir, index, row) is None
        result.write_bytes(raw)
        assert partial.proof(store.cache_dir, index, row)
        monkeypatch.setenv("SOULBOT_RESUME_INTERRUPTED_RUNS", "1")
        with monkeypatch.context() as patch:
            patch.setattr(dispatch.subprocess, "Popen", lambda *a, **kw: pytest.fail("Recovery must not launch"))
            served = core.serve(store.cache_dir)
        assert served["node"]["name"] == "Engine.execute-report"
        events = [row for row in core._read_ledger(store) if row.get("kind") == "commit" and row.get("node") == "Batch"]
        assert len(events) == 1 and result.read_bytes() == raw


@pytest.mark.parametrize("gate_state", ["unindexed", "delivery"])
def test_original_gate_prevents_work_and_settlement(soulrun, agent, tmp_path, monkeypatch, gate_state):
    with run_fixture(soulrun, agent, tmp_path, items=[]) as (_, dispatch, store, _, consumer, _):
        if gate_state == "unindexed":
            (store.cache_dir / "_gate.q001-unverified.json").write_bytes(b"{}")
        else:
            gate = host.engine("lib.gate_delivery")
            with store.lock():
                gate.append(store.cache_dir, store.read_index(), state="NEEDS_TEXT", attempts=1, allowance=2)
        monkeypatch.setattr(dispatch.subprocess, "Popen", lambda *a, **kw: pytest.fail("Gate must prevent process creation"))
        with pytest.raises(dispatch.FirstDispatchError, match="MAP_NATIVE_GATE_UNRESOLVED"):
            dispatch.dispatch_first(store, consumer)
        with pytest.raises(dispatch.FirstDispatchError, match="MAP_NATIVE_GATE_UNRESOLVED"):
            dispatch.settle_first(store, consumer)
        assert store.read_index()["current"]["name"] == "Batch"
        assert not list(store.cache_dir.glob("_map_first.*"))


@pytest.mark.parametrize("worker_started", [False, True])
def test_actual_stop_blocks_work_and_settlement(soulrun, agent, tmp_path, monkeypatch, worker_started):
    with run_fixture(soulrun, agent, tmp_path) as (core, dispatch, store, _, consumer, _):
        pin = None
        if worker_started:
            assert dispatch.dispatch_first(store, consumer)["state"] == "passed"
            _, pin = _original_receipt(store)
        assert host.stop(store.cache_dir, "private-map-fixture-stop")["action"] == "STOPPED"
        assert store.read_index()["run_state"] == "RUNNING"
        monkeypatch.setattr(dispatch.subprocess, "Popen", lambda *a, **kw: pytest.fail("Stop must prevent process creation"))
        with pytest.raises(dispatch.FirstDispatchError, match="RUN_STOPPED_BY_HUMAN"):
            dispatch.dispatch_first(store, consumer)
        with pytest.raises(dispatch.FirstDispatchError, match="RUN_STOPPED_BY_HUMAN"):
            dispatch.settle_first(store, consumer, receipt_sha256=pin)
        assert not any(e.get("node") == "Batch" for e in core._read_ledger(store))
        assert len(list(store.cache_dir.glob("_map_first.*"))) == (2 if worker_started else 0)
