"""Inspect one proposed first map item against a locally bound authored iterator.

This is private diagnostic evidence. No runtime entry calls it, and the result
has no dispatch authority. A future scheduler must establish a live activation
and supply its resolved collection before it can use a check like this one.
"""
from dataclasses import dataclass, replace
from typing import Literal

from . import aisop_parse, program_guard
from .run_store import dumps, sha256_bytes, strict_loads


_MAX_OBSERVATION_BYTES = 256 * 1024


@dataclass(frozen=True)
class ProposedFirstItem:
    trace_id: str
    file: str
    task: str
    node: str
    visit: int
    predecessor: str
    position: int


@dataclass(frozen=True)
class IteratorObservation:
    proposal: ProposedFirstItem
    source_sha256: str
    items_path: str | None = None
    iterator: str | None = None
    collection_sha256: str | None = None
    item_count: int | None = None
    item_sha256: str | None = None
    result: Literal["rejected", "no_items", "syntax_ready"] = "rejected"
    diagnostic: str | None = None
    item_error_policy: str | None = None


def inspect_first_item(store, proposal: ProposedFirstItem, *, source: str, collection_json: bytes) -> IteratorObservation:
    """Re-read the selected run's exact bound program and inspect a proposed first item."""
    from . import engine_core

    if (type(proposal) is not ProposedFirstItem or type(proposal.visit) is not int or proposal.visit < 1
            or type(proposal.position) is not int or proposal.position != 0
            or any(type(value) is not str or not value for value in (
                proposal.trace_id, proposal.file, proposal.task, proposal.node, proposal.predecessor))):
        raise ValueError("Expected exact coordinates for one proposed first map item.")
    with store.lock():
        index = store.read_index()
        program_guard.assert_run_version(index)
        run_input = engine_core._read_run_input(store)
        if proposal.trace_id != index["trace_id"] or not run_input.get("program_binding_policy"):
            raise ValueError("The exact originally bound run is required.")
        program = engine_core._load_routed_program(run_input)
        if (program is None or program.aisp_entry is not None or program.loading_mode != "normal"
                or program.execution_loading_mode != "normal" or program.entry.system.get("protocol") != "AISOP V1.0.0"
                or "host_guarded_confirmation" in (program.runtime or {}) or any(doc.requires_e3 for doc in program.docs.values())):
            raise ValueError("This observation requires a bound normal AISOP V1.0.0 route.")
        doc = program.docs.get(proposal.file)
        graph = doc.tasks.get(proposal.task) if doc else None
        if (doc is None or doc.system.get("protocol") != "AISOP V1.0.0" or not doc.source_sha256
                or not graph or proposal.node not in graph["nodes"]
                or proposal.predecessor not in aisop_parse.predecessors(graph).get(proposal.node, ())):
            raise ValueError("The selected original file or authored graph relationship differs.")
        return _observe(doc, proposal, source, collection_json)


def _observe(doc, proposal, source, collection_json, *, allow_continuing_policies=False, allow_parent_mapping=False,
             required_concurrency=1):
    observed = IteratorObservation(proposal, doc.source_sha256)
    try:
        driver = aisop_parse.describe_function(proposal.node, doc.functions.get(proposal.node), doc.system.get("protocol"))
    except aisop_parse.AisopFormatError:
        return replace(observed, diagnostic="MAP_DRIVER_SYNTAX_INVALID")
    config = driver["reserved"].get("map")
    if type(config) is not dict or set(config) - {"items_path", "iterator", "max_items", "concurrency", "on_item_error"}:
        return replace(observed, diagnostic="MAP_DRIVER_SCOPE_UNAVAILABLE")
    if driver["reserved"].keys() != {"map"}:
        from . import map_parent_step
        if not allow_parent_mapping or not map_parent_step.supports(driver['steps'], driver['reserved']):
            return replace(observed, diagnostic="MAP_DRIVER_SCOPE_UNAVAILABLE")
    path, iterator = config.get("items_path"), config.get("iterator")
    limit = config.get("max_items")
    policy = config.get("on_item_error", "fail")
    allowed_policies = ("fail", "skip", "collect") if allow_continuing_policies else ("fail",)
    if (type(path) is not str or not path or type(iterator) is not str or not iterator
            or type(config.get("concurrency", 1)) is not int or config.get("concurrency", 1) != required_concurrency
            or type(policy) is not str or policy not in allowed_policies
            or "max_items" in config and (type(limit) is not int or limit < 0)):
        return replace(observed, diagnostic="MAP_DRIVER_SCOPE_UNAVAILABLE")
    observed = replace(observed, items_path=path, iterator=iterator, item_error_policy=policy)
    if type(source) is not str or source != path:
        return replace(observed, diagnostic="MAP_COLLECTION_SOURCE_MISMATCH")
    if type(collection_json) is not bytes or len(collection_json) > _MAX_OBSERVATION_BYTES:
        return replace(observed, diagnostic="MAP_COLLECTION_UNAVAILABLE")
    try:
        items = strict_loads(collection_json.decode("utf-8"))
        if type(items) is not list:
            return replace(observed, diagnostic="MAP_COLLECTION_NOT_ARRAY")
        dumps(items).encode("utf-8")  # Check the entire collection for unsupported JSON values.
    except (ValueError, UnicodeError, RecursionError):
        return replace(observed, diagnostic="MAP_COLLECTION_INVALID")
    observed = replace(observed, collection_sha256=sha256_bytes(collection_json), item_count=len(items))
    if limit is not None and len(items) > limit:
        return replace(observed, diagnostic="MAP_MAX_ITEMS_EXCEEDED")
    if not items:
        return replace(observed, result="no_items")
    observed = replace(observed, item_sha256=sha256_bytes(dumps(items[0]).encode("utf-8")))
    if type(doc.functions.get(iterator)) is not dict:
        return replace(observed, diagnostic="MAP_ITERATOR_UNRESOLVED")
    try:
        definition = aisop_parse.describe_function(iterator, doc.functions[iterator], doc.system.get("protocol"))
    except aisop_parse.AisopFormatError:
        return replace(observed, diagnostic="HUMAN_IO_CALL_INVALID")
    if (definition["reserved"] or not definition["steps"]
            or any(step["mode"] == "non_string" or step.get("sub_task") or step.get("delegate_file")
                   or step.get("bound_sub_task") or (step["sys"] and not step["sys"]["valid"])
                   for step in definition["steps"])):
        return replace(observed, diagnostic="MAP_ITERATOR_SCOPE_UNAVAILABLE")
    return replace(observed, result="syntax_ready")
