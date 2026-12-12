"""Observe a real native Collect cut without minting or moving any authority."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, FrozenInstanceError
from hashlib import sha256
import json
from pathlib import Path

import pytest

from soulrun import SoulRunError, host
from test_convergence_hsaw_boundary import _answer_native_freeze
from test_independent_convergence_handoff import FILE, KEY, REFUSED, _setup
from test_serial_convergence_owner import _proposal


CHANGED = "CONVERGENCE_HANDOFF_EVIDENCE_CHANGED"


def _snapshot(store):
    return {path.relative_to(store.cache_dir).as_posix(): path.read_bytes()
            for path in store.cache_dir.rglob("*") if path.is_file()}


def _observe(store, source):
    return host.observe_claimed_convergence_recovery(store.cache_dir, entry_path=source)


def _refuses(store, source, *codes):
    before = _snapshot(store)
    with pytest.raises(SoulRunError) as failure:
        _observe(store, source)
    assert failure.value.code in codes
    assert _snapshot(store) == before


@pytest.fixture
def original(soulrun, agent, tmp_path):
    core, store, owner, entry, basis = _setup(soulrun, agent, tmp_path)
    try:
        yield core, store, owner, entry, basis
    finally:
        owner.close()


@pytest.fixture
def claimed(original):
    core, store, owner, entry, basis = original
    token = owner.prepare_handoff()
    current = host.claim_independent_convergence(store.cache_dir, entry_path=entry, token=token)
    try:
        assert store.read_index()[KEY]["state"] == "claimed"
        yield core, store, current, entry, basis, token
    finally:
        current.close()


def test_claimed_pristine_is_exact_metadata_without_authority(claimed):
    core, store, owner, entry, basis, token = claimed
    frozen = _snapshot(store)
    anchor_raw = frozen[FILE]
    intent = json.loads(anchor_raw)["intent"]
    index = store.read_index()
    evidence = _observe(store, entry)
    assert evidence == _observe(store, entry)
    assert evidence.status == "observed_only"
    assert (Path(evidence.cache_dir), Path(evidence.entry_path)) == (store.cache_dir, entry.resolve())
    assert (evidence.trace_id, evidence.session_id, evidence.engine_build_sha256) == (
        index["trace_id"], index["session_id"], index["engine_build_sha256"]
    )
    assert (evidence.node, evidence.visit, evidence.generation) == ("Sync", 1, 1)
    assert evidence.source_sha256 == sha256(entry.read_bytes()).hexdigest()
    assert evidence.index_sha256 == sha256(frozen[store.index_path.name]).hexdigest()
    assert evidence.index_cut_sha256 == intent["index_cut"]
    assert evidence.activation_sha256 == intent["activation"]
    assert evidence.handoff_intent_sha256 == index[KEY]["intent_sha256"] == sha256(anchor_raw).hexdigest()
    assert evidence.lifecycle_sha256 == intent["lifecycle_sha256"]
    assert evidence.ledger_sha256 == sha256(frozen[store.evidence_path.name]).hexdigest()
    assert evidence.basis_sha256 == intent["basis_sha256"]
    assert evidence.authored_order == tuple(basis["authored_order"]) == ("Left", "Right")
    assert evidence.received_order == tuple(basis["actual_order"]) == ("Right", "Left")
    assert tuple(child.branch for child in evidence.children) == evidence.authored_order
    for child, claim_sha in zip(evidence.children, intent["child_claims"], strict=True):
        receipt = owner._receipts[child.branch]
        assert child.trace_id == receipt["trace"]
        assert child.claim_sha256 == claim_sha == receipt["claim_sha256"]
        for name in ("work_sha256", "work_entry_hash", "terminal_sha256", "ledger_sha256"):
            assert getattr(child, name) == receipt[name]
    document = asdict(evidence)
    rendered = json.dumps(document, default=str)
    assert all(secret not in rendered for secret in (token, json.loads(anchor_raw)["authenticator"], '"output"'))
    assert set(document) == {
        "status", "cache_dir", "entry_path", "engine_build_sha256", "trace_id", "session_id",
        "node", "visit", "generation", "source_sha256", "index_sha256", "index_cut_sha256",
        "activation_sha256", "handoff_intent_sha256", "lifecycle_sha256", "ledger_sha256",
        "basis_sha256", "authored_order", "received_order", "children",
    }
    with pytest.raises(FrozenInstanceError):
        evidence.generation = 2
    with pytest.raises(FrozenInstanceError):
        evidence.children[0].branch = "Other"
    with pytest.raises(SoulRunError, match=REFUSED):
        host.claim_independent_convergence(store.cache_dir, entry_path=entry, token=token)
    with pytest.raises(core.EngineError, match="CONVERGENCE_OWNER_REQUIRED"):
        core.serve(store.cache_dir)
    assert _snapshot(store) == frozen and owner.basis() == basis


def test_unissued_and_offered_are_not_an_observation(original):
    _, store, owner, entry, _ = original
    _refuses(store, entry, REFUSED)
    owner.prepare_handoff()
    assert store.read_index()[KEY]["state"] == "offered"
    _refuses(store, entry, REFUSED)


def test_same_bytes_at_wrong_entry_are_refused(claimed):
    _, store, _, entry, _, _ = claimed
    # Keep the original registered package intact so this isolates entry identity.
    other = entry.parents[3] / "different-entry.aisop.json"
    other.write_bytes(entry.read_bytes())
    _refuses(store, other, CHANGED)


@pytest.mark.parametrize("anchor", ["missing-file", "missing-index", "changed-file", "changed-index"])
def test_original_handoff_anchors_are_required(claimed, anchor):
    _, store, _, entry, _, _ = claimed
    path = store.cache_dir / FILE
    if anchor == "missing-file":
        path.unlink()
    elif anchor == "changed-file":
        path.write_bytes(path.read_bytes() + b"\n")
    else:
        with store.lock():
            index = store.read_index()
            if anchor == "missing-index":
                index.pop(KEY)
            else:
                index[KEY]["intent_sha256"] = "f" * 64
            store.write_index(index)
    _refuses(store, entry, REFUSED, CHANGED, "CONVERGENCE_PROOF_CHANGED")


@pytest.mark.parametrize("evidence", ["child-claim", "child-ledger", "parent-ledger"])
def test_changed_original_receipts_are_refused(claimed, evidence):
    core, store, owner, entry, _, _ = claimed
    child = owner._children["Right"]
    path = {"child-claim": child.claim,
            "child-ledger": core.RunStore(child.cache).evidence_path,
            "parent-ledger": store.evidence_path}[evidence]
    path.write_bytes(path.read_bytes() + b"\n")
    _refuses(store, entry, CHANGED, "CONVERGENCE_CHILD_RECEIPT_CHANGED")


def test_real_stop_refuses_without_writing(claimed):
    _, store, _, entry, _, _ = claimed
    assert host.stop(store.cache_dir, "synthetic-observation-stop")["action"] == "STOPPED"
    _refuses(store, entry, "RUN_STOPPED_BY_HUMAN")


def test_already_served_is_not_pristine(claimed):
    _, store, owner, entry, _, _ = claimed
    assert owner.serve()["node"]["name"] == "Sync"
    _refuses(store, entry, REFUSED, CHANGED)


def test_real_orphan_collect_intent_is_preserved(claimed, monkeypatch):
    core, store, owner, entry, basis, _ = claimed
    proposal = _proposal(owner, "Sync", basis["output"])
    write_index = core._write_index

    def interrupted(active, index):
        if active.cache_dir == store.cache_dir and index["current"]["name"] == "After":
            raise OSError("synthetic original Collect index cut")
        return write_index(active, index)

    with monkeypatch.context() as patch:
        patch.setattr(core, "_write_index", interrupted)
        with pytest.raises(OSError, match="Collect index cut"):
            owner.commit("Sync", proposal)
    partial = host.engine("lib.partial_commit")
    assert partial.original_intent(store, store.read_index())
    _refuses(store, entry, REFUSED, CHANGED)


def test_real_hsaw_continuation_remains_refused(claimed):
    core, store, owner, entry, _, _ = claimed
    _, paused, question, answer = _answer_native_freeze(core, store, owner, "Sync", "1")
    assert paused["status"] == "WAITING_USER" and answer["status"] == "ANSWERED"
    assert store.read_json(store.gate_path(question))["hsaw"]
    _refuses(store, entry, "CONVERGENCE_CONTINUATION_UNSUPPORTED")


@pytest.mark.parametrize("held", ["parent", "child"])
def test_observation_yields_at_occupied_native_lock(claimed, held):
    core, store, owner, entry, _, _ = claimed
    active = store if held == "parent" else core.RunStore(owner._children["Right"].cache)
    before = _snapshot(store)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with active.lock():
            result = pool.submit(_observe, store, entry)
            with pytest.raises(SoulRunError, match="LOCK_TIMEOUT"):
                result.result(timeout=8)
    assert _snapshot(store) == before
    assert _observe(store, entry).status == "observed_only"
