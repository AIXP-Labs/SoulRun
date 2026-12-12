"""Join the private first-map receipts to the original live native parent.

The identity is descriptive. It has no claim, worker or submission authority.
The caller must read the original run and its routed program under the run lock.
"""
from dataclasses import asdict, dataclass

from . import aisop_parse, program_guard
from .accepted_map_collection import AcceptedCollection, CollectionConsumer, ProducerPin, _producer_ledger_hash
from .map_iterator_preflight import IteratorObservation, ProposedFirstItem, _observe
from .run_store import dumps, sha256_bytes, strict_loads


class MapActivationError(ValueError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class NativeMapActivation:
    consumer: CollectionConsumer
    cache_path: str
    engine_build_sha256: str
    parent_ready_at: str
    source_sha256: str
    predecessor: ProducerPin
    predecessor_ledger_hash: str
    proposal: ProposedFirstItem
    source_path: str
    iterator: str
    item_error_policy: str


@dataclass(frozen=True)
class NativeFirstMapIdentity:
    activation: NativeMapActivation
    collection_producer: ProducerPin
    collection_ledger_hash: str
    collection_sha256: str
    item_count: int
    item_sha256: str

    def digest(self) -> str:
        return sha256_bytes(dumps(asdict(self)).encode("utf-8"))


def read_locked(store, index, program, consumer: CollectionConsumer, *, position: int = 0,
                required_concurrency: int = 1) -> NativeMapActivation:
    """Derive the authored first-item coordinates from the current native state."""
    from . import engine_core as ec, map_parent_step

    if (type(consumer) is not CollectionConsumer or type(consumer.visit) is not int or consumer.visit < 1
            or type(consumer.trace_id) is not str or type(consumer.node) is not str
            or type(position) is not int or position != 0 or index.get("run_state") != "RUNNING"
            or index.get("current") != {"name":consumer.node,"visit":consumer.visit}
            or index.get("trace_id") != consumer.trace_id or index.get("call_stack") or index != store.read_index()):
        raise MapActivationError("MAP_NATIVE_CURSOR_UNAVAILABLE")
    program_guard.assert_run_version(index)
    run_input = ec._read_run_input(store)
    pinned_program = ec._load_routed_program(run_input) if run_input.get("program_binding_policy") else None
    if (pinned_program is None or pinned_program != program or program.aisp_entry is not None
            or program.loading_mode != "normal" or program.execution_loading_mode != "normal"
            or program.entry.system.get("protocol") != "AISOP V1.0.0"
            or "host_guarded_confirmation" in (program.runtime or {}) or any(doc.requires_e3 for doc in program.docs.values())):
        raise MapActivationError("MAP_NATIVE_PROGRAM_UNAVAILABLE")
    entry = ec._catalog_entry(index, consumer.node)
    state = index["nodes"].get(ec._node_key(consumer.node, consumer.visit)) or {}
    if (not entry or entry["kind"] != "business" or entry.get("doc") not in (None, program.entry_file)
            or state.get("status") != "ACTIVE" or state.get("serves") != 1 or not state.get("ready_at")
            or any(state.get(key) for key in ("cache_sha256", "committed_at", "dispatch", "module", "module_prefix"))
            or index["gate"].get("question_id")):
        raise MapActivationError("MAP_NATIVE_PARENT_NOT_CLEAN")
    view = ec._view_for(program, entry)
    config = view["reserved"].get("map")
    if (type(config) is not dict or not map_parent_step.supports(view["steps"], view["reserved"])
            or view["gate_sources"] or view["module"] or view["module_unresolved"]):
        raise MapActivationError("MAP_NATIVE_DECLARATION_UNAVAILABLE")
    doc = program.entry
    task = entry["task"] or "main"
    bare = ec._bare(entry)
    predecessor, native_hash = _last_accepted_predecessor(store, index, program, task, bare)
    proposal = ProposedFirstItem(consumer.trace_id, doc.name, task, bare, consumer.visit, predecessor.node, position)
    declaration = _observe(doc, proposal, config.get("items_path"), b"[]", allow_continuing_policies=True,
                           allow_parent_mapping=True, required_concurrency=required_concurrency)
    if declaration.result != "no_items" or not declaration.items_path or not declaration.iterator:
        raise MapActivationError("MAP_NATIVE_DECLARATION_UNAVAILABLE")
    return NativeMapActivation(consumer, store.cache_dir.resolve().as_posix(), index["engine_build_sha256"], state["ready_at"],
                               doc.source_sha256, predecessor, native_hash, proposal, declaration.items_path,
                               declaration.iterator, declaration.item_error_policy)


def _last_accepted_predecessor(store, index, program, task, bare):
    from . import engine_core as ec

    occurrences = index["completed"]
    graph = program.entry.tasks.get(task)
    if not occurrences or not graph:
        raise MapActivationError("MAP_NATIVE_PREDECESSOR_UNAVAILABLE")
    last = occurrences[-1]
    entry = ec._catalog_entry(index, last["name"])
    state = index["nodes"].get(ec._node_key(last["name"], last["visit"])) or {}
    if (not entry or entry["kind"] != "business" or entry.get("doc") not in (None, program.entry_file)
            or (entry.get("task") or "main") != task or state.get("status") != "COMMITTED"
            or not state.get("cache_sha256") or last["name"] not in aisop_parse.predecessors(graph).get(bare, ())):
        raise MapActivationError("MAP_NATIVE_PREDECESSOR_UNAVAILABLE")
    node = graph["nodes"][last["name"]]
    if node.get("next") != [bare] or node.get("branches") or node.get("delegate_to"):
        raise MapActivationError("MAP_NATIVE_PREDECESSOR_UNAVAILABLE")
    predecessor = ProducerPin(last["name"], last["visit"], state["cache_sha256"])
    return predecessor, _producer_ledger_hash(store, index, predecessor)


def bind_receipts(activation: NativeMapActivation, collection: AcceptedCollection,
                  iterator: IteratorObservation) -> NativeFirstMapIdentity:
    """Compare the existing 809 and 805 receipts, without opening or claiming work."""
    if (type(activation) is not NativeMapActivation or type(collection) is not AcceptedCollection
            or type(iterator) is not IteratorObservation or collection.consumer != activation.consumer
            or collection.source_path != activation.source_path or collection.program_source_sha256 != activation.source_sha256
            or collection.producer != activation.predecessor or collection.ledger_entry_hash != activation.predecessor_ledger_hash
            or iterator.proposal != activation.proposal or iterator.source_sha256 != activation.source_sha256
            or iterator.items_path != activation.source_path or iterator.iterator != activation.iterator
            or iterator.item_error_policy != activation.item_error_policy
            or iterator.result != "syntax_ready" or iterator.diagnostic is not None or iterator.item_count != collection.item_count
            or type(collection.value_json) is not bytes or sha256_bytes(collection.value_json) != collection.collection_sha256
            or iterator.collection_sha256 != collection.collection_sha256):
        raise MapActivationError("MAP_NATIVE_RECEIPTS_DIVERGED")
    try:
        values = strict_loads(collection.value_json.decode("utf-8"))
        if type(values) is not list or not values or len(values) != collection.item_count:
            raise ValueError("No matching first item.")
        item_hash = sha256_bytes(dumps(values[0]).encode("utf-8"))
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise MapActivationError("MAP_NATIVE_RECEIPTS_DIVERGED") from exc
    if item_hash != iterator.item_sha256:
        raise MapActivationError("MAP_NATIVE_RECEIPTS_DIVERGED")
    return NativeFirstMapIdentity(activation, collection.producer, collection.ledger_entry_hash,
                                  collection.collection_sha256, collection.item_count, item_hash)
