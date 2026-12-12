"""True node-mode root inline first-use faults, with normal and owned Agent controls."""
from hashlib import sha256
import json
from pathlib import Path

import pytest

from conftest import write_json
from helpers import HOST, QUESTION, route_payload
from soulrun import host
from test_external_document_metadata import _failed_cache, _plan, _program, _route
from test_external_target_agent import fixture as agent_fixture, start as agent_start


def write_run(tmp_path, name, row):
    with (tmp_path / name).open('x', encoding='utf-8') as out:
        json.dump(row, out, ensure_ascii=False, indent=2)


def route_with_host(soulrun, folder, tmp_path, agent_available):
    if not agent_available:
        return _route(soulrun, folder, tmp_path)
    context = soulrun(user_message=QUESTION, aiap=folder, session_id='844-inline-ownership',
                      soulrun_cache_dir=tmp_path / 'cache', channel='cli', **(HOST | {'host_tools': {'agent': True}}))
    core = host.engine('lib.engine_core')
    store = core.RunStore(Path(context.cache_dir))
    served = core.serve(store.cache_dir)
    assert served['node']['name'] == 'Router.match'
    assert core.commit(store.cache_dir, 'Router.match', json.dumps(route_payload(served, 'demo_aiap')))['status'] == 'COMMITTED'
    return core, store


def fixture(soulrun, agent, tmp_path, *, handler='typed', available=True, child_mode=None, reached=True, shape='external'):
    folder = agent / 'aiap/demo_aiap'
    doc = _program('Call', call=True)
    doc[0]['content']['loading_mode'] = 'node' if shape != 'root-invalid' else None
    user = doc[1]['content']
    user['aisop']['main']['Call'].pop('error')
    user['functions']['Call'].pop('on_error')
    if handler == 'typed':
        user['functions']['Call']['on_error'] = {'module_metadata_invalid': 'Handled'}
    if handler == 'default':
        user['functions']['Call']['on_error'] = {'default': 'Handled'}
    if handler == 'edge':
        user['aisop']['main']['Call']['error'] = 'Handled'
    if not reached:
        user['aisop']['main']['Work'] = {'next': ['End']}
        user['functions']['Work'] = {'step1': 'Record the independent local path.'}
    write_json(folder / 'main.aisop.json', doc)
    child = _program('Outside')
    child[0]['content']['loading_mode'] = child_mode
    target = folder / 'child.aisop.json'
    write_json(target, child)
    core, store = route_with_host(soulrun, folder, tmp_path, available)
    if shape != 'root-invalid':
        assert store.read_index()['run_state'] == 'RUNNING'
        _plan(core, store, 'Call' if reached else 'Work')
        assert store.read_index()['program']['execution_loading_mode'] == ('node' if available else 'normal')
    return core, store, folder / 'main.aisop.json', target


def assert_failure(core, store, root, target, *, inline=True, has_handler=True):
    state = store.read_index()
    assert not state['call_stack'] and not list(store.cache_dir.glob('_Call')) and not state['context']
    assert not any('/child.' in entry['name'] for entry in state['catalog'])
    expected = 'Handled' if has_handler else 'Call'
    assert state['current']['name'] == expected
    assert state['run_state'] == ('RUNNING' if has_handler else 'FAILED')
    path = _failed_cache(store, state)
    row = store.read_json(path)
    assert row['payload']['status'] == 'FAIL' and row['payload']['error_type'] == 'module_metadata_invalid'
    assert row['payload']['output'] == {} and row['payload']['steps']['done'] == [] and not row['payload'].get('vars')
    failure = row['machine']['module_load_failure']
    assert failure['diagnostic'] == 'LOADING_MODE_TYPE_INVALID'
    assert failure['source_sha256'] == sha256(target.read_bytes()).hexdigest()
    assert (failure['document'], failure['caller_document'], failure['caller_node'], failure['caller_visit'], failure['caller_step']) == (
        target.name, root.name, 'Call', 1, 'step1')
    assert 'original_agent' not in failure
    if inline:
        assert failure['original_inline'] == {'execution_loading_mode': 'node', 'effective_mode': 'inline', 'node': 'Call', 'visit': 1,
                                              'program_sha256': sha256(root.read_bytes()).hexdigest(),
                                              'engine_build_sha256': state['engine_build_sha256']}
        assert (row['machine'].get('dispatch') or {}).get('ticket') is None
    else:
        assert 'original_inline' not in failure
    history = core._read_ledger(store)
    assert not core.ledger_errors(history)
    event, = [e for e in history if e['node'] == 'Call' and e['kind'] == 'commit']
    assert event['status'] == 'FAIL' and event['cache_sha256'] == sha256(path.read_bytes()).hexdigest()
    return {'index': state, 'receipt': row, 'event': event}


@pytest.mark.parametrize('handler', ['typed', 'default', 'edge', 'none'])
def test_effective_node_inline_uses_caller_routes(soulrun, agent, tmp_path, handler):
    core, store, root, target = fixture(soulrun, agent, tmp_path, handler=handler)
    assert not _failed_cache(store, store.read_index()).exists()
    reply = core.serve(store.cache_dir)
    facts = assert_failure(core, store, root, target, has_handler=handler != 'none')
    write_run(tmp_path, '844-result.json', facts | {'handler': handler, 'served': reply})


def test_control_no_agent_falls_back_to_normal(soulrun, agent, tmp_path):
    core, store, root, target = fixture(soulrun, agent, tmp_path, available=False)
    assert core.serve(store.cache_dir)['node']['name'] == 'Handled'
    write_run(tmp_path, '844-result.json', assert_failure(core, store, root, target, inline=False))


def test_control_unreached_immutable_child_never_enters(soulrun, agent, tmp_path):
    core, store, _, target = fixture(soulrun, agent, tmp_path, reached=False)
    original = target.read_bytes()
    reply = core.serve(store.cache_dir)
    state = store.read_index()
    assert reply['node']['name'] == 'Work' and not state['call_stack']
    assert 'Call' not in state['nodes'] and not list(store.cache_dir.glob('_Call')) and target.read_bytes() == original
    write_run(tmp_path, '844-result.json', {'index': state, 'target_sha256': sha256(original).hexdigest()})


def test_control_valid_child_enters_and_has_no_failure_receipt(soulrun, agent, tmp_path):
    core, store, _, _ = fixture(soulrun, agent, tmp_path, child_mode='normal')
    reply = core.serve(store.cache_dir)
    state = store.read_index()
    assert reply['node']['name'] == 'Call/child.Outside' and state['call_stack'][-1]['doc'] == 'child.aisop.json'
    assert not _failed_cache(store, state).exists()
    write_run(tmp_path, '844-result.json', {'index': state, 'served': reply})


def test_control_program_root_metadata_still_fails_before_entry(soulrun, agent, tmp_path):
    core, store, _, _ = fixture(soulrun, agent, tmp_path, shape='root-invalid')
    state = store.read_index()
    assert state['run_state'] == 'FAILED' and state['current']['name'] == 'Router.match'
    assert 'Call' not in state['nodes'] and not state['call_stack'] and not state['context']
    assert not _failed_cache(store, state).exists()
    write_run(tmp_path, '844-result.json', {'index': state})


def test_missing_existing_binding_cannot_commit_failure_or_hidden_work(soulrun, agent, tmp_path):
    core, store, root, _ = fixture(soulrun, agent, tmp_path)
    input_path = store.cache_dir / '_run_input.json'
    original = input_path.read_bytes()
    request = json.loads(original)
    request['program_binding_policy'] = False
    request.pop('program_bindings')
    input_path.write_text(json.dumps(request), encoding='utf-8')
    index = store.index_path.read_bytes()
    try:
        with pytest.raises(core.EngineError, match='MODULE_METADATA_ROUTE_UNAVAILABLE'):
            core.serve(store.cache_dir)
        assert index == store.index_path.read_bytes() and not _failed_cache(store, store.read_index()).exists()
        assert not list(store.cache_dir.glob('_Call'))
    finally:
        input_path.write_bytes(original)
    write_run(tmp_path, '844-result.json', {'binding_unavailable': True, 'old_index_unchanged': True, 'root': root.name})


def test_changed_routed_mode_cannot_launder_the_original_node_owner(soulrun, agent, tmp_path):
    core, store, _, _ = fixture(soulrun, agent, tmp_path)
    input_path = store.cache_dir / '_run_input.json'
    original = input_path.read_bytes()
    request = json.loads(original)
    request['routed']['execution_loading_mode'] = 'normal'
    input_path.write_text(json.dumps(request), encoding='utf-8')
    index = store.index_path.read_bytes()
    try:
        with pytest.raises(core.EngineError, match='MODULE_METADATA_ROUTE_UNAVAILABLE'):
            core.serve(store.cache_dir)
        assert store.index_path.read_bytes() == index and not _failed_cache(store, store.read_index()).exists()
        assert not list(store.cache_dir.glob('_Call'))
    finally:
        input_path.write_bytes(original)
    write_run(tmp_path, '844-result.json', {'routed_mode_mismatch': True, 'old_index_unchanged': True})


def test_wrong_ticket_and_hidden_commit_are_refused(soulrun, agent, tmp_path):
    core, store, root, target = fixture(soulrun, agent, tmp_path)
    original = store.index_path.read_bytes()
    with pytest.raises(core.EngineError, match='DISPATCH_TICKET_INVALID'):
        core.serve(store.cache_dir, agent_ticket='unbound-844')
    assert original == store.index_path.read_bytes()
    payload = core._payload_skeleton('Call', [])[0]
    payload.update(output='Forged hidden success', user_summary='Replaced the native loader.')
    payload['user_message'] = {'has': False, 'items': [], 'not_applicable': [], 'none_reason': 'An isolated test.'}
    payload['steps']['done'] = ['step1']
    refused = core.commit(store.cache_dir, 'Call', json.dumps(payload))
    assert refused['errors'][0]['code'] == 'MODULE_METADATA_EVIDENCE_REQUIRED'
    assert not _failed_cache(store, store.read_index()).exists() and original == store.index_path.read_bytes()
    assert core.serve(store.cache_dir)['node']['name'] == 'Handled'
    write_run(tmp_path, '844-result.json', assert_failure(core, store, root, target) | {'refused': refused})


def test_agent_ticket_path_keeps_its_authentic_process_owner(soulrun, agent, tmp_path):
    core, store, ticket, bootstrap = agent_fixture(soulrun, agent, tmp_path)
    original = store.index_path.read_bytes()
    with pytest.raises(core.EngineError, match='DISPATCH_TICKET_INVALID'):
        core.serve(store.cache_dir, agent_ticket='unbound-844')
    assert store.index_path.read_bytes() == original
    start = agent_start(core, store, ticket, bootstrap)
    agent_view = core.serve(store.cache_dir, agent_ticket=ticket)
    assert agent_view['dispatch']['closed']
    state = store.read_index()
    failure = store.read_json(_failed_cache(store, state))['machine']['module_load_failure']
    assert failure['original_agent']['ticket'] == ticket
    assert failure['original_agent']['start_sha256'] == sha256(start.read_bytes()).hexdigest()
    assert 'original_inline' not in failure
    write_run(tmp_path, '844-result.json', {'index': state, 'failure': failure, 'served': agent_view})


def test_native_forward_requires_same_inline_proof_and_original_cache(soulrun, agent, tmp_path, monkeypatch):
    core, store, root, target = fixture(soulrun, agent, tmp_path)
    before = store.index_path.read_bytes()
    write_index = core._write_index

    def cut(active, state):
        if active.cache_dir == store.cache_dir and (state['nodes'].get('Call') or {}).get('status') == 'FAILED':
            raise OSError('interrupted at original caller index')
        return write_index(active, state)

    with monkeypatch.context() as patch:
        patch.setattr(core, '_write_index', cut)
        with pytest.raises(OSError, match='original caller index'):
            core.serve(store.cache_dir)
    assert store.index_path.read_bytes() == before
    index = store.read_index()
    partial = host.engine('lib.partial_commit')
    row = partial.original_intent(store, index)
    proof = partial.proof(store.cache_dir, index, row)
    assert proof and proof['last']['machine']['module_load_failure']['original_inline']['effective_mode'] == 'inline'
    path = proof['path']
    raw = path.read_bytes()
    try:
        data = json.loads(raw)
        data['machine']['module_load_failure']['original_inline']['visit'] = 2
        path.write_text(json.dumps(data), encoding='utf-8')
        assert partial.proof(store.cache_dir, index, row) is None
        assert store.index_path.read_bytes() == before
    finally:
        path.write_bytes(raw)
    assert partial.proof(store.cache_dir, index, row)
    monkeypatch.setenv('SOULBOT_RESUME_INTERRUPTED_RUNS', '1')
    assert core.serve(store.cache_dir)['node']['name'] == 'Handled'
    assert path.read_bytes() == raw
    write_run(tmp_path, '844-result.json', assert_failure(core, store, root, target) | {'native_intent': row})
