"""Only the submitting SDK owner may explicitly finish its original pre-index pause."""

from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import os

import pytest

from soulrun import SoulRunError, host
from test_interrupted_confirmation_owner import pause_payload
from test_timed_confirmation_retry import timed_run as timed_run_fixture

timed_run = timed_run_fixture


def bytes_under(cache):
    return {p.relative_to(cache).as_posix(): p.read_bytes() for p in cache.rglob('*') if p.is_file()}


def save(tmp_path, name, fields):
    path = tmp_path / name
    with path.open('x', encoding='utf-8') as out:
        json.dump(fields, out, ensure_ascii=False, indent=2)


def interrupt(timed_run, monkeypatch, tmp_path):
    session, cache, clock, timers = timed_run()
    core = host.engine('lib.engine_core')
    store = core.RunStore(cache)
    payload = json.dumps(pause_payload(session), ensure_ascii=True, allow_nan=False, indent=3) + '\n'
    before = store.index_path.read_bytes()
    assert not (cache / '_commit_intents/current.json').exists()
    original = core._write_index

    def cut(source, index):
        if source.cache_dir == cache and index['run_state'] == 'WAITING_USER':
            raise OSError('cut at the real original index replacement')
        return original(source, index)

    with monkeypatch.context() as patch:
        patch.setattr(core, '_write_index', cut)
        with pytest.raises(OSError, match='real original index replacement'):
            session.commit('Confirm', payload)
    assert session.question_id is None and not timers and store.index_path.read_bytes() == before
    partial = host.engine('lib.partial_commit')
    index = store.read_index()
    intent = partial.original_intent(store, index)
    proof = partial.proof(cache, index, intent)
    assert proof and index['run_state'] == 'RUNNING' and index['gate']['state'] == 'CLEAR'
    observed = intent['write_observation']
    request = observed['request']
    raw_proposal = cache / request['payload_ref']
    assert raw_proposal.read_bytes() == payload.encode('utf-8') and request['payload_sha256'] == sha256(raw_proposal.read_bytes()).hexdigest()
    assert request['original_sdk_timed_pause'] == proof['pause_record']['original_sdk_timed_pause'] == 1
    qid = proof['pause_record']['question_id']
    assert not (store.public_dir / f'menu.{qid}.txt').exists()
    assert proof['pause_record']['confirmation_window']['start_ns'] is None
    for name, path in (('preindex-original-index.json', store.index_path), ('preindex-original-ledger.json', store.evidence_path),
                       ('preindex-original-cache.json', proof['path']), ('preindex-original-gate.json', store.gate_path(qid)),
                       ('preindex-original-proposal.json', raw_proposal)):
        (tmp_path / name).write_bytes(path.read_bytes())
    save(tmp_path, 'preindex-forward-intent.json', intent)
    return session, core, store, clock, timers, proof, qid


@pytest.mark.parametrize('disabled_value', [None, '0'])
def test_same_owner_needs_explicit_policy_then_preserves_the_original(timed_run, monkeypatch, tmp_path, disabled_value):
    session, core, store, clock, timers, proof, question = interrupt(timed_run, monkeypatch, tmp_path)
    cache = store.cache_dir
    if disabled_value is None:
        monkeypatch.delenv('SOULBOT_RESUME_INTERRUPTED_RUNS', raising=False)
    else:
        monkeypatch.setenv('SOULBOT_RESUME_INTERRUPTED_RUNS', disabled_value)
    before = bytes_under(cache)
    with pytest.raises(SoulRunError, match='CONFIRM_ORIGINAL_PAUSE_POLICY_REQUIRED'):
        session.recover_interrupted_confirmation()
    with pytest.raises(SoulRunError, match='CONFIRM_ORIGINAL_PAUSE_OWNER_REQUIRED'):
        session.serve()
    assert bytes_under(cache) == before
    monkeypatch.setenv('SOULBOT_RESUME_INTERRUPTED_RUNS', '1')
    with pytest.raises(SoulRunError, match='CONFIRM_ORIGINAL_PAUSE_OWNER_REQUIRED'):
        session.serve()
    assert bytes_under(cache) == before
    monkeypatch.setattr(core, 'commit', lambda *a, **kw: pytest.fail('Recovery must not issue another commit'))
    result = session.recover_interrupted_confirmation()
    assert result['resume'] == {'kind': 'waiting_user', 'source': question}
    assert session.question_id == question and not timers
    index = store.read_index()
    assert index['current'] == {'name': proof['pause_record']['node'], 'visit': proof['pause_record']['visit']}
    assert index['trace_id'] == core._read_ledger(store)[-1]['trace_id']
    for path in (store.evidence_path, proof['path'], store.gate_path(question)):
        assert path.read_bytes() == before[path.relative_to(cache).as_posix()]
    assert store.exists_path(store.public_dir / f'menu.{question}.txt')
    assert store.read_json(store.gate_path(question))['confirmation_window']['start_ns'] is None
    with pytest.raises(SoulRunError, match='CONFIRM_ORIGINAL_PAUSE_OWNER_REQUIRED'):
        session.recover_interrupted_confirmation()
    ready = session.mark_confirmation_ready(question)
    assert ready['status'] == 'DELIVERED' and len(timers) == 1
    assert not any(row['kind'] == 'gate_answer' for row in core._read_ledger(store))
    save(tmp_path, 'same-original-explicit-ready.json', {'recovered': result, 'ready': ready, 'answer_count': 0,
                                                         'owner_question': session.question_id})


def test_real_stop_and_unbound_process_cannot_forward_the_original(timed_run, monkeypatch, tmp_path, subprocess_env):
    session, _, store, _, timers, _, question = interrupt(timed_run, monkeypatch, tmp_path)
    cache = store.cache_dir
    monkeypatch.setenv('SOULBOT_RESUME_INTERRUPTED_RUNS', '1')
    child = '''
import sys
from soulrun import host
core = host.engine("lib.engine_core")
cache = sys.argv[1]
try:
    core.serve(cache)
except core.EngineError as exc:
    print(exc.code)
    raise SystemExit(38)
raise AssertionError("unrelated process forwarded original SDK pause")
'''
    before = bytes_under(cache)
    process = subprocess.run([sys.executable, '-B', '-X', 'utf8', '-c', child, str(cache)],
                             capture_output=True, env={**subprocess_env, 'SOULBOT_RESUME_INTERRUPTED_RUNS': '1'}, timeout=10)
    assert process.returncode == 38 and process.stdout.strip() == b'CONFIRM_ORIGINAL_PAUSE_OWNER_REQUIRED' and not process.stderr
    assert before == bytes_under(cache)
    (tmp_path / 'wrong-owner.stdout').write_bytes(process.stdout)
    (tmp_path / 'wrong-owner.stderr').write_bytes(process.stderr)
    save(tmp_path, 'wrong-owner-exit.json', {'actual_exit_code': process.returncode, 'old_index_unchanged': True})
    cli = Path(host.engine('next_node').__file__)
    external = subprocess.run([sys.executable, '-B', '-X', 'utf8', str(cli), '--cache-dir', str(cache), '--json'],
                              capture_output=True, env={**os.environ, 'SOULBOT_RESUME_INTERRUPTED_RUNS': '1'}, timeout=10)
    reply = json.loads(external.stdout)
    assert external.returncode == 2 and reply['errors'][0]['code'] == 'CONFIRM_ORIGINAL_PAUSE_OWNER_REQUIRED'
    assert external.stderr == b'' and before == bytes_under(cache)
    (tmp_path / 'raw-next-node.stdout').write_bytes(external.stdout)
    (tmp_path / 'raw-next-node.stderr').write_bytes(external.stderr)
    save(tmp_path, 'raw-next-node-exit.json', {'actual_exit_code': external.returncode, 'old_index_unchanged': True})
    stopped = host.stop(cache, 'stop-before-original-pause-forward')
    assert stopped['action'] == 'STOPPED'
    after_stop = bytes_under(cache)
    with pytest.raises(SoulRunError, match='RUN_STOPPED_BY_HUMAN'):
        session.recover_interrupted_confirmation()
    assert after_stop == bytes_under(cache) and session.question_id is None and not timers
    assert store.index_path.read_bytes() == before['_index.json'] and not (store.public_dir / f'menu.{question}.txt').exists()
    save(tmp_path, 'real-stop-refusal.json', {'host_stop': stopped, 'old_index_unchanged': True, 'start_writes': 0})


@pytest.mark.parametrize('target', ['remove_request_marker', 'old_index_bytes', 'proposal_bytes', 'gate_bytes'])
def test_changed_original_inputs_leave_index_unchanged(timed_run, monkeypatch, tmp_path, target):
    session, core, store, _, timers, proof, qid = interrupt(timed_run, monkeypatch, tmp_path)
    cache = store.cache_dir
    monkeypatch.setenv('SOULBOT_RESUME_INTERRUPTED_RUNS', '1')
    digest = sha256(store.index_path.read_bytes()).hexdigest()
    head = store.read_json(cache / '_commit_intents/current.json')
    marker = cache / '_commit_intents' / (head['operation_id'] + '.json')
    original = store.read_json(marker)
    if target == 'remove_request_marker':
        original['write_observation']['request'].pop('original_sdk_timed_pause')
        del original['sha256']
        original['sha256'] = sha256(core.dumps(original).encode()).hexdigest()
        path, changed, error = marker, core.dumps(original).encode(), 'CONFIRM_ORIGINAL_PAUSE_OWNER_REQUIRED'
    else:
        paths = {'old_index_bytes': store.index_path, 'proposal_bytes': cache / original['write_observation']['request']['payload_ref'],
                 'gate_bytes': store.gate_path(qid)}
        path = paths[target]
        changed = path.read_bytes() + b'\n'
        error = ('ENGINE_ORPHAN_WRITE_SET_UNPROVEN' if target in ('proposal_bytes', 'gate_bytes')
                 else 'CONFIRM_ORIGINAL_PAUSE_OWNER_REQUIRED')
    raw = path.read_bytes()
    try:
        path.write_bytes(changed)
        before = bytes_under(cache)
        with pytest.raises(SoulRunError, match=error):
            session.recover_interrupted_confirmation()
        assert before == bytes_under(cache) and session.question_id is None and not timers
        assert not (store.public_dir / f'menu.{qid}.txt').exists()
    finally:
        path.write_bytes(raw)
    assert sha256(store.index_path.read_bytes()).hexdigest() == digest
    save(tmp_path, 'selected-tamper-refusal.json', {'target': target, 'sha256': sha256(changed).hexdigest(),
                                                   'native_error': error, 'unmodified_during_refusal': True})
