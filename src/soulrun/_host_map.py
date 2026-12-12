"""Trusted host access to the bounded root map already implemented by the engine."""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import contextmanager
import json
from pathlib import Path
import re
from threading import Lock
from weakref import WeakValueDictionary

from . import _engine
from ._api import Ctx, PathArg
from .errors import UsageError


_owners = WeakValueDictionary()
_registry_lock = Lock()
_STRUCTURED_ASSERTION = "sys.assert('current_item.enabled == true')"
_STRUCTURED_OUTPUT = "Return the original structured item and a JSON null."

def _structured_iterator(iterator):
    return iterator in (
        {"step1":_STRUCTURED_ASSERTION},
        {"step1":_STRUCTURED_ASSERTION,"step2":_STRUCTURED_OUTPUT},
    )
_SCALAR_ASSERTION = re.compile(r"sys\.assert\('current_item == -?[0-9]{1,3}'\)")


class BoundedMapRun:
    """Own one fixed, scoped map on a newly initialized SDK run."""

    def __init__(self, store, core, dispatch, collection, trace, path, digest, *, two_items: bool):
        self._store = store
        self._core = core
        self._dispatch = dispatch
        self._collection = collection
        self._trace = trace
        self._path = path
        self._digest = digest
        self._two_items = two_items
        self._lock = Lock()
        self._closed = False
        self._structured_children = {}

    def _require_open(self):
        if self._closed:
            raise UsageError("MAP_OWNER_CLOSED", "The original map owner is closed.")

    @contextmanager
    def _scope(self):
        native_child = _engine.load("lib.map_structured_completion")
        with self._dispatch.permit_probe(self._store, self._trace, self._digest, entry_path=self._path):
            with native_child.permit_original_children(self._store.cache_dir,self._structured_children):
                yield

    def serve(self):
        with self._lock, _engine.translated():
            self._require_open()
            with self._scope():
                return self._core.serve(self._store.cache_dir)

    def commit(self, node: str, payload: dict):
        with self._lock, _engine.translated():
            self._require_open()
            with self._scope():
                raw = json.dumps(payload, ensure_ascii=True, allow_nan=False)
                return self._core.commit(self._store.cache_dir, node, raw)

    def settle_current(self):
        """Execute the fixed local iterator and settle its original ordinal once."""
        store = self._store
        driver = self._dispatch
        with self._lock, _engine.translated():
            self._require_open()
            with self._scope():
                with store.lock():
                    index = store.read_index()
                    current = index["current"]
                    consumer = self._collection.CollectionConsumer(self._trace, current["name"], current["visit"])
                    try:
                        _, accepted, _, _ = driver._inspect_locked(
                            store,index,consumer,required_concurrency=2 if self._two_items else 1)
                    except driver.FirstDispatchError as exc:
                        if exc.code != "MAP_MAX_ITEMS_EXCEEDED":
                            raise
                        proof = driver.item_limit_failure_locked(store,index,consumer)
                        return driver._commit_settlement_locked(store,index,consumer,proof,None)
                    if self._child_claim(consumer).exists():
                        raise UsageError("MAP_ORIGINAL_CHILD_PENDING", "The original structured child has a separate receipt.")
                    expected = accepted.item_count == 2 if self._two_items else accepted.item_count <= 1
                    if not expected:
                        raise UsageError("MAP_OWNER_SCOPE_UNAVAILABLE", "The original collection is outside the selected bounded map.")
                if self._two_items:
                    return self._settle_pair(consumer)
                pin = None
                if accepted.item_count:
                    result = driver.dispatch_first(store, consumer)
                    if result["state"] not in {"passed", "assertion_failed"}:
                        raise UsageError("MAP_ORIGINAL_RESULT_UNAVAILABLE", "The original iterator result is not proven.")
                    _, receipt = driver._receipt_paths(store, consumer)
                    pin = driver.sha256_bytes(driver._receipt_bytes(receipt))
                return driver.settle_first(store, consumer, receipt_sha256=pin)

    def _settle_pair(self, consumer):
        store = self._store
        dispatch = self._dispatch
        pair = _engine.load("lib.map_paired_dispatch")
        parent = _engine.load("lib.map_parent_step")
        pins = pair.dispatch_pair(store,consumer)
        parent.dispatch(store,consumer,paired_receipts=pins)
        _, receipt = parent._paths(store,consumer)
        parent_pin = dispatch.sha256_bytes(dispatch._receipt_bytes(receipt))
        return pair.settle_pair(store,consumer,pins,parent_receipt_sha256=parent_pin)

    def _child_claim(self, consumer):
        key = self._dispatch._key(consumer)
        return self._store.cache_dir / f"_map_bounded_child.{key}.json"

    def launch_structured_child(self, *, agent_dir: PathArg, package: PathArg,
                                cache_dir: PathArg, session_id: str) -> Ctx:
        """Start the one pure ordinary child, retaining a native parent claim."""
        from ._api import run

        if self._two_items:
            raise UsageError("MAP_CHILD_SCOPE_UNAVAILABLE", "This pair only runs the fixed pure workers.")
        agent = Path(agent_dir).resolve(strict=True)
        program_dir = Path(package).resolve(strict=True)
        child_cache = Path(cache_dir).resolve()
        path = program_dir / "main.aisop.json"
        if (not program_dir.is_relative_to(agent / "aiap") or path.is_symlink()
                or type(session_id) is not str or not session_id):
            raise UsageError("MAP_CHILD_SCOPE_UNAVAILABLE", "The child must be one local original AISOP program.")
        driver = self._dispatch
        store = self._store
        with self._lock, self._scope(), _engine.translated():
            self._require_open()
            with store.lock():
                index = store.read_index()
                current = index["current"]
                consumer = self._collection.CollectionConsumer(self._trace, current["name"], current["visit"])
                program, accepted, observation, activation = driver._inspect_locked(store, index, consumer)
                iterator = program.entry.functions[observation.iterator]
                items = json.loads(accepted.value_json)
                if (current != {"name":"Batch","visit":1} or not _structured_iterator(iterator)
                        or len(items) != 1 or type(items[0]) is not dict or child_cache.exists()):
                    raise UsageError("MAP_CHILD_SCOPE_UNAVAILABLE", "The original owner requires one structured pure child.")
                if not _engine.load("lib.run_store")._regular_path(path):
                    raise UsageError("MAP_CHILD_SCOPE_UNAVAILABLE", "The child author must be a regular local file.")
                with path.open("rb") as authored:
                    raw = authored.read(16 * 1024 + 1)
                if len(raw) > 16 * 1024:
                    raise UsageError("MAP_CHILD_SCOPE_UNAVAILABLE", "The audited child author is bounded.")
                document = driver.strict_loads(raw.decode("utf-8"))
                system, author = (row["content"] for row in document)
                expected_work = dict(iterator)
                if "step2" in expected_work:
                    expected_work["output_mapping"] = "iterator_result"
                if (set(author) - {"instruction","aisop","functions"} or author.get("instruction") != "RUN aisop.main"
                        or system.get("protocol") != "AISOP V1.0.0" or system.get("loading_mode","normal") != "normal"
                        or set(system) - {"protocol","axiom_0","id","name","version","summary","flow_format","trust_level","loading_mode"}
                        or author.get("aisop") != {"main":{"Work":{"next":["End"]},"End":{}}}
                        or author.get("functions") != {"Work":expected_work}):
                    raise UsageError("MAP_CHILD_SCOPE_UNAVAILABLE", "The child must match the exact authored pure iterator.")
                launch = _engine.load("lib.map_item_launch")
                item = items[0]
                item_sha = driver.sha256_bytes(launch.canonical(item))
                author_sha = driver.sha256_bytes(raw)
                if any(path.exists() for path in driver._receipt_paths(store, consumer)):
                    raise UsageError("MAP_CHILD_ALREADY_CLAIMED", "An original iterator ordinal was already claimed.")
                origin = dict(parent_trace=self._trace,parent_node=current["name"],parent_visit=current["visit"],
                              position=0,producer_sha256=accepted.producer.cache_sha256,
                              producer_ledger_sha256=accepted.ledger_entry_hash,
                              collection_sha256=accepted.collection_sha256,item_sha256=item_sha,item_type="object")
                claim = dict(origin=origin,author_sha256=author_sha,author_path=path.as_posix(),
                             child_cache=child_cache.as_posix(),session_id=session_id,activation=activation)
                claim_pin = driver._write_exclusive(self._child_claim(consumer),claim)
                with launch.permit_verified_item(cache_root=child_cache / ".execution_cache", session_id=session_id,
                                                  author=path, author_sha256=author_sha,
                                                  origin={**origin, "claim_sha256":claim_pin}, item=item):
                    child = run(user_message="Verify the one bound local item.", aiap=program_dir, agent_dir=agent,
                                soulrun_cache_dir=child_cache, session_id=session_id, channel="cli",
                                model="local-fixture", host_tools={"agent":False})
                child_store = type(store)(Path(child.cache_dir))
                child_index = child_store.read_index()
                claim_path = self._child_claim(consumer)
                launch_path = claim_path.with_suffix(".launch.json")
                launch_pin = driver._write_exclusive(launch_path, {
                    "claim_sha256":claim_pin, "child_trace":child_index["trace_id"], "session_id":session_id,
                    "initial_index_sha256":driver.sha256_bytes(child_store.index_path.read_bytes()),
                    "structured_input_sha256":child_index["map_item_launch_sha256"],
                })
                native_child = _engine.load("lib.map_structured_completion")
                self._structured_children[driver._key(consumer)] = native_child.OwnedChild(
                    self._store.cache_dir, claim_path, claim_pin, launch_path, launch_pin, child_store.cache_dir,
                    path, author_sha, child_index["trace_id"], session_id, child_index["map_item_launch_sha256"],
                )
                return child

    def settle_structured_child(self):
        """Commit the parent only from this exact child's native terminal evidence."""
        with self._lock, self._scope(), _engine.translated():
            self._require_open()
            current = self._store.read_index()["current"]
            consumer = self._collection.CollectionConsumer(self._trace,current["name"],current["visit"])
            return _engine.load("lib.map_structured_completion").settle(self._store,consumer)

    def close(self):
        with self._lock:
            self._closed = True


def bind_bounded_map(ctx: Ctx, *, entry_path: PathArg, two_items: bool = False) -> BoundedMapRun:
    """Opt in on the original SDK context before its first serve.

    The default owner serves at most one item. An explicit two-item owner uses
    the fixed local integer workers and a native ordered collect parent.
    """
    if type(two_items) is not bool:
        raise UsageError("MAP_OWNER_SCOPE_UNAVAILABLE", "The two-item host choice must be explicit.")
    if type(ctx) is not Ctx or ctx.kind != "program" or not ctx.cache_dir:
        raise UsageError("MAP_FRESH_RUN_REQUIRED", "Expected one fresh SDK program context.", field="ctx")
    path = Path(entry_path).resolve(strict=True)
    cache = Path(ctx.cache_dir).resolve(strict=True)
    core = _engine.load("lib.engine_core")
    dispatch = _engine.load("lib.map_first_dispatch")
    collection = _engine.load("lib.accepted_map_collection")
    store = _engine.load("lib.run_store").RunStore(cache)
    with _registry_lock, store.lock(), _engine.translated():
        index = store.read_index()
        if (not isinstance(ctx.data, Mapping) or ctx.session_id != index["session_id"]
                or ctx.turn_id != store.cache_dir.name or ctx.data.get("trace_id") != index["trace_id"]):
            raise UsageError("MAP_OWNER_CONTEXT_MISMATCH", "The SDK context belongs to a different run.", field="ctx")
        if cache in _owners:
            raise UsageError("MAP_OWNER_ALREADY_BOUND", "The run already has its original map owner.")
        stored = core._read_run_input(store)
        route = index["nodes"].get(core.NODE_MATCH)
        if (index["run_state"] != "RUNNING" or index["current"] != {"name":core.NODE_MATCH,"visit":1}
                or route is None or route.get("serves") or stored.get("routed")
                or stored.get("program_binding_policy") != 1):
            raise UsageError("MAP_FRESH_RUN_REQUIRED", "Bind before first serving this immutable original route.")
        offered = [candidate for candidate in stored["snapshot"]
                   if (Path(candidate["dir"]) / candidate["entry_file"]).resolve() == path]
        if len(offered) != 1:
            raise UsageError("MAP_SOURCE_NOT_OFFERED", "Expected one bound original program in the registry.")
        program = core._load_bound_program(stored, offered[0])
        digest = program.entry.source_sha256
        with dispatch.permit_probe(store, index["trace_id"], digest, entry_path=path):
            name = dispatch.admitted_driver(store, index, program)
        if name is None:
            raise UsageError("MAP_OWNER_SCOPE_UNAVAILABLE", "The program has no supported bounded original map.")
        driver = program.entry.functions[name]
        config = driver["map"]
        iterator_name = config.get("iterator") if type(config) is dict else None
        iterator = program.entry.functions.get(iterator_name) if type(iterator_name) is str else None
        step = iterator.get("step1") if type(iterator) is dict and set(iterator) == {"step1"} else None
        supported_iterator = _structured_iterator(iterator) or (type(step) is str and _SCALAR_ASSERTION.fullmatch(step))
        if (type(config) is not dict or set(config) - {"items_path","iterator","max_items","concurrency","on_item_error"}
                or config.get("items_path") != "state.items" or type(config.get("max_items")) is not int
                or type(config.get("concurrency",1)) is not int):
            raise UsageError("MAP_OWNER_SCOPE_UNAVAILABLE", "The original map declaration is outside this bounded owner.")
        if two_items:
            pair_iterator = iterator == {"step1":dispatch._OUTPUT_STEP}
            if type(iterator) is dict and set(iterator) == {"step1","step2"}:
                pair_iterator = (type(iterator["step1"]) is str and dispatch._ASSERTION.fullmatch(iterator["step1"])
                                 and iterator["step2"] == dispatch._OUTPUT_STEP)
            parent_steps = _engine.load("lib.map_parent_step")
            if (config["max_items"] != 2 or config.get("concurrency") != 2 or config.get("on_item_error") != "collect"
                    or set(driver) not in ({"map","output_mapping","step1","step2"},
                                           {"map","output_mapping","step1","step2","on_error"})
                    or driver.get("step1") != "sys.assert('state.items != null')"
                    or driver.get("step2") != parent_steps._EXPLICIT_OUTPUT or not pair_iterator):
                raise UsageError("MAP_OWNER_SCOPE_UNAVAILABLE", "The pair requires the exact authored pure aggregation form.")
        elif (set(driver) not in ({"map"},{"map","on_error"}) or not 0 <= config["max_items"] <= 1
                or config.get("concurrency",1) != 1 or config.get("on_item_error","fail") != "fail"
                or not supported_iterator):
            raise UsageError("MAP_OWNER_SCOPE_UNAVAILABLE", "This owner only accepts one pure local assertion and no parent steps.")
        owner = BoundedMapRun(store,core,dispatch,collection,index["trace_id"],path,digest,two_items=two_items)
        _owners[cache] = owner
        return owner
