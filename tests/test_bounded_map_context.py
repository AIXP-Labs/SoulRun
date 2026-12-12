from dataclasses import replace
from pathlib import Path

import pytest

from helpers import HOST
from soulrun import SoulRunError, host
from test_bounded_map_owner import _launch


@pytest.mark.parametrize("foreign_session", [True, False])
def test_map_owner_rejects_another_native_run_before_any_change(soulrun, agent, tmp_path, foreign_session):
    ctx, core, store, path = _launch(soulrun, agent, tmp_path)
    session = "different-map-session" if foreign_session else ctx.session_id
    other = soulrun.run(user_message="Check the other independently allocated fixture.",
                        aiap=path.parent, agent_dir=agent, session_id=session,
                        soulrun_cache_dir=tmp_path / "other", channel="cli", **HOST)
    other_store = core.RunStore(Path(other.cache_dir))
    for original, run in ((ctx, store), (other, other_store)):
        assert original.session_id == run.read_index()["session_id"]
        assert original.turn_id == run.cache_dir.name
        assert original.data["trace_id"] == run.read_index()["trace_id"]
    assert ctx.data["trace_id"] != other.data["trace_id"]
    before = {run.cache_dir:run.index_path.read_bytes() for run in (store, other_store)}
    forged = replace(ctx, cache_dir=other.cache_dir)
    with pytest.raises(SoulRunError, match="MAP_OWNER_CONTEXT_MISMATCH"):
        host.bind_bounded_map(forged, entry_path=path)
    invalid_turn = replace(other, turn_id=f"wrong-{other.turn_id}")
    with pytest.raises(SoulRunError, match="MAP_OWNER_CONTEXT_MISMATCH"):
        host.bind_bounded_map(invalid_turn, entry_path=path)
    assert {run.cache_dir:run.index_path.read_bytes() for run in (store, other_store)} == before
    assert sum(len(list(run.cache_dir.glob("_map*"))) for run in (store, other_store)) == 0
    canonical = other_store.cache_dir
    equivalent = replace(other, cache_dir=str(canonical / ".." / canonical.name))
    binding = host.bind_bounded_map(equivalent, entry_path=path)
    try:
        assert binding.serve()["node"]["name"] == "Router.match"
    finally:
        binding.close()
