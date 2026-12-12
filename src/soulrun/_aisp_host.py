"""Read the current native AISP user message for in-process, node-driven hosts."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
from typing import Mapping

from . import _engine, _filelock, _records, _select
from ._api import Ctx
from .errors import UsageError

_FIELD = "user.aisp_contract"
_MAX_MESSAGE_BYTES = 256 * 1024


@dataclass(frozen=True)
class AispUserMessage:
    """A read-only attachment value for one occurrence; it grants no tool access."""

    trace_id: str
    session_id: str
    node: str
    visit: int
    value_sha256: str
    source_sha256: str
    text: str


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _refuse(message: str) -> UsageError:
    return UsageError("AISP_HOST_CONTEXT_INVALID", message, field="served")


def _row(frame: Mapping) -> dict | None:
    authority = frame.get("input_authority")
    envelope = authority.get("program_contracts") if isinstance(authority, Mapping) else None
    items = envelope.get("items") if isinstance(envelope, Mapping) else None
    if items is None:
        return None
    if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
        raise _refuse("expected the engine's current program contract catalog")
    candidates = [item for item in items if item.get("field") == _FIELD]
    if len(candidates) > 1:
        raise _refuse("the current AISP user contract must occur exactly once")
    return candidates[0] if candidates else None



def _require_sdk_turn(ctx: Ctx, cache: Path) -> None:
    turn = ctx._delivery_turn
    if (turn is None or turn.get("trace_id") != ctx.data.get("trace_id")
            or _records.delivery_turn(cache) != turn):
        raise _refuse("the SDK context no longer belongs to the current host turn")


def _sdk_run(ctx: Ctx):
    if type(ctx) is not Ctx or ctx.kind != "program" or not ctx.cache_dir or not ctx.session_id or not ctx.turn_id:
        raise _refuse("an active SoulRun SDK program context is required")
    root = (ctx.places or {}).get("soulrun_cache_dir")
    cache = Path(ctx.cache_dir).resolve()
    if not isinstance(root, str) or cache != (Path(root) / _select.CACHE_DIRNAME / ctx.turn_id).resolve():
        raise _refuse("the native cache is outside its SDK root")
    root = Path(root).resolve()
    if cache.parent != (root / _select.CACHE_DIRNAME).resolve() or cache.name != ctx.turn_id:
        raise _refuse("the native cache is outside its SDK root")
    note = _records.read_run_record(root, cache.name)
    version = _engine.version()
    digest = _engine.manifest().get("digest")
    if not note or not digest or note.get("engine_digest") != digest or note.get("engine_version") != version:
        raise UsageError("ENGINE_BUILD_MISMATCH", "the SDK run does not belong to this engine build", field="cache_dir")

    _require_sdk_turn(ctx, cache)
    return cache, root, note, version


def aisp_user_message(ctx: Ctx, served: Mapping, *, agent_ticket: str | None = None) -> AispUserMessage | None:
    """Read the exact author message for an active native SDK occurrence.

    Call after observing a native serve reply, and again just before sending to the
    provider. Use the current SDK turn of this native occurrence, even when the run
    and node have not changed. The trusted host must own this context and its provider session.
    Never supply a frame from model input. An ordinary current node has no AISP
    attachment. Stale, changed or unserved input is refused and nothing is written.
    """
    if type(ctx) is not Ctx or ctx.kind != "program" or not ctx.cache_dir or not ctx.session_id:
        raise _refuse("an active SoulRun SDK program context is required")
    if not isinstance(served, Mapping):
        raise _refuse("the current native serve reply is required")
    node = served.get("node") or {}
    position = node.get("position") if isinstance(node, Mapping) else None
    run = served.get("run") or {}
    if not isinstance(position, Mapping) or not isinstance(run, Mapping):
        raise _refuse("the native serve reply is missing its occurrence or run identity")
    name, visit = node.get("name"), position.get("visit")
    trace_id = ctx.data.get("trace_id")
    if not isinstance(name, str) or type(visit) is not int or visit < 1 or not trace_id:
        raise _refuse("the native serve reply is missing its occurrence or run identity")
    if run.get("trace_id") != trace_id or ctx.turn_id != Path(ctx.cache_dir).name:
        raise _refuse("the native frame belongs to a different run")

    cache, root, note, version = _sdk_run(ctx)

    core = _engine.load("lib.engine_core")
    store = core.RunStore(cache)
    with _engine.translated():
        index = core._read_input_authority(store, agent_ticket)
        if index.get("engine_version") != version:
            raise UsageError("ENGINE_BUILD_MISMATCH", "the active cache engine version differs", field="cache_dir")
        if index.get("session_id") != ctx.session_id or index.get("trace_id") != trace_id:
            raise _refuse("the SDK context belongs to a different session or run")
        if index.get("current") != {"name": name, "visit": visit}:
            raise _refuse("the native frame no longer names the current occurrence")
        key = core._node_key(name, visit)
        if not index.get("nodes", {}).get(key, {}).get("serves"):
            raise _refuse("the current occurrence has not been served")

        entry = core._catalog_entry(index, name)
        row = _row(served)
        if not entry or entry["kind"] not in ("business", "sub"):
            if row is not None or store.read_index() != index:
                raise _refuse("the native frame is inconsistent with the engine node")
            _require_sdk_turn(ctx, cache)
            return None

        def project():
            program = core._load_routed_program(core._read_run_input(store))
            expected = [item for item in core._program_contract_items(store, index, program, entry)
                        if item["field"] == _FIELD]
            return (expected[0], program.aisp_entry) if expected else (None, None)

        original, author = project()
        if row != original:
            raise _refuse("the AISP contract projection changed or was omitted")
        result = None
        if author is not None:
            encoded = _json(author.contract)
            if sha256(encoded.encode("utf-8")).hexdigest() != original["value_sha256"]:
                raise _refuse("the AISP contract digest did not match")
            text = _json({"role": "user", "content": {
                "instruction": author.author_instruction, "aisp_contract": author.contract,
            }})
            if len(text.encode("utf-8")) > _MAX_MESSAGE_BYTES:
                raise UsageError("AISP_HOST_MESSAGE_TOO_LARGE", "AISP host attachment exceeds 256 KiB", field=_FIELD)
            result = AispUserMessage(trace_id, ctx.session_id, name, visit, original["value_sha256"],
                                     original["source_sha256"], text)
        fresh, _ = project()
        if (original != fresh or store.read_index() != index
                or _records.read_run_record(root, cache.name) != note):
            raise _refuse("the run or AISP contract changed during read")
        _require_sdk_turn(ctx, cache)
        return result


def serve_with_module_inputs(ctx: Ctx, *, policy: dict, agent_ticket: str | None = None) -> dict:
    """Serve one explicitly registered native child occurrence for a trusted host.

    The host derives the policy from its own registration and current accepted
    node receipts. It passes selectors and pins, never data from model output or
    user input. Active policy is discarded after this one in-process operation.
    The operation conveys selected input values and grants no provider or tool access.
    """
    cache, root, _, version = _sdk_run(ctx)
    module = _engine.load("lib.module_input_context")
    core = _engine.load("lib.engine_core")
    binding = deepcopy(policy)
    try:
        scope = module.HostContext(binding)
    except module.HostInputError as exc:
        raise UsageError(exc.code, str(exc), field="policy") from exc

    requested = binding["run"]
    manifest = _engine.manifest()
    files = manifest.get("files") or {}
    carriers = [files.get(f"python_tools/lib/{name}.py") for name in ("module_input_context", "module_inputs")]
    expected = {"version": version, "sha256": files.get("python_tools/lib/engine_core.py"),
                "transport_sha256": sha256(_json(carriers).encode("utf-8")).hexdigest()}
    if not all(carriers) or binding["engine"] != expected:
        raise UsageError("ENGINE_BUILD_MISMATCH", "the selected module input transport differs from the SDK build",
                         field="policy")

    # SDK preparation commits a replacement turn under this same lock.
    # Check again after waiting, before any native serve can change the run.
    with _filelock.held(root / _records.SOULRUN_DIR), _engine.translated():
        _require_sdk_turn(ctx, cache)
        index = core.RunStore(cache).read_index()
        if (Path(requested["cache_dir"]).resolve() != cache or requested["trace_id"] != ctx.data.get("trace_id")
                or index.get("trace_id") != requested["trace_id"] or index.get("started_at") != requested["started_at"]
                or index.get("session_id") != ctx.session_id or index.get("engine_version") != version):
            raise _refuse("the module input policy belongs to a different session or run")
        with module.activate(scope):
            return core.serve(cache, agent_ticket=agent_ticket)
