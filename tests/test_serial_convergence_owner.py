"""Actual SDK root convergence and original-owner recovery on native RunStore."""
from dataclasses import replace
import errno
import json
import os
from pathlib import Path
import stat

import pytest

from conftest import write_json
from helpers import HOST, route_payload
from soulrun import SoulRunError, host
from test_external_document_metadata import _program


OUTPUT = {"results": [{"position": "left", "value": 7}, {"position": "right", "value": 13}]}


def _start(soulrun, agent, tmp_path, *, reverse=False, active_join=False,
           session="join-920-native", unbound=False):
    package = agent / "aiap/demo_aiap"
    path = package / "main.aisop.json"
    fixture = _program("Fork")
    user = fixture[1]["content"]
    user["aisop"]["main"] = {
        "Fork": {"next": ["Left", "Right"]}, "Left": {"next": ["Sync"]},
        "Right": {"next": ["Sync"]}, "Sync": {"wait_for": ["Left", "Right"], "next": ["After"]},
        "After": {"next": ["End"]}, "End": {},
    }
    user["functions"] = {
        "Fork": {"step1": "Record the original local fork."},
        "Left": {"step1": "Record the original local left result."},
        "Right": {"step1": "Record the original local right result."},
        "Sync": {"step1": "Record the authored ordered local results."},
        "After": {"step1": "Record the original local successor."},
    }
    if active_join:
        user["functions"]["Sync"]["join"] = {"merge_strategy": "array"}
    write_json(path, fixture)
    ctx = soulrun(user_message="Record the original local fixture.", aiap=package,
                  session_id=session, soulrun_cache_dir=tmp_path / "cache", channel="cli", **HOST)
    core = host.engine("lib.engine_core")
    store = core.RunStore(Path(ctx.cache_dir))
    route = core.serve(store.cache_dir)
    result = core.commit(store.cache_dir, "Router.match", json.dumps(route_payload(route, "demo_aiap")))
    if active_join:
        assert store.read_index()["run_state"] == "FAILED"
        assert "UNSUPPORTED_RESERVED_KEY" in json.dumps([store.read_index(), result])
        return core, store, None
    first = "Right" if reverse else "Left"
    setup = core.serve(store.cache_dir)["payload_skeleton"]
    path_plan = ["Fork", first, "Sync", "After"]
    setup.update(output=" > ".join(path_plan), outer_nodes_in_path=path_plan, user_summary="Original local route.")
    assert core.commit(store.cache_dir, "Router.cache-setup", json.dumps(setup))["status"] == "COMMITTED"
    if unbound:
        return core, store, ctx, path
    owner = host.bind_serial_convergence(ctx, entry_path=path, reverse=reverse)
    with pytest.raises(SoulRunError, match="CONVERGENCE_SCOPE_UNAVAILABLE"):
        host.bind_serial_convergence(ctx, entry_path=path, reverse=reverse)
    return core, store, owner


def _proposal(owner, node, output, *, status="PASS", successor=None):
    frame = owner.serve()
    assert frame["node"]["name"] == node
    payload = frame["payload_skeleton"]
    payload.update(status=status, output=output, user_summary="Recorded the original local occurrence.",
                   steps={"done": ["step1"], "not_applicable": [], "remaining": []})
    payload["user_message"] = {"has": False, "items": [], "not_applicable": [], "none_reason": "Local fixture."}
    if successor:
        payload["next_hint"] = successor
    if status == "FAIL":
        payload["error_type"] = "io_error"
    return payload


def _native_path(core, store, node):
    index = store.read_index()
    return core._cache_path_for(store, index, core._catalog_entry(index, node), 1)


def _no_sync(core, store):
    assert not [event for event in core._read_ledger(store) if event["kind"] == "commit" and event["node"] in {"Sync", "After"}]
    index = store.read_index()
    assert not any(index["nodes"].get(node, {}).get("serves") for node in ("Sync", "After"))


def _two(owner, reverse=False):
    first, second = ("Right", "Left") if reverse else ("Left", "Right")
    values = dict(zip(("Left", "Right"), OUTPUT["results"], strict=True))
    assert owner.commit("Fork", _proposal(owner, "Fork", "started", successor=first))["next"]["node"] == first
    assert owner.commit(first, _proposal(owner, first, values[first]))["next"]["node"] == second
    with pytest.raises(SoulRunError, match="CONVERGENCE_BOTH_REQUIRED"):
        owner.basis()
    assert owner.commit(second, _proposal(owner, second, values[second]))["next"]["node"] == "Sync"


@pytest.mark.parametrize("reverse", [False, True])
def test_same_original_owner_converges_in_authored_order(soulrun, agent, tmp_path, reverse):
    core, store, owner = _start(soulrun, agent, tmp_path, reverse=reverse)
    with pytest.raises(core.EngineError, match="CONVERGENCE_OWNER_REQUIRED"):
        core.serve(store.cache_dir)
    with pytest.raises(core.EngineError, match="CONVERGENCE_OWNER_REQUIRED"):
        core.commit(store.cache_dir, "Fork", "{}")
    _two(owner, reverse)
    assert owner.basis()["output"] == OUTPUT
    assert owner.basis()["actual_order"] == (["Right", "Left"] if reverse else ["Left", "Right"])
    _no_sync(core, store)
    candidate = _proposal(owner, "Sync", {"results": OUTPUT["results"][::-1]})
    before = store.index_path.read_bytes(), store.evidence_path.read_bytes()
    denied = owner.commit("Sync", candidate)
    assert denied["errors"][0]["code"] == "CONVERGENCE_OUTPUT_CHANGED", denied
    assert before == (store.index_path.read_bytes(), store.evidence_path.read_bytes())
    changed = [{"position": "left", "value": 7.0}, OUTPUT["results"][1]]
    candidate["output"] = {"results": changed}
    denied = owner.commit("Sync", candidate)
    assert denied["errors"][0]["code"] == "CONVERGENCE_OUTPUT_CHANGED", denied
    assert before == (store.index_path.read_bytes(), store.evidence_path.read_bytes())
    candidate["output"] = {"results": [{"value": row["value"], "position": row["position"]} for row in OUTPUT["results"]]}
    assert owner.commit("Sync", candidate)["next"]["node"] == "After"
    assert owner.serve()["node"]["name"] == "After"
    original = store.read_json(_native_path(core, store, "Sync"))
    assert original["payload"]["output"] == OUTPUT
    assert original["machine"]["native_serial_convergence"]["authored_order"] == ["Left", "Right"]
    assert [event["node"] for event in core._read_ledger(store) if event["node"] == "Sync"] == ["Sync"]
    assert owner.commit("Sync", candidate)["errors"][0]["code"] == "NODE_MISMATCH"
    write_json(tmp_path / "original-order.json", original["machine"]["native_serial_convergence"])


def test_branch_native_failure_has_no_sync_or_successor(soulrun, agent, tmp_path):
    core, store, owner = _start(soulrun, agent, tmp_path)
    assert owner.commit("Fork", _proposal(owner, "Fork", "started", successor="Left"))["next"]["node"] == "Left"
    assert owner.commit("Left", _proposal(owner, "Left", OUTPUT["results"][0]))["next"]["node"] == "Right"
    _no_sync(core, store)
    error = owner.commit("Right", _proposal(owner, "Right", {"failure": "fixture"}, status="FAIL"))
    assert error["status"] == "COMMITTED", error
    assert store.read_index()["run_state"] == "FAILED"
    receipt = store.read_json(_native_path(core, store, "Right"))
    assert receipt["payload"]["status"] == "FAIL" and receipt["payload"]["error_type"] == "io_error"
    assert receipt["machine"]["native_serial_convergence"]["next"] is None
    _no_sync(core, store)


def test_native_sync_interruption_recovers_only_same_owner_and_original_bytes(soulrun, agent, tmp_path, monkeypatch):
    core, store, owner = _start(soulrun, agent, tmp_path, reverse=True)
    _two(owner, True)
    path = _native_path(core, store, "Right")
    raw = path.read_bytes()
    try:
        path.write_bytes(raw + b" ")
        with pytest.raises(SoulRunError, match="CONVERGENCE_RECEIPT_CHANGED"):
            owner.serve()
        _no_sync(core, store)
    finally:
        path.write_bytes(raw)
    payload = _proposal(owner, "Sync", OUTPUT)
    write_index = core._write_index

    def cut(active_store, index):
        if index["current"]["name"] == "After":
            raise OSError("local Sync index interruption")
        return write_index(active_store, index)

    with monkeypatch.context() as patch:
        patch.setattr(core, "_write_index", cut)
        with pytest.raises(OSError, match="Sync index interruption"):
            owner.commit("Sync", payload)
    index = store.read_index()
    assert index["current"]["name"] == "Sync"
    partial = host.engine("lib.partial_commit")
    intent = partial.original_intent(store, index)
    assert intent and partial.proof(store.cache_dir, index, intent) is None
    with owner._scope():
        assert partial.proof(store.cache_dir, index, intent)
        try:
            path.write_bytes(raw + b" ")
            assert partial.proof(store.cache_dir, index, intent) is None
        finally:
            path.write_bytes(raw)
    native = store.evidence_path.read_bytes()
    monkeypatch.setenv("SOULBOT_RESUME_INTERRUPTED_RUNS", "1")
    with pytest.raises(core.EngineError, match="CONVERGENCE_OWNER_REQUIRED"):
        core.serve(store.cache_dir)
    assert owner.serve()["node"]["name"] == "After"
    assert owner.serve()["node"]["name"] == "After"
    assert store.evidence_path.read_bytes() == native
    sync, = [event for event in core._read_ledger(store) if event["node"] == "Sync"]
    assert sync["status"] == "PASS"


def test_cross_trace_branch_cache_is_never_used(soulrun, agent, tmp_path):
    core, first_store, first = _start(soulrun, agent, tmp_path / "trace-one")
    _, second_store, second = _start(soulrun, agent, tmp_path / "trace-two", reverse=True)
    _two(first)
    _two(second, True)
    assert first_store.read_index()["trace_id"] != second_store.read_index()["trace_id"]
    path = _native_path(core, first_store, "Right")
    original = path.read_bytes()
    foreign = _native_path(core, second_store, "Right").read_bytes()
    try:
        path.write_bytes(foreign)
        with pytest.raises(SoulRunError, match="CONVERGENCE_RECEIPT_CHANGED"):
            first.serve()
        _no_sync(core, first_store)
    finally:
        path.write_bytes(original)
    assert first.basis()["output"] == OUTPUT


def test_real_stop_before_sync_refuses_without_serving(soulrun, agent, tmp_path):
    core, store, owner = _start(soulrun, agent, tmp_path, reverse=True)
    _two(owner, True)
    stop = host.stop(store.cache_dir, "920-native-stop-before-sync")
    assert stop["action"] == "STOPPED"
    observed = store.index_path.read_bytes(), store.evidence_path.read_bytes()
    with pytest.raises(SoulRunError, match="RUN_STOPPED_BY_HUMAN"):
        owner.serve()
    with pytest.raises(SoulRunError, match="RUN_STOPPED_BY_HUMAN"):
        owner.basis()
    with pytest.raises(SoulRunError, match="RUN_STOPPED_BY_HUMAN"):
        owner.commit("Sync", {})
    assert observed == (store.index_path.read_bytes(), store.evidence_path.read_bytes())
    _no_sync(core, store)


def test_incomplete_arm_never_falls_back_to_unowned_fork(soulrun, agent, tmp_path, monkeypatch):
    core = host.engine("lib.engine_core")
    original = core._write_index

    def cut(store, index):
        if "native_serial_convergence" in index:
            raise OSError("local fork arm interruption")
        return original(store, index)

    with monkeypatch.context() as patch:
        patch.setattr(core, "_write_index", cut)
        with pytest.raises(OSError, match="fork arm interruption"):
            _start(soulrun, agent, tmp_path)
    claim, = tmp_path.rglob("_native_serial_convergence.json")
    store = core.RunStore(claim.parent)
    index = store.read_index()
    assert index["current"]["name"] == "Fork" and "native_serial_convergence" not in index
    before = claim.read_bytes(), store.index_path.read_bytes(), store.evidence_path.read_bytes()
    with pytest.raises(core.EngineError, match="CONVERGENCE_OWNER_REQUIRED"):
        core.serve(store.cache_dir)
    with pytest.raises(core.EngineError, match="CONVERGENCE_OWNER_REQUIRED"):
        core.commit(store.cache_dir, "Fork", "{}")
    assert before == (claim.read_bytes(), store.index_path.read_bytes(), store.evidence_path.read_bytes())
    _no_sync(core, store)


def test_ordinary_active_join_is_still_static_rejection(soulrun, agent, tmp_path):
    core, store, _ = _start(soulrun, agent, tmp_path, active_join=True)
    assert not (store.cache_dir / "_native_serial_convergence.json").exists()
    _no_sync(core, store)


def _authored(soulrun, agent, tmp_path, *, reverse=False, mutation=None):
    names = ["ReceivePaper", "ReadTotals", "ReadCurrency", "CombineLedger", "StoreDraft", "DonePaper"]
    fork, left, right, sync, after, end = names
    package = agent / "aiap/demo_aiap"
    path = package / "main.aisop.json"
    fixture = _program(fork)
    user = fixture[1]["content"]
    user["aisop"]["main"] = {
        fork: {"next": [left, right]}, left: {"next": [sync]}, right: {"next": [sync]},
        sync: {"wait_for": [left, right], "next": [after]}, after: {"next": [end]}, end: {},
    }
    user["functions"] = {
        fork: {"step1": "Classify the supplied receipt header."},
        left: {"step1": "Summarize the amounts in the supplied receipt."},
        right: {"step1": "Describe the currency labels on the supplied receipt."},
        sync: {"step1": "Compose the amount and currency observations as separate results."},
        after: {"step1": "Mark the read-only review as finished."},
    }
    if mutation == "reversed-wait":
        user["aisop"]["main"][sync]["wait_for"] = [right, left]
    if mutation == "multiple-steps":
        user["functions"][right]["step2"] = "Repeat that observation."
    if mutation == "system-call":
        user["functions"][right]["step1"] = "sys.io.print('Local fixture')"
    write_json(path, fixture)
    ctx = soulrun(user_message="Read the fixture receipt.", aiap=package,
                  session_id="join-920-authored", soulrun_cache_dir=tmp_path / "cache", channel="cli", **HOST)
    core = host.engine("lib.engine_core")
    store = core.RunStore(Path(ctx.cache_dir))
    route = core.serve(store.cache_dir)
    routed = core.commit(store.cache_dir, "Router.match", json.dumps(route_payload(route, "demo_aiap")))
    assert routed["status"] == "COMMITTED" and routed["run_state"] == "RUNNING", routed
    setup = core.serve(store.cache_dir)["payload_skeleton"]
    order = [fork, right if reverse else left, sync, after]
    setup.update(output=" > ".join(order), outer_nodes_in_path=order, user_summary="Original author route.")
    assert core.commit(store.cache_dir, "Router.cache-setup", json.dumps(setup))["status"] == "COMMITTED"
    if mutation:
        before = store.index_path.read_bytes(), store.evidence_path.read_bytes()
        with pytest.raises(SoulRunError, match="CONVERGENCE_SCOPE_UNAVAILABLE"):
            host.bind_serial_convergence(ctx, entry_path=path, reverse=reverse)
        assert (store.index_path.read_bytes(), store.evidence_path.read_bytes()) == before
        assert not (store.cache_dir / "_native_serial_convergence.json").exists()
        return core, store, None, names
    owner = host.bind_serial_convergence(ctx, entry_path=path, reverse=reverse)
    return core, store, owner, names


@pytest.mark.parametrize("reverse", [False, True])
def test_author_names_and_text_are_not_part_of_admission(soulrun, agent, tmp_path, reverse):
    core, store, owner, (fork, left, right, sync, after, _) = _authored(soulrun, agent, tmp_path, reverse=reverse)
    with pytest.raises(core.EngineError, match="CONVERGENCE_OWNER_REQUIRED"):
        core.serve(store.cache_dir)
    with pytest.raises(core.EngineError, match="CONVERGENCE_OWNER_REQUIRED"):
        core.commit(store.cache_dir, fork, "{}")
    amounts_and_currency = {left: {"sum": 17}, right: {"currency": "EUR"}}
    first, second = (right, left) if reverse else (left, right)
    assert owner.commit(fork, _proposal(owner, fork, "opened", successor=first))["next"]["node"] == first
    assert owner.commit(first, _proposal(owner, first, amounts_and_currency[first]))["next"]["node"] == second
    with pytest.raises(SoulRunError, match="CONVERGENCE_BOTH_REQUIRED"):
        owner.basis()
    assert owner.commit(second, _proposal(owner, second, amounts_and_currency[second]))["next"]["node"] == sync
    basis = owner.basis()
    assert basis["authored_order"] == [left, right] and basis["actual_order"] == [first, second]
    assert basis["output"] == {"results": [amounts_and_currency[left], amounts_and_currency[right]]}
    assert owner.commit(sync, _proposal(owner, sync, basis["output"]))["next"]["node"] == after
    assert owner.serve()["node"]["name"] == after
    original = store.read_json(_native_path(core, store, sync))
    assert original["machine"]["native_serial_convergence"] == basis
    assert [event["node"] for event in core._read_ledger(store) if event["node"] == sync] == [sync]
    write_json(tmp_path / "authored-native-basis.json", basis)


@pytest.mark.parametrize("mutation", ["reversed-wait", "multiple-steps", "system-call"])
def test_author_shape_rejects_outside_pure_two_branch_subset(soulrun, agent, tmp_path, mutation):
    _, store, owner, (fork, *_rest) = _authored(soulrun, agent, tmp_path, mutation=mutation)
    assert owner is None and store.read_index()["current"]["name"] == fork


def test_author_renamed_branch_failure_remains_original(soulrun, agent, tmp_path):
    core, store, owner, (fork, left, right, sync, after, _) = _authored(soulrun, agent, tmp_path, reverse=True)
    assert owner.commit(fork, _proposal(owner, fork, "opened", successor=right))["next"]["node"] == right
    assert owner.commit(right, _proposal(owner, right, {"currency": "EUR"}))["next"]["node"] == left
    failed = owner.commit(left, _proposal(owner, left, {"reason": "fixture"}, status="FAIL"))
    assert failed["status"] == "COMMITTED" and store.read_index()["run_state"] == "FAILED"
    assert store.read_json(_native_path(core, store, left))["payload"]["error_type"] == "io_error"
    assert not [row for row in core._read_ledger(store) if row["kind"] == "commit" and row["node"] in (sync, after)]


def test_renamed_sync_original_owner_recovers_same_index_cut(soulrun, agent, tmp_path, monkeypatch):
    core, store, owner, (fork, left, right, sync, after, _) = _authored(soulrun, agent, tmp_path)
    assert owner.commit(fork, _proposal(owner, fork, "opened", successor=left))["next"]["node"] == left
    assert owner.commit(left, _proposal(owner, left, {"sum": 17}))["next"]["node"] == right
    assert owner.commit(right, _proposal(owner, right, {"currency": "EUR"}))["next"]["node"] == sync
    payload = _proposal(owner, sync, owner.basis()["output"])
    write_index = core._write_index

    def cut(active_store, index):
        if index["current"]["name"] == after:
            raise OSError("renamed Sync index interruption")
        return write_index(active_store, index)

    with monkeypatch.context() as patch:
        patch.setattr(core, "_write_index", cut)
        with pytest.raises(OSError, match="renamed Sync index interruption"):
            owner.commit(sync, payload)
    index = store.read_index()
    assert index["current"]["name"] == sync
    partial = host.engine("lib.partial_commit")
    intent = partial.original_intent(store, index)
    assert intent and partial.proof(store.cache_dir, index, intent) is None
    with owner._scope():
        assert partial.proof(store.cache_dir, index, intent)
    before = _native_path(core, store, sync).read_bytes(), store.evidence_path.read_bytes()
    monkeypatch.setenv("SOULBOT_RESUME_INTERRUPTED_RUNS", "1")
    assert owner.serve()["node"]["name"] == after
    assert before == (_native_path(core, store, sync).read_bytes(), store.evidence_path.read_bytes())
    native, = [row for row in core._read_ledger(store) if row["kind"] == "commit" and row["node"] == sync]
    assert native["status"] == "PASS"


def _frozen(store):
    return store.index_path.read_bytes(), store.evidence_path.read_bytes()


@pytest.mark.parametrize("comparison", ["other-session", "other-turn", "same-number-foreign-trace"])
def test_context_cannot_claim_another_eligible_run(soulrun, agent, tmp_path, comparison):
    first_session = "convergence-matched"
    second_session = "convergence-foreign" if comparison == "other-session" else first_session
    first_root, second_root = tmp_path / "first", tmp_path / "second"
    if comparison == "other-turn":
        _start(soulrun, agent, second_root, session="convergence-priming", unbound=True)
    _, first_store, first, first_path = _start(soulrun, agent, first_root, session=first_session, unbound=True)
    _, target_store, target, target_path = _start(soulrun, agent, second_root, session=second_session, unbound=True)
    first_index, target_index = first_store.read_index(), target_store.read_index()
    assert first.session_id == first.data["session_id"] == first_index["session_id"]
    assert target.session_id == target.data["session_id"] == target_index["session_id"]
    assert first.turn_id == first.data["turn_id"] == first_store.cache_dir.name
    assert target.turn_id == target.data["turn_id"] == target_store.cache_dir.name
    assert first.data["trace_id"] == first_index["trace_id"] != target_index["trace_id"] == target.data["trace_id"]
    if comparison == "other-session":
        assert first.session_id != target.session_id
        isolated_field = replace(target, session_id=first.session_id)
    elif comparison == "other-turn":
        assert first.session_id == target.session_id and first.turn_id != target.turn_id
        isolated_field = replace(target, turn_id=first.turn_id)
    else:
        assert first.session_id == target.session_id and first.turn_id == target.turn_id
        isolated_field = replace(target, data={**target.data, "trace_id": first.data["trace_id"]})
    expected = _frozen(first_store), _frozen(target_store)
    for candidate in (replace(first, cache_dir=target.cache_dir), isolated_field):
        with pytest.raises(SoulRunError, match="CONVERGENCE_CONTEXT_MISMATCH"):
            host.bind_serial_convergence(candidate, entry_path=target_path)
        assert (_frozen(first_store), _frozen(target_store)) == expected
        assert not (target_store.cache_dir / "_native_serial_convergence.json").exists()
        assert not (first_store.cache_dir / "_native_serial_convergence.json").exists()
    target_owner = host.bind_serial_convergence(target, entry_path=target_path)
    first_owner = host.bind_serial_convergence(first, entry_path=first_path)
    assert first_owner.serve()["node"]["name"] == target_owner.serve()["node"]["name"] == "Fork"
    write_json(tmp_path / "observed-sdk-identities.json", {
        "case": comparison,
        "first": {key: first.data[key] for key in ("session_id", "turn_id", "trace_id")},
        "target": {key: target.data[key] for key in ("session_id", "turn_id", "trace_id")},
        "rejected": 2, "original_claims_after_refusals": 2,
    })


def test_ctx_path_variants_resolve_to_original_run(soulrun, agent, tmp_path):
    _, store, ctx, path = _start(soulrun, agent, tmp_path, unbound=True)
    cache = store.cache_dir
    outer = os.path.relpath(cache)
    recorded = str(cache / ".." / cache.name)
    if os.name == "nt" and Path(recorded.swapcase()).is_dir():
        recorded = recorded.swapcase()
    assert Path(outer).resolve(strict=True) == Path(recorded).resolve(strict=True) == cache
    equivalent = replace(ctx, cache_dir=outer, data={**ctx.data, "cache_dir": recorded})
    owner = host.bind_serial_convergence(equivalent, entry_path=str(path.parent / ".." / path.parent.name / path.name))
    assert owner.serve()["node"]["name"] == "Fork"


@pytest.mark.parametrize("io_error", [errno.EACCES, errno.EIO])
def test_claim_probe_fault_refuses_before_claim_and_index_writes(soulrun, agent, tmp_path, monkeypatch, io_error):
    core, store, ctx, path = _start(soulrun, agent, tmp_path, unbound=True)
    claim = store.cache_dir / "_native_serial_convergence.json"
    original = os.lstat
    before = _frozen(store)

    def refused(file, *args, **kwargs):
        if Path(file).name == claim.name:
            raise OSError(io_error, "synthetic original claim lstat failure")
        return original(file, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "lstat", refused)
        with pytest.raises(SoulRunError, match="CONVERGENCE_CLAIM_UNAVAILABLE"):
            host.bind_serial_convergence(ctx, entry_path=path)
        with pytest.raises(core.EngineError, match="CONVERGENCE_CLAIM_UNAVAILABLE"):
            core.serve(store.cache_dir)
    assert _frozen(store) == before and not claim.exists()
    assert host.bind_serial_convergence(ctx, entry_path=path).serve()["node"]["name"] == "Fork"


@pytest.mark.parametrize("kind", ["directory", "link"])
def test_claim_with_nonregular_type_remains_intact(soulrun, agent, tmp_path, monkeypatch, kind):
    core, store, ctx, path = _start(soulrun, agent, tmp_path, unbound=True)
    claim = store.cache_dir / "_native_serial_convergence.json"
    before = _frozen(store)
    original = os.lstat
    if kind == "directory":
        claim.mkdir()
    else:
        claim.write_bytes(b"retain original")

    def probe(file, *args, **kwargs):
        actual = original(file, *args, **kwargs)
        if kind != "link" or Path(file).name != claim.name:
            return actual
        return os.stat_result((stat.S_IFLNK | 0o777, *actual[1:]))

    with monkeypatch.context() as patch:
        patch.setattr(os, "lstat", probe)
        with pytest.raises(SoulRunError, match="CONVERGENCE_CLAIM_UNAVAILABLE"):
            host.bind_serial_convergence(ctx, entry_path=path)
        with pytest.raises(core.EngineError, match="CONVERGENCE_CLAIM_UNAVAILABLE"):
            core.commit(store.cache_dir, "Fork", "{}")
    assert _frozen(store) == before
    if kind == "directory":
        assert claim.is_dir() and not list(claim.iterdir())
    else:
        assert claim.read_bytes() == b"retain original"


def test_incomplete_claim_probe_failure_does_not_open_scalar_fallback(soulrun, agent, tmp_path, monkeypatch):
    core, store, ctx, path = _start(soulrun, agent, tmp_path, unbound=True)
    claim = store.cache_dir / "_native_serial_convergence.json"
    before = _frozen(store)
    real_write = core._write_index

    def cut(active_store, index):
        if "native_serial_convergence" in index:
            raise OSError("injected index interruption after claim flush")
        return real_write(active_store, index)

    with monkeypatch.context() as patch:
        patch.setattr(core, "_write_index", cut)
        with pytest.raises(OSError, match="after claim flush"):
            host.bind_serial_convergence(ctx, entry_path=path)
    record = claim.read_bytes()
    assert _frozen(store) == before and record
    actual = os.lstat

    def unavailable(file, *args, **kwargs):
        if Path(file).name == claim.name:
            raise PermissionError(errno.EACCES, "injected lstat denial of the orphan claim")
        return actual(file, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "lstat", unavailable)
        with pytest.raises(core.EngineError, match="CONVERGENCE_CLAIM_UNAVAILABLE"):
            core.serve(store.cache_dir)
        with pytest.raises(core.EngineError, match="CONVERGENCE_CLAIM_UNAVAILABLE"):
            core.commit(store.cache_dir, "Fork", "{}")
    assert _frozen(store) == before and claim.read_bytes() == record
    with pytest.raises(core.EngineError, match="CONVERGENCE_OWNER_REQUIRED"):
        core.serve(store.cache_dir)


def test_bound_claim_read_error_refuses_without_progress(soulrun, agent, tmp_path, monkeypatch):
    core, store, ctx, path = _start(soulrun, agent, tmp_path, unbound=True)
    owner = host.bind_serial_convergence(ctx, entry_path=path)
    claim = store.cache_dir / "_native_serial_convergence.json"
    recorded = claim.read_bytes()
    before = _frozen(store)
    original = core.RunStore.read_bytes

    def corrupt(file):
        if Path(file).name == claim.name:
            raise OSError(errno.EIO, "injected actual claim read failure")
        return original(file)

    with monkeypatch.context() as patch:
        patch.setattr(core.RunStore, "read_bytes", staticmethod(corrupt))
        with pytest.raises(SoulRunError, match="CONVERGENCE_CLAIM_UNAVAILABLE"):
            owner.serve()
        with pytest.raises(SoulRunError, match="CONVERGENCE_CLAIM_UNAVAILABLE"):
            owner.commit("Fork", {})
    assert _frozen(store) == before and claim.read_bytes() == recorded
    assert owner.serve()["node"]["name"] == "Fork"
