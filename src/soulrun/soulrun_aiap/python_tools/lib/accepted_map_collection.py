"""Read one collection from an accepted native output mapping, without dispatch."""
from dataclasses import dataclass
import re

from . import module_input_context, program_guard
from .run_store import sha256_bytes


_SOURCE_PATH = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+")
_SHA256 = re.compile(r"[a-f0-9]{64}")


class CollectionSourceError(ValueError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class CollectionConsumer:
    trace_id: str
    node: str
    visit: int


@dataclass(frozen=True)
class ProducerPin:
    node: str
    visit: int
    cache_sha256: str


@dataclass(frozen=True)
class AcceptedCollection:
    consumer: CollectionConsumer
    source_path: str
    producer: ProducerPin
    program_source_sha256: str
    ledger_entry_hash: str
    value_json: bytes
    collection_sha256: str
    item_count: int


def resolve_current_collection(store, consumer: CollectionConsumer, source_path: str, *,
                               expected_producer: ProducerPin | None = None) -> AcceptedCollection:
    """Verify an active normal root occurrence and derive the latest named native source."""
    with store.lock():
        return _resolve_locked(store, store.read_index(), consumer, source_path, expected_producer=expected_producer)


def _resolve_locked(store, index, consumer: CollectionConsumer, source_path: str, *,
                    expected_producer: ProducerPin | None = None) -> AcceptedCollection:
    from . import engine_core

    if type(source_path) is not str or len(source_path) > 256 or not _SOURCE_PATH.fullmatch(source_path):
        raise CollectionSourceError("COLLECTION_PATH_UNAVAILABLE")
    if (type(consumer) is not CollectionConsumer or type(consumer.trace_id) is not str
            or type(consumer.node) is not str or type(consumer.visit) is not int or consumer.visit < 1):
        raise CollectionSourceError("COLLECTION_CONSUMER_UNAVAILABLE")
    if expected_producer is not None and (type(expected_producer) is not ProducerPin
            or type(expected_producer.node) is not str or type(expected_producer.visit) is not int
            or expected_producer.visit < 1 or type(expected_producer.cache_sha256) is not str
            or not _SHA256.fullmatch(expected_producer.cache_sha256)):
        raise CollectionSourceError("COLLECTION_PRODUCER_PIN_INVALID")
    binding, *members = source_path.split(".")
    program_guard.assert_run_version(index)
    if (index["run_state"] != "RUNNING" or index["trace_id"] != consumer.trace_id or index["call_stack"]
            or index["current"] != dict(name=consumer.node, visit=consumer.visit)):
        raise CollectionSourceError("COLLECTION_CONSUMER_UNAVAILABLE")
    entry = engine_core._catalog_entry(index, consumer.node)
    caller = index["nodes"].get(engine_core._node_key(consumer.node, consumer.visit)) or {}
    if not entry or entry["kind"] != "business" or caller.get("status") != "ACTIVE":
        raise CollectionSourceError("COLLECTION_CONSUMER_UNAVAILABLE")
    run_input = engine_core._read_run_input(store)
    program = engine_core._load_routed_program(run_input) if run_input.get("program_binding_policy") else None
    if (not program or program.aisp_entry is not None or program.loading_mode != "normal"
            or program.execution_loading_mode != "normal" or program.entry.system.get("protocol") != "AISOP V1.0.0"
            or "host_guarded_confirmation" in (program.runtime or {}) or any(doc.requires_e3 for doc in program.docs.values())):
        raise CollectionSourceError("COLLECTION_PROGRAM_SCOPE_UNAVAILABLE")
    if binding not in index["context"]:
        raise CollectionSourceError("COLLECTION_BINDING_UNAVAILABLE")
    producer = _latest_producer(index, program, binding)
    if expected_producer is not None and expected_producer != producer:
        raise CollectionSourceError("COLLECTION_PRODUCER_STALE")
    try:
        root = module_input_context._read_source(store, index, program, caller, binding,
            dict(node=producer.node, visit=producer.visit, sha256=producer.cache_sha256, type="object"))
        actual = module_input_context._canonical(index["context"][binding])
        original = module_input_context._canonical(root)
    except (module_input_context.HostInputError, KeyError, TypeError, AttributeError, ValueError, RecursionError) as exc:
        raise CollectionSourceError("COLLECTION_PRODUCER_RECEIPT_INVALID") from exc
    if actual != original:
        raise CollectionSourceError("COLLECTION_BINDING_MISMATCH")
    accepted_hash = _producer_ledger_hash(store, index, producer)
    value = root
    for member in members:
        if type(value) is not dict or member not in value:
            raise CollectionSourceError("COLLECTION_MEMBER_UNAVAILABLE")
        value = value[member]
    if type(value) is not list:
        raise CollectionSourceError("COLLECTION_VALUE_NOT_ARRAY")
    raw = module_input_context._canonical(value)
    return AcceptedCollection(consumer, source_path, producer, program.entry.source_sha256,
                              accepted_hash, raw, sha256_bytes(raw), len(value))


def _latest_producer(index, program, binding):
    from . import engine_core as ec

    for item in reversed(index["completed"]):
        entry = ec._catalog_entry(index, item["name"])
        if not entry or entry["kind"] not in ("business", "sub"):
            continue
        view = ec._view_for(program, entry)
        if not view or view["reserved"].get("output_mapping") != binding:
            continue
        state = index["nodes"].get(ec._node_key(item["name"], item["visit"])) or {}
        digest = state.get("cache_sha256")
        if (entry["kind"] != "business" or state.get("status") != "COMMITTED"
                or type(digest) is not str or not _SHA256.fullmatch(digest)):
            raise CollectionSourceError("COLLECTION_PRODUCER_UNAVAILABLE")
        return ProducerPin(item["name"], item["visit"], digest)
    raise CollectionSourceError("COLLECTION_PRODUCER_UNAVAILABLE")


def _producer_ledger_hash(store, index, producer):
    from . import engine_core as ec

    events = ec._read_ledger(store)
    if ec.ledger_errors(events):
        raise CollectionSourceError("COLLECTION_LEDGER_INVALID")
    matching = [event for event in events if event.get("kind") == "commit"
                and event.get("node") == producer.node and event.get("visit") == producer.visit]
    if len(matching) != 1:
        raise CollectionSourceError("COLLECTION_LEDGER_MISMATCH")
    receipt = matching[0]
    if (receipt.get("trace_id") != index["trace_id"] or receipt.get("status") != "PASS"
            or receipt.get("engine_version") != ec.ENGINE_VERSION or receipt.get("cache_sha256") != producer.cache_sha256):
        raise CollectionSourceError("COLLECTION_LEDGER_MISMATCH")
    return receipt["entry_hash"]
