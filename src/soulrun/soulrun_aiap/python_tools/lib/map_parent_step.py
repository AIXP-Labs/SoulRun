"""One private native map-parent step after authentic iterator settlement."""

import os
from pathlib import Path
import subprocess
import sys

from . import aisop_parse, map_first_dispatch as first, program_guard, stop_state, tool_faults
from .run_store import dumps, sha256_bytes, strict_loads


_SOURCE = Path(__file__).resolve().parents[4]
_EXPRESSIONS = {'state.items != null', 'state.items == null'}
_TEXT = {f"sys.assert('{expression}')": expression for expression in _EXPRESSIONS}
_EXPLICIT_OUTPUT = "Emit the ordered map aggregate as this node's sole output."
_WORKER = 'import sys; sys.path.insert(0, sys.argv[1]); from soulrun import host; host.engine("lib.map_parent_step")._worker_main()'


def supports(steps, reserved):
    if "on_error" in reserved:
        handler = reserved["on_error"]
        if (type(handler) is not dict or set(handler) - {"map_item_limit","assertion_error","default"}
                or any(type(destination) is not str or not destination for destination in handler.values())):
            return False
        if reserved.keys() == {"map","on_error"}:
            return not steps
        config = reserved.get("map")
        if (reserved.keys() != {"map", "output_mapping", "on_error"}
                or set(handler) != {"map_item_limit"} or type(config) is not dict
                or config.get("items_path") != "state.items"
                or type(config.get("max_items")) is not int or config["max_items"] != 2
                or type(config.get("concurrency")) is not int or config["concurrency"] != 2
                or config.get("on_item_error") != "collect" or len(steps) != 2
                or steps[0]["text"] != "sys.assert('state.items != null')"):
            return False
        reserved = {"map": config, "output_mapping": reserved["output_mapping"]}
    if reserved.keys() == {'map'}:
        return not steps or (len(steps) == 1 and type(steps[0]['text']) is str and steps[0]['text'] in _TEXT)
    mapping = reserved.get('output_mapping')
    return (reserved.keys() == {'map', 'output_mapping'} and type(mapping) is str and bool(mapping)
            and len(steps) in (1, 2) and steps[0]['key'] == 'step1'
            and type(steps[0]['text']) is str and steps[0]['text'] in _TEXT
            and (len(steps) == 1 or (steps[1]['key'], steps[1]['text']) == ('step2', _EXPLICIT_OUTPUT)))


def _snapshot(values):
    if type(values) is not list or len(values) > 2 or any(type(item) is not int or not -999 <= item <= 999 for item in values):
        raise first.FirstDispatchError('MAP_PARENT_STEP_INPUT_UNAVAILABLE')
    return {'state': {'items': values}}


def _read_operation_locked(store, index, consumer, proof):
    required_concurrency = 2 if "paired_plan_sha256" in proof else 1
    program, accepted, observation, identity = first._inspect_locked(store, index, consumer,
                                                                     required_concurrency=required_concurrency)
    function = aisop_parse.describe_function(consumer.node, program.entry.functions[consumer.node],
                                             program.entry.system['protocol'])
    steps = function['steps']
    if not steps:
        return None
    step = steps[0]
    call = step.get('sys') or {}
    if (not supports(steps, function['reserved']) or call.get('name') != 'sys.assert' or not call.get('valid') or call.get('store')
            or step.get('assert') or step.get('mixed') or accepted.source_path != 'state.items'
            or accepted.collection_sha256 != proof['collection_sha256'] or identity != proof['activation_sha256']):
        raise first.FirstDispatchError('MAP_PARENT_STEP_UNAVAILABLE')
    operation = {'step': step['key'], 'expression': _TEXT[step['text']],
                 'step_sha256': sha256_bytes(step['text'].encode('utf-8'))}
    if proof['passed']:
        operation['context_snapshot'] = _snapshot(strict_loads(accepted.value_json.decode('utf-8')))
    return operation


def _paths(store, consumer):
    return tuple(store.cache_dir / f'_map_parent.{first._key(consumer)}.{kind}.json' for kind in ('claim', 'result'))


def _claim(index, proof, operation):
    return {'schema_version': 1, 'role': 'map_parent_step', 'engine_build_sha256': index['engine_build_sha256'],
            'original_map_proof': proof, 'operation': operation}


def _request(claim, claim_sha):
    operation = claim['operation']
    return {'engine_build_sha256': claim['engine_build_sha256'], 'claim_sha256': claim_sha,
            'expression': operation['expression'], 'context_snapshot': operation['context_snapshot']}


def dispatch(store, consumer, *, receipt_sha256=None, second_receipt_sha256=None, paired_receipts=None,
             ordinary_pair_sha256=None):
    """One actual child launch after the exact iterator. A durable claim is never retried."""
    with store.lock():
        index = store.read_index()
        tool_faults.require_clear(store.cache_dir, index)
        if ordinary_pair_sha256 is not None:
            from . import map_ordinary_receipts

            if any(value is not None for value in (receipt_sha256,second_receipt_sha256,paired_receipts)):
                raise first.FirstDispatchError('MAP_ORDINARY_PAIR_PIN_REQUIRED')
            proof = map_ordinary_receipts.settlement_locked(store,index,consumer,ordinary_pair_sha256)
        elif paired_receipts is None:
            proof = first.settlement_locked(store, index, consumer, receipt_sha256, second_receipt_sha256)
        else:
            from . import map_paired_dispatch

            if receipt_sha256 is not None or second_receipt_sha256 is not None:
                raise first.FirstDispatchError("MAP_PAIR_RECEIPT_PINS_REQUIRED")
            proof = map_paired_dispatch.settlement_locked(store, index, consumer, paired_receipts)
        operation = _read_operation_locked(store, index, consumer, proof)
        if not operation or not proof['passed']:
            raise first.FirstDispatchError('MAP_PARENT_STEP_NOT_REACHED')
        claim_path, result_path = _paths(store, consumer)
        if any(path.exists() or path.is_symlink() for path in (claim_path, result_path)):
            raise first.FirstDispatchError('MAP_PARENT_STEP_ALREADY_CLAIMED')
        claim = _claim(index, proof, operation)
        claim_sha = first._write_exclusive(claim_path, claim)
        if stop_state.stop_fence(store.cache_dir) is not None:
            raise first.FirstDispatchError('RUN_STOPPED_BY_HUMAN')
        return _launch(result_path, claim, claim_sha)


def prepare_locked(store, index, consumer, proof, parent_pin):
    """Recheck original claim, held result and exact proof for settlement or recovery."""
    operation = _read_operation_locked(store, index, consumer, proof)
    paths = _paths(store, consumer)
    if not operation or not proof['passed']:
        if parent_pin is not None or any(path.exists() or path.is_symlink() for path in paths):
            raise first.FirstDispatchError('MAP_PARENT_STEP_RECEIPT_UNEXPECTED')
        return None if not operation else {'status': 'not_reached', 'step': operation['step']}
    if parent_pin is None:
        raise first.FirstDispatchError('MAP_PARENT_STEP_RECEIPT_REQUIRED')
    claim = _claim(index, proof, operation)
    claim_sha, asserted, _ = first._verify_worker_receipt(*paths, claim, parent_pin)
    expected = aisop_parse.eval_expression(operation['expression'], operation['context_snapshot'])
    if type(expected) is not bool or asserted is not expected:
        raise first.FirstDispatchError('MAP_PARENT_STEP_ASSERTION_MISMATCH')
    return {'status': 'passed' if asserted else 'assertion_failed', 'step': operation['step'],
            'claim_sha256': claim_sha, 'result_sha256': parent_pin, 'step_sha256': operation['step_sha256'],
            'assertion': {'step': operation['step'], 'expression': operation['expression'],
                          'context_snapshot': operation['context_snapshot'], 'result': asserted}}


def payload_parts(proof, own):
    """Derive the body expected by the normal native commit and its recovery."""
    done = [own['step']] if own and own['status'] != 'not_reached' else []
    skipped = [own['step']] if own and own['status'] == 'not_reached' else []
    evidence = [own['assertion']] if done else []
    status = 'PASS' if proof['passed'] and (not own or own['status'] == 'passed') else 'FAIL'
    return status, {'done': done, 'remaining': [], 'not_applicable': skipped}, evidence


def settlement_payload(program, consumer, iterator_proof, own):
    """Settle only the fixed authored output step from two verified iterator positions at most."""
    function = aisop_parse.describe_function(consumer.node, program.entry.functions[consumer.node],
                                             program.entry.system['protocol'])
    authored_steps = function['steps']
    reserved = function['reserved']
    if not supports(authored_steps, reserved):
        raise first.FirstDispatchError('MAP_PARENT_STEP_UNAVAILABLE')
    proof = dict(iterator_proof)
    if own is not None:
        proof['parent_step'] = own
    status, steps, assertions = payload_parts(proof, own)
    terminal = dict(status=status, steps=steps, output={}, assertion_evidence=assertions)
    mapping = reserved.get('output_mapping')
    emission = authored_steps[1] if len(authored_steps) == 2 else None
    if status == 'FAIL':
        if "item_limit_failure" in proof:
            terminal["error_type"] = "map_item_limit"
            steps["not_applicable"] = [step["key"] for step in authored_steps]
        else:
            terminal["error_type"] = "assertion_error"
            if emission:
                steps["not_applicable"].append(emission["key"])
    elif mapping and emission is None:
        proof['mapped_output'] = {'mapping': mapping, 'status': 'missing_output'}
        terminal.update(status='FAIL', error_type='output_mapping_error')
    elif emission:
        cells = iterator_proof['private_cells']
        if type(cells) is not list or len(cells) != proof['item_count'] or proof['terminal_positions'] != list(range(len(cells))):
            raise first.FirstDispatchError('MAP_ORDERED_OUTPUT_UNVERIFIED')
        steps['done'].append(emission['key'])
        proof['mapped_output'] = {'mapping': mapping, 'status': 'explicit', 'step': emission['key'],
                                  'step_sha256': sha256_bytes(emission['text'].encode('utf-8')),
                                  'value_sha256': sha256_bytes(dumps(cells).encode('utf-8'))}
        terminal['output'] = cells
    return proof, terminal


def _launch(result_path, claim, claim_sha):
    request = _request(claim, claim_sha)
    raw = dumps(request).encode('utf-8')
    result = dict(schema_version=1, claim_sha256=claim_sha, launched=False, pid=None, exit_code=None,
                  responded=False, assertion=None, state='spawn_failed', stdout_sha256=None, stderr_sha256=None)
    try:
        worker = subprocess.Popen([sys.executable, '-I', '-B', '-X', 'utf8', '-c', _WORKER, str(_SOURCE)],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError:
        first._write_exclusive(result_path, result)
        return result
    result.update(launched=True, pid=worker.pid, state='worker_unverified')
    stdout, stderr, interruption = first._collect_worker(worker, raw, result)
    if result['state'] == 'worker_unverified' and stderr == b'' and result['exit_code'] in (0, 3):
        assertion = result['exit_code'] == 0
        expected = dumps({'pid': worker.pid, 'claim_sha256': claim_sha, 'engine_build_sha256': request['engine_build_sha256'],
                          'assertion': assertion}).encode('utf-8')
        if stdout == expected:
            result.update(responded=True, assertion=assertion, state='passed' if assertion else 'assertion_failed')
    first._write_exclusive(result_path, result)
    if interruption is not None:
        raise interruption
    return result


def _worker_main():
    wire = sys.stdin.buffer.read(first._MAX_RESPONSE + 1)
    if len(wire) > first._MAX_RESPONSE:
        raise SystemExit(2)
    request = strict_loads(wire.decode('utf-8'))
    build = program_guard.current_build_digest()
    if (type(request) is not dict or set(request) != {'engine_build_sha256', 'claim_sha256', 'expression', 'context_snapshot'}
            or request['engine_build_sha256'] != build or type(request['claim_sha256']) is not str
            or not first._DIGEST.fullmatch(request['claim_sha256']) or type(request['expression']) is not str
            or request['expression'] not in _EXPRESSIONS):
        raise SystemExit(2)
    snapshot = request['context_snapshot']
    if (type(snapshot) is not dict or set(snapshot) != {'state'} or type(snapshot['state']) is not dict
            or set(snapshot['state']) != {'items'} or _snapshot(snapshot['state']['items']) != snapshot):
        raise SystemExit(2)
    value = aisop_parse.eval_expression(request['expression'], snapshot)
    if type(value) is not bool:
        raise SystemExit(2)
    reply = {'pid': os.getpid(), 'claim_sha256': request['claim_sha256'], 'engine_build_sha256': build, 'assertion': value}
    sys.stdout.buffer.write(dumps(reply).encode('utf-8'))
    raise SystemExit(0 if value else 3)
