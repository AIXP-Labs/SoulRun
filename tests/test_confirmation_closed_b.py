"""Closed-B advanced prewait outcomes at the real native occurrence."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from test_confirmation_argument_first_use import assert_no_effect, create, digest, receipt


BASE = os.environ.get('SR_867_EXPECT') == 'base'
CASES = [
    pytest.param('1e-400', None, 'timeout_range', id='rounded-positive-underflow'),
    pytest.param('9007199254740992', None, 'timeout_range', id='above-limit'),
    pytest.param('1e309', None, 'timeout_range', id='infinite-literal'),
    pytest.param('-1e309', None, 'timeout_range', id='negative-infinite-literal'),
    pytest.param('"12"', None, 'timeout_type', id='quoted'),
    pytest.param('true', None, 'timeout_type', id='literal-true'),
    pytest.param('false', None, 'timeout_type', id='literal-false'),
    pytest.param('null', None, 'timeout_type', id='literal-null'),
    pytest.param('[1]', None, 'timeout_type', id='literal-array'),
    pytest.param('{"seconds":1}', None, 'timeout_type', id='literal-object'),
    pytest.param('', None, 'timeout_syntax', id='empty-value'),
    pytest.param('limit', '12', 'timeout_type', id='bound-string'),
    pytest.param('limit', True, 'timeout_type', id='bound-bool'),
    pytest.param('limit', None, 'timeout_type', id='bound-null'),
    pytest.param('limit', [1], 'timeout_type', id='bound-array'),
    pytest.param('limit', {'seconds': 1}, 'timeout_type', id='bound-object'),
    pytest.param('limit', 9007199254740992, 'timeout_range', id='bound-above-limit'),
    pytest.param('limit', 10**320, 'timeout_range', id='bound-overflowing-integer'),
    pytest.param('limit', float('inf'), 'timeout_range', id='bound-infinity'),
    pytest.param('limit', float('nan'), 'timeout_range', id='bound-nan'),
]


@pytest.mark.parametrize('timeout,bound,reason', CASES)
def test_native_pre_wait(soulrun, agent, tmp_path, timeout, bound, reason):
    _, core, cache, _, proposal, source = create(soulrun, agent, tmp_path, timeout, 'edge')
    store, before = assert_no_effect(core, cache, tmp_path)
    entry = core._catalog_entry(before, 'Confirm')
    cache_path = core._cache_path_for(store, before, entry, 1)
    with core.confirmation_adapter(cache, clock_ns=lambda: pytest.fail('invalid argument sampled the clock'),
                                   bindings={'limit': bound}):
        result = core.commit(cache, 'Confirm', json.dumps(proposal))
    _, state = assert_no_effect(core, cache, tmp_path)
    if BASE:
        assert result['status'] == 'REJECTED', result
        assert result['errors'][0]['code'] == 'CONFIRM_ARGUMENT_ERROR'
        assert result['errors'][0]['message'] == reason, result
        assert state['current'] == before['current'] and not cache_path.exists()
    else:
        assert result['status'] == 'COMMITTED', result
        assert state['current'] == {'name': 'Recover', 'visit': 1}
        assert state['completed'].count({'name': 'Confirm', 'visit': 1}) == 1
        row = store.read_json(cache_path)
        assert (row['payload']['status'], row['payload']['error_type']) == ('FAIL', 'confirm_argument_error')
        assert not row['gate'] and not row['continuations'] and not row['payload']['output']
        fact = row['machine']['native_confirmation_argument_failure']
        assert (fact['reason'], fact['document_sha256']) == (reason, digest(source))
        assert len([e for e in core.verify_evidence_ledger(cache)['events'] if e.get('node') == 'Confirm']) == 1
    receipt(tmp_path, dict(case=timeout, reason=reason, response=result, current=state['current'],
                           index_state=state['run_state'], candidate_sha256=digest(cache_path) if cache_path.exists() else None,
                           source_sha256=digest(source), gate=0, wait=0, clock_samples=0, ticket=0))


@pytest.mark.parametrize('timeout,reason', [
    ('90, timeout=100', 'timeout_syntax'), (', timeout=100', 'timeout_syntax'),
    ('=10', 'timeout_syntax'), ('foo.bar', 'timeout_syntax'),
], ids=['duplicate-assignment', 'duplicate-with-empty-first', 'extra-equals', 'unsupported-expression'])
def test_preserves_generic_syntax(soulrun, agent, tmp_path, timeout, reason):
    _, core, cache, _, proposal, source = create(soulrun, agent, tmp_path, timeout, 'edge')
    _, before = assert_no_effect(core, cache, tmp_path)
    result = core.commit(cache, 'Confirm', json.dumps(proposal))
    _, state = assert_no_effect(core, cache, tmp_path)
    assert result['status'] == 'REJECTED', result
    assert (result['errors'][0]['code'], result['errors'][0]['message']) == ('CONFIRM_ARGUMENT_ERROR', reason)
    assert state['current'] == before['current']
    receipt(tmp_path, dict(case=timeout, reason=reason, response=result, current=state['current'],
                           source_sha256=digest(source), gate=0, wait=0, clock_samples=0, ticket=0))

def test_actual_cli_empty_timeout_settles_once(soulrun, agent, tmp_path, subprocess_env):
    _, core, cache, _, proposal, source = create(soulrun, agent, tmp_path, '', 'exact')
    argv = [sys.executable, str(Path(core.__file__).parents[1] / 'node_commit.py'),
            '--cache-dir', str(cache), '--node', 'Confirm', '--payload-stdin']
    raw = json.dumps(proposal, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    (tmp_path/'stdin.json').write_bytes(raw)
    result = subprocess.run(argv, input=raw, env=subprocess_env, capture_output=True, timeout=25)
    (tmp_path/'cli.stdout').write_bytes(result.stdout)
    (tmp_path/'cli.stderr').write_bytes(result.stderr)
    body = json.loads(result.stdout)
    store, state = assert_no_effect(core, cache, tmp_path)
    assert result.returncode == 0 and body['status'] == 'COMMITTED', body
    assert state['current'] == {'name': 'Exact', 'visit': 1}
    assert state['completed'].count({'name': 'Confirm', 'visit': 1}) == 1
    entry = core._catalog_entry(state, 'Confirm')
    path = core._cache_path_for(store, state, entry, 1)
    failure = store.read_json(path)['machine']['native_confirmation_argument_failure']
    assert failure['reason'] == 'timeout_syntax' and failure['document_sha256'] == digest(source)
    receipt(tmp_path, dict(cli_exit=result.returncode, arguments=argv, current=state['current'],
                           original_stdin_sha256=digest(tmp_path/'stdin.json'), failure=failure))
