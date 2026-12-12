"""Planned convergence handoff retains its exact native receipts and ownership fence."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from soulrun import SoulRunError, host
from test_independent_convergence_owner import _owner, _pair
from test_serial_convergence_owner import _frozen, _proposal


FENCED = "CONVERGENCE_HANDOFF_OWNER_FENCED"
REFUSED = "CONVERGENCE_HANDOFF_UNAVAILABLE"
FILE = "_native_join_handoff.json"
KEY = "native_join_handoff"


def _setup(soulrun, agent, tmp_path):
    core, store, old = _owner(soulrun, agent, tmp_path)
    basis = _pair(core, old)
    source = agent / "aiap/demo_aiap/main.aisop.json"
    return core, store, old, source, basis


def test_planned_transfer_fences_old_and_consumes_once(soulrun, agent, tmp_path):
    core, store, old, source, basis = _setup(soulrun, agent, tmp_path)
    saved = _frozen(store)
    with pytest.raises(SoulRunError, match=REFUSED):
        host.claim_independent_convergence(store.cache_dir, entry_path=source, token="0" * 64)
    assert _frozen(store) == saved and old.basis() == basis
    secret = old.prepare_handoff()
    assert len(secret) == 64
    for path in (store.cache_dir / FILE, store.index_path):
        assert secret.encode() not in store.read_bytes(path)
    assert store.read_index()[KEY]["state"] == "offered"
    with pytest.raises(SoulRunError, match=FENCED):
        old.serve()
    with pytest.raises(SoulRunError, match=FENCED):
        old.receive_branch("Left")
    with pytest.raises(core.EngineError, match="CONVERGENCE_OWNER_REQUIRED"):
        core.serve(store.cache_dir)
    frozen = _frozen(store)
    with pytest.raises(SoulRunError, match=REFUSED):
        host.claim_independent_convergence(store.cache_dir, entry_path=source, token="0" * 64)
    assert _frozen(store) == frozen
    new = host.claim_independent_convergence(store.cache_dir, entry_path=source, token=secret)
    assert store.read_index()[KEY]["state"] == "claimed"
    assert new.basis() == basis and _frozen(store)[1] == saved[1]
    with pytest.raises(SoulRunError, match=REFUSED):
        host.claim_independent_convergence(store.cache_dir, entry_path=source, token=secret)
    with pytest.raises(SoulRunError, match=FENCED):
        old.basis()
    payload = _proposal(new, "Sync", basis["output"])
    assert new.commit("Sync", payload)["next"]["node"] == "After"
    frozen = _frozen(store)
    assert new.commit("Sync", payload)["errors"][0]["code"] == "NODE_MISMATCH"
    assert _frozen(store) == frozen


def test_either_missing_fence_fails_closed(soulrun, agent, tmp_path):
    _, store, old, source, _ = _setup(soulrun, agent, tmp_path)
    secret = old.prepare_handoff()
    path = store.cache_dir / FILE
    retained = path.with_suffix(".retained")
    path.rename(retained)
    try:
        with pytest.raises(SoulRunError, match=FENCED):
            old.basis()
        with pytest.raises(SoulRunError, match="CONVERGENCE_PROOF_CHANGED"):
            host.claim_independent_convergence(store.cache_dir, entry_path=source, token=secret)
    finally:
        retained.rename(path)
    with store.lock():
        index = store.read_index()
        anchor = index.pop(KEY)
        store.write_index(index)
    try:
        with pytest.raises(SoulRunError, match=FENCED):
            old.basis()
        with pytest.raises(SoulRunError, match=REFUSED):
            host.claim_independent_convergence(store.cache_dir, entry_path=source, token=secret)
    finally:
        with store.lock():
            index[KEY] = anchor
            store.write_index(index)
    assert host.claim_independent_convergence(store.cache_dir, entry_path=source, token=secret).basis()


def test_stop_after_offer_blocks_claim(soulrun, agent, tmp_path):
    _, store, owner, source, _ = _setup(soulrun, agent, tmp_path)
    secret = owner.prepare_handoff()
    assert host.stop(store.cache_dir, "handoff-stop")["action"] == "STOPPED"
    frozen = _frozen(store)
    with pytest.raises(SoulRunError, match="RUN_STOPPED_BY_HUMAN"):
        host.claim_independent_convergence(store.cache_dir, entry_path=source, token=secret)
    assert _frozen(store) == frozen and store.read_index()[KEY]["state"] == "offered"


def test_prepare_after_interrupted_collect_never_issues(soulrun, agent, tmp_path, monkeypatch):
    core, store, owner, _, basis = _setup(soulrun, agent, tmp_path)
    proposal = _proposal(owner, "Sync", basis["output"])
    original = core._write_index

    def cut(active, index):
        if active.cache_dir == store.cache_dir and index["current"]["name"] == "After":
            raise OSError("original collect index cut")
        return original(active, index)

    with monkeypatch.context() as patch:
        patch.setattr(core, "_write_index", cut)
        with pytest.raises(OSError, match="original collect index cut"):
            owner.commit("Sync", proposal)
    frozen = _frozen(store)
    with pytest.raises(SoulRunError, match=REFUSED):
        owner.prepare_handoff()
    assert _frozen(store) == frozen and not store.exists_path(store.cache_dir / FILE)


def test_two_claimants_one_eligible(soulrun, agent, tmp_path):
    _, store, owner, source, basis = _setup(soulrun, agent, tmp_path)
    secret = owner.prepare_handoff()
    ready = Barrier(2)

    def attempt():
        ready.wait(timeout=15)
        try:
            return host.claim_independent_convergence(store.cache_dir, entry_path=source, token=secret)
        except SoulRunError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        clients = (pool.submit(attempt), pool.submit(attempt))
        outcomes = [client.result(timeout=30) for client in clients]
    assert outcomes.count(REFUSED) == 1
    accepted, = (item for item in outcomes if item != REFUSED)
    assert accepted.basis() == basis


def test_offer_index_write_failure_keeps_old_fenced(soulrun, agent, tmp_path, monkeypatch):
    core, store, owner, source, _ = _setup(soulrun, agent, tmp_path)
    original = core.RunStore.write_index

    def cut(active, index):
        if active.cache_dir == store.cache_dir and KEY in index:
            raise OSError("offer interrupted before index")
        return original(active, index)

    with monkeypatch.context() as patch:
        patch.setattr(core.RunStore, "write_index", cut)
        with pytest.raises(OSError, match="offer interrupted before index"):
            owner.prepare_handoff()
    assert store.exists_path(store.cache_dir / FILE) and KEY not in store.read_index()
    with pytest.raises(SoulRunError, match=FENCED):
        owner.basis()
    with pytest.raises(SoulRunError, match=FENCED):
        owner.prepare_handoff()
    with pytest.raises(SoulRunError, match=REFUSED):
        host.claim_independent_convergence(store.cache_dir, entry_path=source, token="0" * 64)



def test_claim_index_commits_then_caller_never_receives_owner(soulrun, agent, tmp_path, monkeypatch):
    core, store, old, source, _ = _setup(soulrun, agent, tmp_path)
    secret = old.prepare_handoff()
    original = core.RunStore.write_index

    def interrupted(active, index):
        result = original(active, index)
        if active.cache_dir == store.cache_dir and index.get(KEY, {}).get("state") == "claimed":
            raise OSError("claimed persisted before caller could receive owner")
        return result

    with monkeypatch.context() as patch:
        patch.setattr(core.RunStore, "write_index", interrupted)
        with pytest.raises(OSError, match="claimed persisted"):
            host.claim_independent_convergence(store.cache_dir, entry_path=source, token=secret)
    assert store.read_index()[KEY]["state"] == "claimed"
    frozen = _frozen(store)
    with pytest.raises(SoulRunError, match=FENCED):
        old.basis()
    with pytest.raises(SoulRunError, match=REFUSED):
        host.claim_independent_convergence(store.cache_dir, entry_path=source, token=secret)
    with pytest.raises(core.EngineError, match="CONVERGENCE_OWNER_REQUIRED"):
        core.serve(store.cache_dir)
    assert _frozen(store) == frozen


def test_collect_already_served_cannot_offer(soulrun, agent, tmp_path):
    _, store, old, _, _ = _setup(soulrun, agent, tmp_path)
    assert old.serve()["node"]["name"] == "Sync"
    frozen = _frozen(store)
    with pytest.raises(SoulRunError, match=REFUSED):
        old.prepare_handoff()
    assert _frozen(store) == frozen and not store.exists_path(store.cache_dir / FILE)
