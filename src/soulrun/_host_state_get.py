"""An opt-in trusted host owner for the current native state read."""
from __future__ import annotations

import json
from pathlib import Path
from threading import Lock

from . import _engine
from ._api import Ctx, PathArg
from ._host_join import _require_named_run
from .errors import UsageError


class StateGetRun:
    """Preserve the verified read across serve and commit of the same node."""

    def __init__(self, core, native, read):
        self._core = core
        self._native = native
        self._read = read
        self._lock = Lock()

    def serve(self) -> dict:
        with self._lock, _engine.translated(), self._native.activate(self._read):
            return self._core.serve(self._read.cache_dir)

    def commit(self, payload: dict) -> dict:
        with self._lock, _engine.translated(), self._native.activate(self._read):
            raw = json.dumps(payload, ensure_ascii=True, allow_nan=False)
            operation = _engine.load("lib.write_observation")
            with operation.suboperation("node_commit", self._read.cache_dir):
                operation.bind_request(node=self._read.node, agent_ticket=None, interpretation=False, payload_text=raw)
                return self._core.commit(self._read.cache_dir, self._read.node, raw)


def bind_state_get(ctx: Ctx, *, entry_path: PathArg, node: str, visit: int) -> StateGetRun:
    """Pin one literal state read on a trusted local host's original SDK occurrence."""
    if type(ctx) is not Ctx or ctx.kind != "program" or not ctx.cache_dir:
        raise UsageError("STATE_GET_CONTEXT_MISMATCH", "Expected the original local SDK context.", field="ctx")
    cache = Path(ctx.cache_dir).resolve(strict=True)
    core = _engine.load("lib.engine_core")
    native = _engine.load("lib.native_state_get")
    store = core.RunStore(cache)
    with store.lock(), _engine.translated():
        index = store.read_index()
        try:
            _require_named_run(ctx, cache, index)
        except UsageError as exc:
            raise UsageError("STATE_GET_CONTEXT_MISMATCH", "The SDK context belongs to a different run.", field="ctx") from exc
        read = native.bind(store, index, Path(entry_path).resolve(strict=True), node, visit)
    return StateGetRun(core, native, read)
