"""Native recovery of one pre-enrolled, claimed and pristine Collect."""

from dataclasses import replace
from hashlib import sha256
import json
from secrets import token_hex

import pytest

from soulrun import SoulRunError, host
from test_independent_convergence_owner import _pair
from test_serial_convergence_owner import _proposal, _start


KEY = "native_join_handoff"
HANDOFF = "_native_join_handoff.json"
RECOVERY = "_native_join_recovery.json"
FENCED = "CONVERGENCE_HANDOFF_OWNER_FENCED"
UNAVAILABLE = "CONVERGENCE_RECOVERY_UNAVAILABLE"
HANDOFF_UNAVAILABLE = "CONVERGENCE_HANDOFF_UNAVAILABLE"
INVALID = "CONVERGENCE_RECOVERY_PROOF_INVALID"


class _Claimed(tuple):
    def __repr__(self):
        return "<isolated claimed convergence fixture>"


def _setup(soulrun, agent, root, *, opt_in=True):
    core, store, ctx, source = _start(soulrun, agent, root, unbound=True)
    bearer = token_hex(32)
    pin = host.convergence_recovery_commitment(bearer, trace_id=ctx.data["trace_id"]) if opt_in else None
    old = host.bind_independent_convergence(ctx, entry_path=source, recovery_commitment=pin)
    assert old.commit("Fork", _proposal(old, "Fork", {"local": "fork"}))["next"]["node"] == "Sync"
    basis = _pair(core, old)
    token = old.prepare_handoff()
    holder = host.claim_independent_convergence(store.cache_dir, entry_path=source, token=token)
    observed = host.observe_claimed_convergence_recovery(store.cache_dir, entry_path=source)
    return _Claimed((core, store, source, holder, observed, bearer, token, basis))


@pytest.fixture
def claimed(soulrun, agent, tmp_path):
    return _setup(soulrun, agent, tmp_path)


def _files(store):
    return {
        path.relative_to(store.cache_dir).as_posix(): path.read_bytes()
        for path in store.cache_dir.rglob("*")
        if path.is_file()
    }


def _recover(store, source, observed, consume):
    return host.recover_claimed_convergence(store.cache_dir, entry_path=source, expected=observed, consume=consume)


def _never_consume(_):
    pytest.fail("A refused native cut must not consume its external grant.")


def _exact_refusal(code, call):
    with pytest.raises(SoulRunError) as raised:
        call()
    assert raised.value.code == code


def _sync_commits(core, store):
    return [
        entry for entry in core._read_ledger(store)
        if entry["kind"] == "commit" and entry["node"] == "Sync"
    ]


def _validate_native_anchor(index, receipt, original, prior_index):
    assert index[KEY]["generation"] == 2 and index[KEY]["state"] == "claimed"
    assert index[KEY]["intent_sha256"] == sha256(original).hexdigest()
    assert index[KEY]["recovery_sha256"] == sha256(receipt).hexdigest()
    parsed = json.loads(receipt)
    assert parsed["generation"] == 2
    assert parsed["handoff_sha256"] == sha256(original).hexdigest()
    assert parsed["prior_index_sha256"] == sha256(prior_index).hexdigest()
    return parsed


def test_replacement_publishes_one_owner_and_settles_original_collect(claimed, capsys):
    core, store, source, holder, observed, bearer, token, basis = claimed
    before = _files(store)
    consumed = []

    def consume(actual):
        assert actual == observed and consumed == []
        assert _files(store)[HANDOFF] == before[HANDOFF] and not (store.cache_dir / RECOVERY).exists()
        consumed.append(actual.index_sha256)
        return bearer

    replacement = _recover(store, source, observed, consume)
    after = _files(store)
    index_file = store.index_path.name
    assert set(after) == {*before, RECOVERY}
    assert {name for name in before if before[name] != after[name]} == {index_file}
    record = _validate_native_anchor(store.read_index(), after[RECOVERY], before[HANDOFF], before[index_file])
    assert record["activation_sha256"] == observed.activation_sha256 and record["trace_id"] == observed.trace_id
    private = (bearer, token, replacement._recovery_owner)
    assert not any(secret.encode() in data for secret in private for data in after.values())
    assert replacement.basis() == basis
    native = host.engine("lib.native_serial_convergence")
    for invalid_capability in (None, token, bearer, record["owner_sha256"]):
        with native.scope(store, observed.activation_sha256, generation=2, recovery_owner=invalid_capability):
            with pytest.raises(core.EngineError, match=FENCED):
                core.serve(store.cache_dir)
            with pytest.raises(core.EngineError, match=FENCED):
                core.commit(store.cache_dir, "Sync", "{}")
    with pytest.raises(core.EngineError, match="CONVERGENCE_OWNER_REQUIRED"):
        core.serve(store.cache_dir)
    _exact_refusal(FENCED, holder.serve)
    _exact_refusal(HANDOFF_UNAVAILABLE, lambda: _recover(store, source, observed, _never_consume))
    _exact_refusal(UNAVAILABLE, lambda: host.claim_independent_convergence(
        store.cache_dir, entry_path=source, token=token
    ))
    assert _files(store) == after and _sync_commits(core, store) == []
    payload = _proposal(replacement, "Sync", basis["output"])
    assert replacement.commit("Sync", payload)["next"]["node"] == "After"
    assert len(_sync_commits(core, store)) == 1
    assert replacement.commit("Sync", payload)["errors"][0]["code"] == "NODE_MISMATCH"
    assert consumed == [observed.index_sha256]
    assert store.read_bytes(store.cache_dir / HANDOFF) == before[HANDOFF]
    captured = capsys.readouterr()
    assert not any(secret in text for secret in private for text in (repr(claimed), captured.out, captured.err))
    assert not any(secret.encode() in data for secret in private for data in _files(store).values())


def test_unenrolled_claim_does_not_invoke_consume(soulrun, agent, tmp_path):
    _, store, source, holder, observed, _, _, basis = _setup(soulrun, agent, tmp_path, opt_in=False)
    before = _files(store)
    _exact_refusal(UNAVAILABLE, lambda: _recover(store, source, observed, _never_consume))
    assert _files(store) == before and holder.basis() == basis


@pytest.mark.parametrize("invalid_pin", ["q" * 64, "", "a" * 63])
def test_malformed_preenrollment_is_refused_before_activation(soulrun, agent, tmp_path, invalid_pin):
    _, store, ctx, source = _start(soulrun, agent, tmp_path, unbound=True)
    before = _files(store)
    _exact_refusal(INVALID, lambda: host.bind_independent_convergence(
        ctx, entry_path=source, recovery_commitment=invalid_pin
    ))
    assert _files(store) == before


@pytest.mark.parametrize("invalid_proof", ["wrong-value", "planned-token", "digest", "boolean"])
def test_invalid_bearer_never_publishes_generation_two(claimed, invalid_proof):
    _, store, source, holder, observed, bearer, token, basis = claimed
    choices = {
        "wrong-value": token_hex(32),
        "planned-token": token,
        "digest": host.convergence_recovery_commitment(bearer, trace_id=observed.trace_id),
        "boolean": True,
    }
    before = _files(store)
    calls = []

    def wrong(actual):
        calls.append(actual.index_sha256)
        return choices[invalid_proof]

    _exact_refusal(INVALID, lambda: _recover(store, source, observed, wrong))
    assert calls == [observed.index_sha256]
    assert _files(store) == before and holder.basis() == basis


def test_wrong_scope_and_wrong_run_do_not_invoke_consume(soulrun, agent, tmp_path):
    _, first, entry, _, observed, _, _, _ = _setup(soulrun, agent, tmp_path / "first")
    _, second, second_entry, _, second_observed, _, _, _ = _setup(soulrun, agent, tmp_path / "second")
    before = (_files(first), _files(second))
    assert observed.trace_id != second_observed.trace_id
    damaged = replace(observed, index_sha256="e" * 64)
    _exact_refusal(UNAVAILABLE, lambda: _recover(first, entry, damaged, _never_consume))
    _exact_refusal(UNAVAILABLE, lambda: _recover(second, second_entry, observed, _never_consume))
    assert (_files(first), _files(second)) == before


def test_stop_before_consume_blocks_new_owner(claimed):
    core, store, source, _, observed, _, _, _ = claimed
    assert host.stop(store.cache_dir, "synthetic-recovery-stop")["action"] == "STOPPED"
    before = _files(store)
    _exact_refusal("RUN_STOPPED_BY_HUMAN", lambda: _recover(store, source, observed, _never_consume))
    assert _files(store) == before and _sync_commits(core, store) == []


def test_stop_during_external_callback_is_rechecked_before_publish(claimed):
    core, store, source, _, observed, bearer, _, _ = claimed
    before = _files(store)

    def consume(actual):
        assert actual == observed
        assert host.stop(store.cache_dir, "synthetic-late-stop")["action"] == "STOPPED"
        return bearer

    _exact_refusal("RUN_STOPPED_BY_HUMAN", lambda: _recover(store, source, observed, consume))
    after = _files(store)
    assert set(after) == set(before)
    assert {name for name in before if before[name] != after[name]} == {"_host_lifecycle.json"}
    assert _sync_commits(core, store) == []


def test_fault_after_external_consumption_leaves_original_cut(claimed):
    _, store, source, holder, observed, _, _, basis = claimed
    before = _files(store)
    consumed = []

    def failed_delivery(actual):
        consumed.append(actual.index_sha256)
        raise OSError("synthetic consumed before private delivery")

    with pytest.raises(OSError, match="before private delivery"):
        _recover(store, source, observed, failed_delivery)
    assert consumed == [observed.index_sha256]
    assert _files(store) == before and holder.basis() == basis


@pytest.mark.parametrize("index_persisted", [False, True])
def test_publication_interruption_keeps_both_older_scopes_fenced(claimed, monkeypatch, index_persisted):
    core, store, source, holder, observed, bearer, token, _ = claimed
    before = _files(store)
    write_index = core.RunStore.write_index
    calls = []

    def consume(actual):
        calls.append(actual.index_sha256)
        return bearer

    def interrupted(active, index):
        if active.cache_dir == store.cache_dir and index.get(KEY, {}).get("generation") == 2:
            if index_persisted:
                write_index(active, index)
            raise OSError("synthetic second generation publication cut")
        return write_index(active, index)

    with monkeypatch.context() as patch:
        patch.setattr(core.RunStore, "write_index", interrupted)
        with pytest.raises(OSError, match="publication cut"):
            _recover(store, source, observed, consume)
    after = _files(store)
    index_file = store.index_path.name
    assert calls == [observed.index_sha256]
    assert set(after) == {*before, RECOVERY}
    assert {name for name in before if before[name] != after[name]} == ({index_file} if index_persisted else set())
    index = store.read_index()
    if index_persisted:
        _validate_native_anchor(index, after[RECOVERY], before[HANDOFF], before[index_file])
    else:
        assert index[KEY]["generation"] == 1 and "recovery_sha256" not in index[KEY]
    _exact_refusal(FENCED, holder.serve)
    native = host.engine("lib.native_serial_convergence")
    with native.scope(store, observed.activation_sha256, generation=2):
        with pytest.raises(core.EngineError, match=FENCED):
            core.serve(store.cache_dir)
    _exact_refusal(HANDOFF_UNAVAILABLE, lambda: _recover(store, source, observed, _never_consume))
    _exact_refusal(UNAVAILABLE, lambda: host.claim_independent_convergence(
        store.cache_dir, entry_path=source, token=token
    ))
    assert _files(store) == after and _sync_commits(core, store) == []


def test_foreign_engine_build_blocks_recovery_before_consume(claimed, monkeypatch):
    core, store, source, _, observed, _, _, _ = claimed
    old_build = "c2ed5bf1429d6e19b4e077753bcc31bd9d3989013b41d6ed24edd239bf122968"
    assert observed.engine_build_sha256 != old_build
    before = _files(store)
    monkeypatch.setattr(core.program_guard, "current_build_digest", lambda: old_build)
    _exact_refusal("RUN_ENGINE_BUILD_MISMATCH", lambda: _recover(store, source, observed, _never_consume))
    assert _files(store) == before


def test_unexpected_recovery_receipt_before_planned_claim_keeps_offer_unchanged(soulrun, agent, tmp_path):
    core, store, ctx, source = _start(soulrun, agent, tmp_path, unbound=True)
    owner = host.bind_independent_convergence(ctx, entry_path=source)
    assert owner.commit("Fork", _proposal(owner, "Fork", {"local": "fork"}))["next"]["node"] == "Sync"
    _pair(core, owner)
    planned = owner.prepare_handoff()
    (store.cache_dir / RECOVERY).write_text("unexpected isolated fixture sentinel\n", encoding="utf-8")
    before = _files(store)
    _exact_refusal(UNAVAILABLE, lambda: host.claim_independent_convergence(
        store.cache_dir, entry_path=source, token=planned,
    ))
    assert store.read_index()[KEY]["state"] == "offered"
    assert _files(store) == before and _sync_commits(core, store) == []


def test_post_index_drift_cannot_return_second_owner(claimed, monkeypatch):
    core, store, source, holder, observed, bearer, _, _ = claimed
    original = _files(store)
    write_index = core.RunStore.write_index

    def changed_postimage(active, index):
        if active.cache_dir == store.cache_dir and index.get(KEY, {}).get("generation") == 2:
            index = {**index, "started_at": "2000-01-01T00:00:00Z"}
        return write_index(active, index)

    with monkeypatch.context() as patch:
        patch.setattr(core.RunStore, "write_index", changed_postimage)
        _exact_refusal("CONVERGENCE_HANDOFF_EVIDENCE_CHANGED", lambda: _recover(
            store, source, observed, lambda _: bearer,
        ))
    after = _files(store)
    _validate_native_anchor(store.read_index(), after[RECOVERY], original[HANDOFF], original[store.index_path.name])
    _exact_refusal(FENCED, holder.serve)
    _exact_refusal(HANDOFF_UNAVAILABLE, lambda: _recover(store, source, observed, _never_consume))
    assert _files(store) == after and _sync_commits(core, store) == []

