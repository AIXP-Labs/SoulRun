"""Two bounded pure workers under the original native map host scope."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from threading import Event

from . import map_first_dispatch as first, tool_faults
from .run_store import dumps, sha256_bytes


def _digest(value):
    return sha256_bytes(dumps(value).encode("utf-8"))


def _plan(store, index, consumer):
    tool_faults.require_clear(store.cache_dir, index)
    program, accepted, observation, identity = first._inspect_locked(store, index, consumer, required_concurrency=2)
    if accepted.item_count != 2 or observation.item_error_policy != "collect":
        raise first.FirstDispatchError("MAP_PAIR_ADMISSION_UNAVAILABLE")
    operations = tuple(first._operation(program, observation, accepted, position=i) for i in range(2))
    if any("output_step" not in operation for operation in operations):
        raise first.FirstDispatchError("MAP_PAIR_ADMISSION_UNAVAILABLE")
    claims = []
    for position, operation in enumerate(operations):
        claim = first._claim(consumer, accepted, observation, identity, operation)
        claim.update(position=position, item_sha256=_digest(operation["item"]))
        claims.append(claim)
    plan = {"schema_version": 1, "ordered_claims": claims}
    plan_sha = _digest(plan)
    bound_claims = tuple(dict(claim, pair_sha256=plan_sha) for claim in claims)
    return plan, plan_sha, bound_claims, operations


def _paths(store, consumer):
    stem = "_map_pair." + first._key(consumer)
    group = store.cache_dir / f"{stem}.plan.json"
    paths = tuple((store.cache_dir / f"{stem}.{i}.claim.json", store.cache_dir / f"{stem}.{i}.result.json")
                  for i in range(2))
    return group, paths


def dispatch_pair(store, consumer):
    """Admit both positions together and retain two physical process receipts."""
    with store.lock():
        plan, plan_sha, claims, operations = _plan(store, store.read_index(), consumer)
        group, paths = _paths(store, consumer)
        if any(path.exists() or path.is_symlink() for path in (group, *paths[0], *paths[1])):
            raise first.FirstDispatchError("MAP_PAIR_ALREADY_CLAIMED")
        if first._write_exclusive(group, plan) != plan_sha:
            raise first.FirstDispatchError("MAP_PAIR_PLAN_UNVERIFIED")
        claim_shas = tuple(first._write_exclusive(path[0], claim) for path, claim in zip(paths, claims, strict=True))

        begin = Event()
        stop = Event()

        def worker(position):
            begin.wait()
            if stop.is_set():
                return
            return first._launch_once(paths[position][1], claim_shas[position], operations[position],
                                      claims[position]["engine_build_sha256"])

        with ThreadPoolExecutor(max_workers=2) as executor:
            try:
                jobs = tuple(executor.submit(worker, position) for position in range(2))
            except BaseException:
                stop.set()
                raise
            finally:
                begin.set()
            results = tuple(job.result() for job in jobs)
        return tuple(_digest(result) for result in results)


def read_pair(store, consumer, pins):
    """Return independently verified cells in original order with no parent state mutation."""
    with store.lock():
        proof = settlement_locked(store, store.read_index(), consumer, pins)
        return tuple(proof["private_cells"])


def settlement_locked(store, index, consumer, pins):
    """Reconstruct the proof used for both the native parent and interrupted commit recovery."""
    if (type(pins) not in (list, tuple) or len(pins) != 2
            or any(type(pin) is not str or not first._DIGEST.fullmatch(pin) for pin in pins)
            or pins[0] == pins[1]):
        raise first.FirstDispatchError("MAP_PAIR_RECEIPT_PINS_REQUIRED")
    plan, plan_sha, claims, operations = _plan(store, index, consumer)
    group, paths = _paths(store, consumer)
    raw = first._receipt_bytes(group)
    if raw != dumps(plan).encode("utf-8") or sha256_bytes(raw) != plan_sha:
        raise first.FirstDispatchError("MAP_PAIR_PLAN_UNVERIFIED")
    claim_pins, outcomes, cells = [], [], []
    for path, claim, operation, pin in zip(paths, claims, operations, pins, strict=True):
        claim_pin, passed, output = first._verify_worker_receipt(*path, claim, pin, operation=operation)
        claim_pins.append(claim_pin)
        outcomes.append(passed)
        cells.append(output if passed else {"status": "error", "error": {"type": "assertion_error"}})
    return {
        "schema_version": 1, "consumer": asdict(consumer), "activation_sha256": claims[0]["activation_sha256"],
        "collection_sha256": claims[0]["collection_sha256"], "item_count": 2,
        "claim_sha256": claim_pins[0], "receipt_sha256": pins[0], "passed": True,
        "terminal_positions": [0, 1], "item_outcomes": outcomes, "item_error_policy": "collect",
        "private_cells": cells, "second_claim_sha256": claim_pins[1], "second_receipt_sha256": pins[1],
        "paired_plan_sha256": plan_sha,
    }


def settle_pair(store, consumer, pins, *, parent_receipt_sha256=None):
    """Commit on the original cursor after both independent terminals and any authored parent step."""
    with store.lock():
        index = store.read_index()
        proof = settlement_locked(store, index, consumer, pins)
        return first._commit_settlement_locked(store, index, consumer, proof, parent_receipt_sha256)
