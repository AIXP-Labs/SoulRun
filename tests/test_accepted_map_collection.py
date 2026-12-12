"""Original RunStore collection sources without a native map cursor."""
from dataclasses import asdict, replace
from hashlib import sha256
import json
from pathlib import Path

import pytest

from conftest import write_json
from helpers import HOST, route_payload
from soulrun import host
from test_external_document_metadata import _program


def _land(core, store, output, *, next_hint=None, status="PASS"):
    view = core.serve(store.cache_dir)
    payload = view["payload_skeleton"]
    payload.update(status=status, output=output, user_summary="Recorded native fixture output.", user_messages=[],
                   user_message={"has":False,"items":[],"none_reason":"Internal fixture.","not_applicable":[]},
                   steps={"done":["step1"],"remaining":[],"not_applicable":[]})
    if next_hint:
        payload["next_hint"] = next_hint
    if status == "DEGRADED":
        payload["degraded_reason"] = "No accepted collection produced."
    reply = core.commit(store.cache_dir, view["node"]["name"], json.dumps(payload))
    assert reply["status"] == "COMMITTED", reply.get("errors")


def _start(soulrun, agent, tmp_path, *, shape="plain", session="native-collection", last_value="second"):
    folder = agent / "aiap/demo_aiap"
    root = _program("Begin")
    user = root[1]["content"]
    graph = {"Begin":{"next":["Produce"]}, "Produce":{"next":["Decide"]},
             "Decide":{"branches":{"again":"Produce","done":"Distractor"}},
             "Distractor":{"next":["Observe"]}, "Observe":{"next":["End"]}, "End":{}}
    user["aisop"]["main"] = graph
    user["functions"] = {name:{"step1":f"Record fixture {name}."} for name in graph if name != "End"}
    for node, mapping in (("Begin","state"), ("Produce","state"), ("Distractor","other")):
        user["functions"][node]["output_mapping"] = mapping
    write_json(folder / "main.aisop.json", root)
    ctx = soulrun(user_message=f"Observe one mapped collection in {session}.", aiap=folder, session_id=session,
                  soulrun_cache_dir=tmp_path / "cache", channel="cli", **HOST)
    core = host.engine("lib.engine_core")
    store = core.RunStore(Path(ctx.cache_dir))
    first = core.serve(store.cache_dir)
    reply = core.commit(store.cache_dir, "Router.match", json.dumps(route_payload(first, "demo_aiap")))
    assert reply["status"] == "COMMITTED"
    setup = core.serve(store.cache_dir)
    route = setup["payload_skeleton"]
    nodes = ["Begin","Produce","Decide","Distractor","Observe"]
    route.update(output=" > ".join(nodes), outer_nodes_in_path=nodes, user_summary="Bound fixture path.")
    assert core.commit(store.cache_dir, "Router.cache-setup", json.dumps(route))["status"] == "COMMITTED"
    _land(core, store, {"items":["obsolete"], "not_an_array":False})
    _land(core, store, {"items":["first"], "not_an_array":False})
    if shape in {"loop", "degraded"}:
        _land(core, store, "again", next_hint="Produce")
        _land(core, store, {"items":[last_value],"not_an_array":False},
              status="DEGRADED" if shape == "degraded" else "PASS")
    _land(core, store, "done", next_hint="Distractor")
    _land(core, store, {"items":["avoid"], "missing":["decoy"]})
    assert core.serve(store.cache_dir)["node"]["name"] == "Observe"
    state = store.read_index()
    resolver = host.engine("lib.accepted_map_collection")
    occurrence = resolver.CollectionConsumer(state["trace_id"], "Observe", 1)
    return core, resolver, store, occurrence


def _snapshot(store):
    return {path.relative_to(store.cache_dir).as_posix():sha256(path.read_bytes()).hexdigest()
            for path in store.cache_dir.rglob("*") if path.is_file()}


def _producer_cache(core, store, visit):
    index = store.read_index()
    return core._cache_path_for(store, index, core._catalog_entry(index, "Produce"), visit)


def test_native_revisit_and_scope_source(soulrun, agent, tmp_path):
    core, resolver, store, consumer = _start(soulrun, agent, tmp_path, shape="loop")
    prior = _snapshot(store)
    collection = resolver.resolve_current_collection(store, consumer, "state.items")
    assert collection.consumer == consumer and collection.source_path == "state.items"
    assert collection.value_json == b'["second"]' and collection.item_count == 1
    assert collection.collection_sha256 == sha256(collection.value_json).hexdigest()
    producer = collection.producer
    assert (producer.node, producer.visit) == ("Produce", 2)
    assert producer.cache_sha256 == sha256(_producer_cache(core, store, 2).read_bytes()).hexdigest()
    assert collection.program_source_sha256 == core._load_routed_program(core._read_run_input(store)).entry.source_sha256
    old = resolver.ProducerPin("Produce", 1, sha256(_producer_cache(core, store, 1).read_bytes()).hexdigest())
    with pytest.raises(resolver.CollectionSourceError, match="COLLECTION_PRODUCER_STALE"):
        resolver.resolve_current_collection(store, consumer, "state.items", expected_producer=old)
    assert resolver.resolve_current_collection(store, consumer, "state.items", expected_producer=producer) == collection
    ledger = core.verify_evidence_ledger(store.cache_dir)
    assert ledger["ok"] and len([event for event in ledger["events"] if event["entry_hash"] == collection.ledger_entry_hash]) == 1
    assert _snapshot(store) == prior
    record = asdict(collection)
    del record["value_json"]
    (tmp_path / "accepted-source.json").write_text(json.dumps(record, indent=2), encoding="utf-8")


@pytest.mark.parametrize("path,expected", [("state.missing","COLLECTION_MEMBER_UNAVAILABLE"),
                                          ("wrong.items","COLLECTION_BINDING_UNAVAILABLE"),
                                          ("state.not_an_array","COLLECTION_VALUE_NOT_ARRAY")])
def test_no_unrelated_source_fallback(soulrun, agent, tmp_path, path, expected):
    _, resolver, store, consumer = _start(soulrun, agent, tmp_path)
    before = _snapshot(store)
    with pytest.raises(resolver.CollectionSourceError, match=expected):
        resolver.resolve_current_collection(store, consumer, path)
    assert _snapshot(store) == before


def test_latest_degraded_is_not_replaced_by_older_pass(soulrun, agent, tmp_path):
    _, resolver, store, consumer = _start(soulrun, agent, tmp_path, shape="degraded")
    before = _snapshot(store)
    with pytest.raises(resolver.CollectionSourceError, match="COLLECTION_PRODUCER_UNAVAILABLE"):
        resolver.resolve_current_collection(store, consumer, "state.items")
    assert _snapshot(store) == before


def test_foreign_native_receipt_even_with_selected_digest(soulrun, agent, tmp_path):
    core, resolver, store, consumer = _start(soulrun, agent, tmp_path / "original", session="original")
    _, _, foreign_store, foreign_consumer = _start(soulrun, agent, tmp_path / "foreign", session="foreign")
    before = _snapshot(store)
    with pytest.raises(resolver.CollectionSourceError, match="COLLECTION_CONSUMER_UNAVAILABLE"):
        resolver.resolve_current_collection(store, replace(consumer, trace_id=foreign_consumer.trace_id), "state.items")
    assert _snapshot(store) == before
    path = _producer_cache(core, store, 1)
    original = path.read_bytes()
    index_raw = store.index_path.read_bytes()
    foreign = _producer_cache(core, foreign_store, 1).read_bytes()
    source = json.loads(foreign)
    assert source["machine"]["trace_id"] != consumer.trace_id
    index = store.read_index()
    index["nodes"]["Produce"]["cache_sha256"] = sha256(foreign).hexdigest()
    try:
        path.write_bytes(foreign)
        store.write_index(index)
        with pytest.raises(resolver.CollectionSourceError, match="COLLECTION_PRODUCER_RECEIPT_INVALID"):
            resolver.resolve_current_collection(store, consumer, "state.items")
    finally:
        path.write_bytes(original)
        store.index_path.write_bytes(index_raw)
    assert _snapshot(store) == before


@pytest.mark.parametrize("tamper,expected", [("bad_json","COLLECTION_PRODUCER_RECEIPT_INVALID"),
                                             ("wrong_visit","COLLECTION_PRODUCER_RECEIPT_INVALID"),
                                             ("changed_receipt","COLLECTION_LEDGER_MISMATCH"),
                                             ("changed_context","COLLECTION_BINDING_MISMATCH"),
                                             ("broken_ledger","COLLECTION_LEDGER_INVALID")])
def test_receipt_drift_has_no_value(soulrun, agent, tmp_path, tamper, expected):
    core, resolver, store, consumer = _start(soulrun, agent, tmp_path)
    before = _snapshot(store)
    path = _producer_cache(core, store, 1)
    originals = {p:p.read_bytes() for p in (path,store.index_path,store.evidence_path)}
    index = store.read_index()
    try:
        if tamper == "changed_context":
            index["context"]["state"]["items"] = ["forged"]
            store.write_index(index)
        elif tamper == "broken_ledger":
            events = core._read_ledger(store)
            events[-1]["status"] = "FAILED"
            store.evidence_path.write_text(json.dumps(events),encoding="utf-8")
        else:
            record = json.loads(originals[path])
            if tamper == "wrong_visit":
                record["visit"] = 2
            elif tamper == "changed_receipt":
                record["payload"]["user_summary"] = "Different bytes, same shape."
            raw = b'{"broken":' if tamper == "bad_json" else core.dumps(record).encode("utf-8")
            index["nodes"]["Produce"]["cache_sha256"] = sha256(raw).hexdigest()
            path.write_bytes(raw)
            store.write_index(index)
        with pytest.raises(resolver.CollectionSourceError, match=expected):
            resolver.resolve_current_collection(store, consumer, "state.items")
    finally:
        for target, raw in originals.items():
            target.write_bytes(raw)
    assert _snapshot(store) == before
