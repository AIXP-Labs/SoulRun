"""Process-local proof for one pre-index SDK timed confirmation transition."""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from . import confirm_clock, stop_state
from .run_store import RunStore, dumps, sha256_bytes


_MARK = 'original_sdk_timed_pause'
_ORIGIN = ContextVar('sdk_timed_pause_origin', default=None)
_ARMED = ContextVar('sdk_timed_pause_recovery', default=None)


@contextmanager
def originating(adapter, node, visit, trace):
    token = _ORIGIN.set((adapter, node, visit, trace))
    try:
        yield
    finally:
        _ORIGIN.reset(token)


def mark_native_record(store, index, record):
    origin = _ORIGIN.get()
    window = record.get('confirmation_window')
    if (origin and window and record['source'] == 'sys_io_call' and not record.get('guarded_confirmation')
            and not record.get('conditional_reply') and origin[0] is confirm_clock.active_for(store.cache_dir)
            and origin[0].domain == window['domain'] and origin[1:] == (record['node'], record['visit'], index['trace_id'])):
        record[_MARK] = 1


@dataclass(frozen=True)
class Pin:
    adapter: confirm_clock.Adapter
    operation_id: str
    observed_sha256: str
    before_index_sha256: str
    cache_sha256: str
    gate_sha256: str
    ledger_sha256: str
    wait: tuple[str, str, str]


def _pin(store, index, row, verified):
    from . import engine_core as core, fault_reentry

    record = verified['pause_record'] if verified else None
    if not record or type(record.get(_MARK)) is not int or record[_MARK] != 1:
        return None
    adapter = confirm_clock.active_for(store.cache_dir)
    window = record.get('confirmation_window')
    observed = row['write_observation']
    request = fault_reentry.original_request(store, row)
    if (not window or adapter is None or adapter.domain != window['domain'] or window['start_ns'] is not None
            or record.get('guarded_confirmation') or record.get('conditional_reply') or record['source'] != 'sys_io_call'
            or not request or type(request.get(_MARK)) is not int or request[_MARK] != 1):
        return None
    qid = record['question_id']
    core._check_confirmation_question_id(qid)
    if store.exists_path(store.public_dir / f'menu.{qid}.txt'):
        return None
    events = core._read_ledger(store)
    pauses = [e for e in events if e.get('kind') == 'pause' and e.get('question_id') == qid]
    cache_sha = sha256_bytes(store.read_bytes(verified['path']))
    if (len(pauses) != 1 or pauses[0].get('cache_sha256') != cache_sha or verified['last']['payload']['status'] != 'PARTIAL'
            or (pauses[0]['node'], pauses[0]['visit'], pauses[0]['trace_id']) != (record['node'], record['visit'], index['trace_id'])):
        return None
    return Pin(adapter, observed['operation_id'], sha256_bytes(dumps(observed).encode('utf-8')),
               sha256_bytes(store.read_bytes(store.index_path)), cache_sha,
               sha256_bytes(store.read_bytes(store.gate_path(qid))), sha256_bytes(store.read_bytes(store.evidence_path)),
               (qid, pauses[0]['entry_hash'], core._canonical_digest(record)))


def capture(cache_dir, basis, payload_text, operation_id):
    """Use the active SDK clock and only this failed call's original node-commit operation."""
    from . import partial_commit

    store = RunStore(cache_dir)
    node, visit, trace, history, tickets = basis
    with store.lock():
        index = store.read_index()
        if (stop_state.stop_fence(cache_dir) is not None or index['run_state'] != 'RUNNING'
                or index['current'] != {'name': node, 'visit': visit} or index['trace_id'] != trace
                or tuple(r['question_id'] for r in index['gate']['history']) != history
                or tuple(r['question_id'] for r in index['tickets']) != tickets):
            return None
        row = partial_commit.original_intent(store, index)
        if row is None:
            return None
        observed = row['write_observation']
        request = observed.get('request') or {}
        if (observed['operation_id'] != operation_id or request.get('payload_sha256') != sha256_bytes(payload_text.encode('utf-8'))
                or request.get('agent_ticket') is not None or request.get('interpretation') is not False):
            return None
        return _pin(store, index, row, partial_commit.proof(cache_dir, index, row))


@contextmanager
def authorize(pin):
    token = _ARMED.set(pin)
    try:
        yield
    finally:
        _ARMED.reset(token)


def require_recovery(store, index, row, verified, policy):
    """Called under the existing native recovery lock, including the raw route."""
    from .engine_core import EngineError

    observed = row['write_observation']
    pause = verified['pause_record'] or {}
    pinned = _ARMED.get()
    if (pinned is None and _MARK not in pause and _MARK not in (observed.get('request') or {})):
        return
    if stopped := stop_state.stop_fence(store.cache_dir):
        raise EngineError(stopped['code'], stopped['message'])
    if pinned is None or _pin(store, index, row, verified) != pinned:
        raise EngineError('CONFIRM_ORIGINAL_PAUSE_OWNER_REQUIRED', 'This original SDK pause needs its live submitting owner and unchanged evidence.')
    if not policy or policy.get('source') != 'explicit_env' or policy.get('enabled') is not True:
        raise EngineError('CONFIRM_ORIGINAL_PAUSE_POLICY_REQUIRED', 'Explicit original native recovery is disabled.')


def same_applied_evidence(cache_dir, pin):
    """After native forward, the original gate, cache and ledger have kept their bytes."""
    from . import engine_core as core

    store = RunStore(cache_dir)
    with store.lock():
        index = store.read_index()
        node = index['current']['name']
        visit = index['current']['visit']
        entry = core._catalog_entry(index, node)
        qid = pin.wait[0]
        if (confirm_clock.active_for(cache_dir) is not pin.adapter or stop_state.stop_fence(cache_dir) is not None
                or index['run_state'] != 'WAITING_USER'
                or index['gate']['question_id'] != qid or not entry):
            return False
        return (sha256_bytes(store.read_bytes(store.gate_path(qid))) == pin.gate_sha256
                and sha256_bytes(store.read_bytes(core._cache_path_for(store, index, entry, visit))) == pin.cache_sha256
                and sha256_bytes(store.read_bytes(store.evidence_path)) == pin.ledger_sha256)
