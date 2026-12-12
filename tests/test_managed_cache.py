"""Build-scoped placement and affirmative retention."""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path

import pytest

from helpers import HOST, QUESTION
from soulrun import host
from soulrun.errors import UsageError


def snapshot(path):
    return {item.relative_to(path).as_posix(): sha256(item.read_bytes()).hexdigest()
            for item in path.rglob("*") if item.is_file()}


def test_managed_root_uses_actual_build_and_locks_the_opted_in_root(soulrun, agent, tmp_path, monkeypatch):
    from soulrun import _engine

    managed = tmp_path / "releases"
    managed.mkdir()
    monkeypatch.setenv("SOULRUN_MANAGED_CACHE_PARENT", str(managed))
    chosen = managed / _engine.installed_digest_now()
    assert host.soulrun_cache_dir(agent_dir=agent) == chosen
    assert not chosen.exists()
    ctx = soulrun(user_message=QUESTION, agent_dir=agent, session_id="managed-1", **HOST)
    assert Path(ctx.cache_dir).parent == chosen / ".execution_cache"
    assert host.soulrun_cache_dir(agent_dir=agent, soulrun_cache_dir=chosen) == chosen
    with pytest.raises(UsageError, match="SOULRUN_MANAGED_CACHE_ROOT_MISMATCH"):
        soulrun(user_message=QUESTION, agent_dir=agent, soulrun_cache_dir=tmp_path / "other", **HOST)
    monkeypatch.setenv("SOULRUN_CACHE_DIR", str(tmp_path / "different"))
    with pytest.raises(UsageError, match="SOULRUN_MANAGED_CACHE_ROOT_MISMATCH"):
        host.soulrun_cache_dir(agent_dir=agent)
    assert not (tmp_path / "other").exists()
    assert not (tmp_path / "different").exists()
    monkeypatch.delenv("SOULRUN_MANAGED_CACHE_PARENT")
    assert host.soulrun_cache_dir(agent_dir=agent) == tmp_path / "different"
    assert host.soulrun_cache_dir(agent_dir=agent, soulrun_cache_dir=tmp_path / "explicit") == tmp_path / "explicit"
    monkeypatch.delenv("SOULRUN_CACHE_DIR")
    assert host.soulrun_cache_dir(agent_dir=agent) == agent / ".soulrun_cache"


@pytest.mark.parametrize("layout", ["missing", "relative", "default-ancestor", "named-ancestor", "engine-runs", "empty"])
def test_managed_root_rejects_unprovisioned_and_old_parent_paths(agent, tmp_path, monkeypatch, layout):
    old = tmp_path / "old-named"
    (old / ".soulrun").mkdir(parents=True)
    (old / ".execution_cache" / "nested").mkdir(parents=True)
    (old / "nested").mkdir()
    legacy = agent / ".soulrun_cache" / "nested"
    legacy.mkdir(parents=True)
    values = {
        "missing": str(tmp_path / "not-there"),
        "relative": ".",
        "default-ancestor": str(legacy),
        "named-ancestor": str(old / "nested"),
        "engine-runs": str(old / ".execution_cache" / "nested"),
        "empty": "",
    }
    monkeypatch.setenv("SOULRUN_MANAGED_CACHE_PARENT", values[layout])
    with pytest.raises(UsageError, match="SOULRUN_MANAGED_CACHE_PARENT_INVALID"):
        host.soulrun_cache_dir(agent_dir=agent)


def test_managed_root_requires_matching_installed_digest_and_plain_data_directories(agent, tmp_path, monkeypatch):
    from soulrun import _engine

    managed = tmp_path / "releases"
    managed.mkdir()
    digest = _engine.installed_digest_now()
    monkeypatch.setenv("SOULRUN_MANAGED_CACHE_PARENT", str(managed))
    with monkeypatch.context() as changed:
        changed.setattr(_engine, "installed_digest_now", lambda: "0" * 64)
        with pytest.raises(UsageError, match="SOULRUN_MANAGED_ENGINE_UNVERIFIED"):
            host.soulrun_cache_dir(agent_dir=agent)
    chosen = managed / digest
    chosen.mkdir()
    (chosen / ".execution_cache").write_text("not a cache", encoding="utf-8")
    with pytest.raises(UsageError, match="SOULRUN_MANAGED_CACHE_ROOT_INVALID"):
        host.soulrun_cache_dir(agent_dir=agent)


def test_capacity_does_not_evict_unknown_live_and_held_caches(soulrun, agent, tmp_path):
    explicit = tmp_path / "run-root"
    root = explicit / ".execution_cache"
    core, prepare = host.engine("lib.engine_core"), host.engine("prepare_cache")
    owner = soulrun(user_message=QUESTION, agent_dir=agent, soulrun_cache_dir=explicit,
                    session_id="live-rotation", **HOST)
    closed = soulrun(user_message=QUESTION, agent_dir=agent, soulrun_cache_dir=explicit,
                     session_id="closed-rotation", **HOST)
    kept = soulrun(user_message=QUESTION, agent_dir=agent, soulrun_cache_dir=explicit,
                   session_id="locked-rotation", **HOST)
    for run in (closed, kept):
        core.terminate_run(run.cache_dir, kind="human_termination", by="human", reason="isolated test")
    prep = root / "4"
    prep.mkdir()
    (prep / "_index.json").write_text("{bad json", encoding="utf-8")
    future = root / "5"
    future.mkdir()
    index = json.loads((Path(owner.cache_dir) / "_index.json").read_bytes())
    index["future_state_record"] = True
    (future / "_index.json").write_text(json.dumps(index), encoding="utf-8")
    empty = root / "6"
    empty.mkdir()
    heartbeat = root / "7"
    heartbeat.mkdir()
    (heartbeat / "_host_lifecycle.json").write_text(
        json.dumps({"channel": "heartbeat", "engine_run": False}), encoding="utf-8")
    protected = (Path(owner.cache_dir), prep, future, empty)
    before = {path: snapshot(path) for path in protected}
    with core.RunStore(Path(kept.cache_dir)).inspection_lock():
        assert prepare.cleanup_cache(root, keep=1) == [Path(closed.cache_dir).name, "7"]
        assert Path(kept.cache_dir).is_dir()
    assert {path: snapshot(path) for path in protected} == before
    assert all(path.is_dir() for path in protected)
    assert not Path(closed.cache_dir).exists() and not heartbeat.exists()
