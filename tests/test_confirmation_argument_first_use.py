"""Native AISOP failure from a reached confirmation with an unusable timeout."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import os
import subprocess
import sys

import pytest

from conftest import AIAP_DOC, assert_engine_core_origin, write_json
from helpers import HOST, QUESTION, route_payload
from soulrun import SoulRunError, host


PROMPT = 'Accept the synthetic record?'
SOURCE = f"sys.io.confirm('{PROMPT}', timeout="
MENU = {
    'question': PROMPT,
    'options': [
        {'intent': 'accept', 'kind': 'execute', 'label': 'Accept this record'},
        {'intent': 'cancel', 'kind': 'cancel', 'label': 'Cancel'},
    ],
    'closing': 'Choose by number.',
    'recommendation': 'accept',
    'advice': 'The synthetic record is fixed.',
    'explanation': 'The menu refers to the synthetic record.',
}
EXPECTED_MODE = os.environ.get('SR_861_EXPECT', 'candidate')


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def commit(core, cache, frame, proposal):
    return core.commit(cache, frame['node']['name'], json.dumps(proposal))


def create(soulrun, agent, tmp_path, timeout, rule='exact', *, prefix=False,
           protocol='AISOP V1.0.0', retry=None, use_owner=False, clock=None, timer=None):
    folder = agent / 'aiap/demo_aiap'
    doc = deepcopy(AIAP_DOC)
    doc[0]['content'].update(protocol=protocol, flow_format='jsonflow')
    graph = {'Prior': {'next': ['Confirm']},
             'Confirm': {'next': ['Protected']},
             'Protected': {'next': ['End']}, 'End': {},
             'Exact': {'next': ['End']}, 'Default': {'next': ['End']},
             'Recover': {'next': ['End']}}
    activation = {'exact': {'confirm_argument_error': 'Exact', 'default': 'Default'},
                  'default': {'other_error': 'Exact', 'default': 'Default'},
                  'edge': {'other_error': 'Exact'}, 'terminal': {},
                  'revisit': {'confirm_argument_error': 'Prior'}}
    if rule in ('exact', 'default', 'edge'):
        graph['Confirm']['error'] = 'Recover'
    confirm_step = SOURCE + timeout + ')'
    steps = {'step1': 'Preserve the original prefix.', 'step2': confirm_step} if prefix else {'step1': confirm_step}
    function = dict(steps, on_error=activation[rule], output_mapping='ApprovalMustBeAbsent')
    if retry is not None:
        function['retry_policy'] = retry
    functions = {node: {'step1': f'Record synthetic outcome at {node}.'} for node in graph if node != 'End'}
    functions['Confirm'] = function
    functions['Prior']['output_mapping'] = 'prior_evidence'
    doc[1]['content'].update(instruction='RUN aisop.main' if protocol.startswith('AISOP') else 'ASSERT RUN aisop.main',
                             aisop={'main': graph}, functions=functions)
    source = folder / 'main.aisop.json'
    write_json(source, doc)
    ctx = soulrun(user_message=QUESTION, aiap=folder, session_id='confirm-prewait',
                  soulrun_cache_dir=tmp_path / 'cache', channel='cli', **HOST)
    cache = Path(ctx.cache_dir)
    core = host.engine('lib.engine_core')
    assert_engine_core_origin(core.__file__)
    owner = None
    if timeout in ('0', '-1', 'missing_limit', '-0.0', 'limit') and use_owner:
        owner = host.bind_timed_confirmation(ctx, clock_ns=clock,
                                             timer_factory=timer,
                                             bindings={'limit': -1} if timeout == 'limit' else {})
    match = core.serve(cache)
    assert commit(core, cache, match, route_payload(match, 'demo_aiap'))['status'] == 'COMMITTED'
    setup = core.serve(cache)
    payload = setup['payload_skeleton']
    payload.update(output='Prior > Confirm > Protected', outer_nodes_in_path=['Prior', 'Confirm', 'Protected'],
                   user_summary='Record the planned synthetic path.')
    assert commit(core, cache, setup, payload)['status'] == 'COMMITTED'
    prior = core.serve(cache)
    payload = prior['payload_skeleton']
    payload.update(output='Original prior evidence.', user_summary='Preserve the prior evidence.',
                   user_message={'has': False, 'items': [], 'not_applicable': [], 'none_reason': 'Synthetic evidence only.'})
    assert commit(core, cache, prior, payload)['status'] == 'COMMITTED'
    frame = core.serve(cache)
    assert frame['node']['name'] == 'Confirm', frame
    proposal = frame['payload_skeleton']
    proposal.update(status='PARTIAL', gate=deepcopy(MENU), output={'unsafe': 'Never deliver.'},
                    user_summary='Synthetic confirmation request.',
                    steps={'done': ['step1'] if prefix else [], 'not_applicable': [],
                           'remaining': ['step2'] if prefix else ['step1']})
    return owner, core, cache, frame, proposal, source


def assert_no_effect(core, cache, tmp_path):
    store = core.RunStore(cache)
    state = store.read_index()
    assert not state['gate']['history'] and not state['tickets']
    assert not list(cache.glob('_gate.*.json'))
    assert not list(store.public_dir.glob('menu.*.txt'))
    assert not list(store.public_dir.glob('pause.*.txt'))
    assert 'ApprovalMustBeAbsent' not in state['context']
    assert state['context']['prior_evidence'] == 'Original prior evidence.'
    assert not any(n.get('serves') for key, n in state['nodes'].items() if key.startswith('Protected'))
    assert cache.is_relative_to(tmp_path)
    return store, state


def receipt(tmp_path, value):
    write_json(tmp_path / 'receipt.json', value)


@pytest.mark.parametrize('timeout,rule,reason,target', [
    ('0', 'exact', 'timeout_range', 'Exact'),
    ('-1', 'default', 'timeout_range', 'Default'),
    ('missing_limit', 'edge', 'timeout_binding_missing', 'Recover'),
    ('-0.0', 'terminal', 'timeout_range', None),
    ('limit', 'exact', 'timeout_range', 'Exact'),
], ids=['zero', 'negative', 'missing', 'negative-zero', 'owned-negative'])
def test_native_failure(soulrun, agent, tmp_path, timeout, rule, reason, target):
    sampled = []
    timers = []
    owner, core, cache, frame, proposal, source = create(
        soulrun, agent, tmp_path, timeout, rule, use_owner=True,
        clock=lambda: sampled.append(True) or 1, timer=lambda *_: timers.append(True))
    store, before = assert_no_effect(core, cache, tmp_path)
    prior = core._cache_path_for(store, before, core._catalog_entry(before, 'Prior'), 1)
    prior_sha = digest(prior)
    try:
        result = owner.commit('Confirm', proposal)
        _, state = assert_no_effect(core, cache, tmp_path)
        entry = core._catalog_entry(state, 'Confirm')
        cache_file = core._cache_path_for(store, state, entry, 1)
        changed = {}
        if EXPECTED_MODE == 'base':
            assert result['status'] == 'REJECTED' and result['errors'][0]['code'] == 'CONFIRM_ARGUMENT_ERROR', result
            assert result['errors'][0]['message'] == reason, result
            assert state['current'] == before['current']
            assert state['completed'] == before['completed']
            assert not cache_file.exists()
        else:
            assert result['status'] == 'COMMITTED', result
            assert (result['next'] or {}).get('node') == target
            if target is None:
                assert state['run_state'] == 'FAILED' and state['run_termination']['kind'] == 'fatal'
            else:
                assert state['current']['name'] == target
            row = store.read_json(cache_file)
            assert state['nodes']['Confirm']['status'] == 'FAILED'
            assert row['payload']['status'] == 'FAIL' and row['payload']['error_type'] == 'confirm_argument_error'
            assert row['payload']['output'] == {} and not row['gate'] and not row['continuations']
            fact = row['machine']['native_confirmation_argument_failure']
            assert fact == {'error_type': 'confirm_argument_error', 'reason': reason, 'node': 'Confirm',
                            'visit': 1, 'step': 'step1', 'trace_id': state['trace_id'], 'task': 'main',
                            'document_sha256': digest(source)}
            rows = [e for e in core.verify_evidence_ledger(cache)['events'] if e.get('node') == 'Confirm']
            assert len(rows) == 1
            changed = {'cache_sha256': digest(cache_file), 'failed_occurrences': rows, 'fact': fact}
            replay = owner.commit('Confirm', proposal)
            assert replay['status'] == 'REJECTED'
            assert replay['errors'][0]['code'] == ('NODE_MISMATCH' if target else 'RUN_STATE_FORBIDS_COMMIT')
            assert digest(cache_file) == changed['cache_sha256']
        assert not sampled and not timers and not owner.question_id
        assert digest(prior) == prior_sha
        receipt(tmp_path, dict(engine=state['engine_build_sha256'], case=timeout, rule=rule, native_reply=result,
                               current=state['current'], gate_count=0, sample_count=0, timer_count=0, ticket_count=0,
                               original_prior_sha256=prior_sha, **changed))
    finally:
        owner.close()


@pytest.mark.parametrize('kind,timeout,code', [
    ('positive-no-clock', '1', 'CONFIRM_CLOCK_CAPABILITY_ERROR'),
    ('quoted', '"12"', 'CONFIRM_ARGUMENT_ERROR'),
    ('upper', '9007199254740992', 'CONFIRM_ARGUMENT_ERROR'),
    ('underflow', '1e-400', 'CONFIRM_ARGUMENT_ERROR'),
    ('bad-menu', '0', 'SCHEMA_INVALID'),
    ('wrong-node', '0', 'NODE_MISMATCH'),
    ('no-gate', '0', 'GATE_REQUIRED'),
    ('prefix', '0', 'CONFIRM_ARGUMENT_ERROR'),
    ('aiap', '0', 'CONFIRM_ARGUMENT_ERROR'),
], ids=['positive-no-clock', 'quoted', 'upper', 'underflow', 'bad-menu', 'wrong-node', 'no-gate', 'prefix', 'aiap'])
def test_preserves_rejection(soulrun, agent, tmp_path, kind, timeout, code):
    _, core, cache, frame, proposal, source = create(
        soulrun, agent, tmp_path, timeout, prefix=kind == 'prefix',
        protocol='AIAP V1.0.0' if kind in ('aiap', 'quoted', 'upper', 'underflow') else 'AISOP V1.0.0')
    _, before = assert_no_effect(core, cache, tmp_path)
    if kind == 'bad-menu':
        proposal['gate']['options'] = []
    if kind == 'no-gate':
        proposal.pop('gate')
        proposal['status'] = 'FAIL'
        proposal['steps'] = {'done': ['step1'], 'not_applicable': [], 'remaining': []}
    node = 'Wrong' if kind == 'wrong-node' else 'Confirm'
    result = core.commit(cache, node, json.dumps(proposal))
    assert result['status'] == 'REJECTED' and result['errors'][0]['code'] == code, result
    _, after = assert_no_effect(core, cache, tmp_path)
    assert before['current'] == after['current'] and before['completed'] == after['completed']
    receipt(tmp_path, dict(case=kind, native_reply=result, current=after['current'], source_sha256=digest(source)))


def test_native_cli_reads_original_proposal(soulrun, agent, tmp_path, subprocess_env):
    _, core, cache, _, proposal, source = create(soulrun, agent, tmp_path, 'missing_limit', 'edge')
    cmd = [sys.executable, str(Path(core.__file__).parents[1] / 'node_commit.py'),
           '--cache-dir', str(cache), '--node', 'Confirm', '--payload-stdin']
    original = json.dumps(proposal, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    (tmp_path / 'stdin.json').write_bytes(original)
    result = subprocess.run(cmd, input=original, env=subprocess_env, capture_output=True, timeout=25)
    (tmp_path / 'cli.stdout').write_bytes(result.stdout)
    (tmp_path / 'cli.stderr').write_bytes(result.stderr)
    response = json.loads(result.stdout)
    _, state = assert_no_effect(core, cache, tmp_path)
    assert result.returncode == 0 and response['status'] == 'COMMITTED', response
    assert state['current'] == {'name': 'Recover', 'visit': 1}
    receipt(tmp_path, dict(cli_exit=result.returncode, arguments=cmd, stdin_sha256=digest(tmp_path/'stdin.json'),
                           stdout_sha256=digest(tmp_path/'cli.stdout'), stderr_sha256=digest(tmp_path/'cli.stderr'),
                           current=state['current'], source_sha256=digest(source)))


def test_native_unindexed_failure_is_retained(soulrun, agent, tmp_path, monkeypatch):
    owner, core, cache, _, proposal, source = create(
        soulrun, agent, tmp_path, '0', use_owner=True,
        clock=lambda: pytest.fail('confirm clock sampled'), timer=lambda *_: pytest.fail('timer created'))
    store, before = assert_no_effect(core, cache, tmp_path)
    indexed = core._write_index
    entry = core._catalog_entry(before, 'Confirm')
    original = core._cache_path_for(store, before, entry, 1)

    def cut_write(actual, data):
        if any(row['name'] == 'Confirm' for row in data['completed']):
            raise RuntimeError('intentional unindexed prewait failure')
        return indexed(actual, data)

    try:
        with monkeypatch.context() as m:
            m.setattr(core, '_write_index', cut_write)
            with pytest.raises(RuntimeError, match='intentional unindexed'):
                owner.commit('Confirm', proposal)
        assert store.read_json(original)['payload']['error_type'] == 'confirm_argument_error'
        sha = digest(original)
        first_ledger = core.verify_evidence_ledger(cache)
        assert len([e for e in first_ledger['events'] if e.get('node') == 'Confirm']) == 1
        with pytest.raises(SoulRunError, match='ENGINE_ORPHAN_WRITE_SET_UNPROVEN'):
            owner.serve()
        replay = owner.commit('Confirm', proposal)
        assert replay['status'] == 'REJECTED'
        assert replay['errors'][0]['code'] == 'ENGINE_ORPHAN_WRITE_SET_UNPROVEN'
        _, after = assert_no_effect(core, cache, tmp_path)
        assert after['current'] == before['current'] and after['completed'] == before['completed']
        assert digest(original) == sha and core.verify_evidence_ledger(cache) == first_ledger
        receipt(tmp_path, dict(result='STOP_ORIGINAL', sha256=sha, native_ledger=first_ledger,
                               unfinished_current=after['current'], replay=replay, source_sha256=digest(source)))
    finally:
        owner.close()


def test_authored_error_revisit_is_observed_without_starting_target(soulrun, agent, tmp_path):
    _, core, cache, frame, proposal, _ = create(soulrun, agent, tmp_path, '0', 'revisit')
    result = commit(core, cache, frame, proposal)
    store, state = assert_no_effect(core, cache, tmp_path)
    assert result['status'] == 'COMMITTED' and state['current'] == {'name': 'Prior', 'visit': 2}
    reentered = state['nodes'][core._node_key('Prior', 2)]
    assert not reentered['serves']
    revisit = state['revisit_events'][-1]
    assert (revisit['source'], revisit['source_visit'], revisit['target'], revisit['target_visit']) == ('Confirm', 1, 'Prior', 2)
    assert revisit['reason'] == 'error_route' and not revisit['source_gate_ref']
    assert revisit['policy'] == 'OBSERVE_ONLY_NOT_AUTHORIZATION'
    receipt(tmp_path, dict(result=result['status'], revisit=revisit, target_serves=reentered['serves']))
