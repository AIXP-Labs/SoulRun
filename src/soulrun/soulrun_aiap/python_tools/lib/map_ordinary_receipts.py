"""Original isolated ordinary child receipts used for one native parent transition."""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict,dataclass
import hmac
import json
from pathlib import Path
import secrets

from . import map_first_dispatch as first, tool_faults
from .run_store import _regular_path, dumps, sha256_bytes, strict_loads


_ORIGINAL_OWNER = ContextVar("original_ordinary_map_owner", default=None)
_PARENT_STEP = 'Run the registered ordinary local iterator on this original item.'


@dataclass(frozen=True)
class _Owner:
    cache: Path
    consumer: object
    registration: str
    child_build: str
    child_author: str
    key: bytes


def _require(ok, code):
    if not ok:
        raise first.FirstDispatchError(code)


@contextmanager
def permit_original_owner(store, consumer, *, registration, child_build, child_author):
    """An explicit private local holder, separate from any serialized proof."""
    _require(_ORIGINAL_OWNER.get() is None and all(type(v) is str and first._DIGEST.fullmatch(v)
             for v in (registration,child_build,child_author)),'MAP_ORDINARY_OWNER_REQUIRED')
    owner = _Owner(store.cache_dir,consumer,registration,child_build,child_author,secrets.token_bytes(32))
    token = _ORIGINAL_OWNER.set(owner)
    try:
        with store.lock():
            _parent(store,store.read_index(),consumer)
        yield
    finally:
        _ORIGINAL_OWNER.reset(token)


def _owner(store,consumer):
    owner = _ORIGINAL_OWNER.get()
    _require(owner is not None and owner.cache==store.cache_dir and owner.consumer==consumer,
             'MAP_ORDINARY_OWNER_REQUIRED')
    return owner


def _parent(store,index,consumer):
    owner = _owner(store,consumer)
    program,accepted,observed,activation = first._inspect_locked(store,index,consumer)
    values = strict_loads(accepted.value_json.decode())
    _require(program.entry.functions[observed.iterator]=={'step1':_PARENT_STEP}
             and observed.item_error_policy=='fail' and accepted.item_count==2
             and all(type(value) is int and value in (2,3) for value in values),
             'MAP_ORDINARY_PARENT_UNAVAILABLE')
    identity = dict(parent_trace=consumer.trace_id,parent_node=consumer.node,parent_visit=consumer.visit,
                    parent_build=index['engine_build_sha256'],parent_source_sha256=program.entry.source_sha256,
                    producer_cache_sha256=accepted.producer.cache_sha256,producer_ledger_sha256=accepted.ledger_entry_hash,
                    collection_sha256=accepted.collection_sha256,activation_sha256=activation)
    return owner,identity,values


def _paths(store,consumer,position):
    stem = f'_ordinary_link.{first._key(consumer)}.p{position}'
    return tuple(store.cache_dir/f'{stem}.{label}.json' for label in ('claim','result'))


def _pair_path(store,consumer):
    return store.cache_dir / f'_ordinary_pair.{first._key(consumer)}.json'


def _raw(cache,path):
    try:
        _require(path.is_relative_to(cache) and _regular_path(path) and path.resolve()==path
                 and path.stat().st_size<=524288,'MAP_ORDINARY_ARCHIVE_UNAVAILABLE')
        with path.open('rb') as stream:
            raw = stream.read(524289)
    except OSError as exc:
        raise first.FirstDispatchError('MAP_ORDINARY_ARCHIVE_UNAVAILABLE') from exc
    _require(len(raw)<=524288,'MAP_ORDINARY_ARCHIVE_UNAVAILABLE')
    return raw


def _json(raw):
    record = strict_loads(raw.decode('utf-8'))
    _require(type(record) is dict,'MAP_ORDINARY_ARCHIVE_UNAVAILABLE')
    return record


def _slot(store,consumer,owner,identity,position,item,pin,prior):
    claim_path,result_path = _paths(store,consumer,position)
    claim_raw,result_raw = first._receipt_bytes(claim_path),first._receipt_bytes(result_path)
    claim,result = _json(claim_raw),_json(result_raw)
    _require(sha256_bytes(result_raw)==pin and result['claim_sha256']==sha256_bytes(claim_raw)
             and result['position']==position and result['runner_exit']==0
             and all(claim.get(key)==val for key,val in identity.items())
             and type(claim['position']) is int and claim['position']==position
             and type(claim['item']) is int and claim['item']==item
             and claim['item_sha256']==sha256_bytes(dumps(item).encode())
             and claim['prior_terminal_sha256']==prior and claim['register_sha256']==owner.registration
             and claim['child_build']==owner.child_build and claim['author_sha256']==owner.child_author,
             'MAP_ORDINARY_TERMINAL_ORIGIN_MISMATCH')
    base = store.cache_dir/'_ordinary_native/children'
    launch = base/f'launch-position-{position}'
    child = base/f'position-{position}'
    native = child/'cache/.execution_cache/1'
    work = child/'cli/02-Work'
    files = {
        'request':launch/'request.raw','runner_stdout':launch/'stdout.raw',
        'runner_exit':launch/'process.exit','runner_pid':launch/'process.pid',
        'author':child/'agent/aiap/iterator_aiap/main.aisop.json',
        'intent_input':native/'_run_input.json','index':native/'_index.json','ledger':native/'_evidence.json',
        'node':native/'iterator.Work.json',
        'proposal':work/'proposal.raw','cli_stdout':work/'stdout.raw','cli_exit':work/'process.exit',
        'cli_pid':work/'process.pid','final_exit':child/'cli/05-Engine.final-answer/process.exit',
    }
    evidence = {key:_raw(store.cache_dir,path) for key,path in files.items()}
    report,index,node = (_json(evidence[key]) for key in ('runner_stdout','index','node'))
    original = _json(evidence['proposal'])
    original_request_path = native/'_fault_payload'/f"sha256-{sha256_bytes(evidence['proposal'])}.json"
    original_request = _raw(store.cache_dir,original_request_path)
    input_data = _json(evidence['intent_input'])
    work_ack = _json(evidence['cli_stdout'])
    cell = result['value']
    value = node['payload']['output']
    mark = node['machine']['typed_mapped_output']
    node_sha = sha256_bytes(evidence['node'])
    from . import engine_core
    child_ledger = strict_loads(evidence['ledger'].decode())
    work_rows = [r for r in child_ledger if r.get('node')=='Work' and r['kind']=='commit']
    _require(evidence['request']==claim_raw and report==result['report']
             and sha256_bytes(evidence['runner_stdout'])==result['runner_stdout_sha256']
             and report['request_sha256']==sha256_bytes(claim_raw) and report['nonce']==claim['nonce']
             and report['runner_pid']==int(evidence['runner_pid'])
             and report['work_cli_pid']==int(evidence['cli_pid'])!=report['runner_pid']
             and report['work_cli_exit']==int(evidence['cli_exit'])==int(evidence['runner_exit'])==int(evidence['final_exit'])==0
             and report['final_cli_exit']==0 and report['author_sha256']==sha256_bytes(evidence['author'])==owner.child_author
             and report['child_build']==index['engine_build_sha256']==owner.child_build
             and report['child_trace']==index['trace_id']!=consumer.trace_id
             and report['child_session']==index['session_id']==f"native-child-847-{claim['nonce']}"
             and report['input_sha256']==sha256_bytes(evidence['intent_input'])
             and input_data['user_message']==('Read the sealed local iteration input. '
                f"Parent {consumer.trace_id}, node {consumer.node}, visit {consumer.visit}, "
                f"position {position}, current_item {item}, launch {claim['nonce']}.")
             and report['final_index_sha256']==sha256_bytes(evidence['index']) and index['run_state']=='COMPLETED'
             and not engine_core.ledger_errors(child_ledger) and child_ledger[-1]['kind']=='final'
             and len(work_rows)==1 and work_rows[0]['cache_sha256']==index['nodes']['Work']['cache_sha256']==node_sha,
             'MAP_ORDINARY_ARCHIVE_BINDING_MISMATCH')
    _require(work_ack['status']=='COMMITTED' and work_ack['cache_sha256']==node_sha
             and report['original_work_stdout_sha256']==sha256_bytes(evidence['cli_stdout'])
             and report['original_work_proposal_sha256']==sha256_bytes(evidence['proposal'])
             and original_request==evidence['proposal'] and original['status']==node['payload']['status']=='PASS'
             and original['output']==value and type(original['output']) is type(value)
             and value==(None if item==2 else [item,None]) and mark['source_sha256']==owner.child_author
             and mark['value_sha256']==sha256_bytes(dumps(value).encode())
             and cell=={'status':'value','value':value},'MAP_ORDINARY_NATIVE_VALUE_MISMATCH')
    return dict(position=position,claim_sha256=sha256_bytes(claim_raw),terminal_sha256=pin,
                child_trace=report['child_trace'],cell=cell,archive={k:sha256_bytes(v) for k,v in evidence.items()})


def _pair(store,index,consumer,pins):
    _require(type(pins) in (tuple,list) and len(pins)==2 and pins[0]!=pins[1]
             and all(type(pin) is str and first._DIGEST.fullmatch(pin) for pin in pins),
             'MAP_ORDINARY_TERMINALS_REQUIRED')
    owner,identity,values = _parent(store,index,consumer)
    members = [_slot(store,consumer,owner,identity,i,values[i],pins[i],pins[i-1] if i else None)
               for i in range(2)]
    _require(members[0]['child_trace']!=members[1]['child_trace'],'MAP_ORDINARY_TWICE_SAME_CHILD')
    pair = dict(schema_version=1,owner_scope=store.cache_dir.as_posix(),registration_sha256=owner.registration,
                identity=identity,members=members)
    return dict(pair=pair,owner_hmac=hmac.digest(owner.key,dumps(pair).encode(),'sha256').hex())


def seal_pair(store,consumer,pins):
    """Create the one absolute private proof after the original host witnessed both results."""
    with store.lock():
        index = store.read_index()
        tool_faults.require_clear(store.cache_dir,index)
        evidence = _pair(store,index,consumer,pins)
        return first._write_exclusive(_pair_path(store,consumer),evidence)


def settlement_locked(store,index,consumer,pair_pin):
    _owner(store,consumer)
    _require(type(pair_pin) is str and first._DIGEST.fullmatch(pair_pin),'MAP_ORDINARY_PAIR_PIN_REQUIRED')
    path = _pair_path(store,consumer)
    raw = _raw(store.cache_dir,path)
    _require(sha256_bytes(raw)==pair_pin,'MAP_ORDINARY_PAIR_CHANGED')
    retained = _json(raw)
    original = retained['pair']
    pins = [item['terminal_sha256'] for item in original['members']]
    _require(raw==dumps(_pair(store,index,consumer,pins)).encode(),'MAP_ORDINARY_PAIR_AUTHORITY_CHANGED')
    members = original['members']
    identity = original['identity']
    return dict(schema_version=1,consumer=asdict(consumer),activation_sha256=identity['activation_sha256'],
                collection_sha256=identity['collection_sha256'],item_count=2,claim_sha256=members[0]['claim_sha256'],
                receipt_sha256=pins[0],passed=True,terminal_positions=[0,1],item_outcomes=[True,True],
                item_error_policy='fail',private_cells=[slot['cell'] for slot in members],
                second_claim_sha256=members[1]['claim_sha256'],second_receipt_sha256=pins[1],
                ordinary_pair_sha256=pair_pin)


def settle(store,consumer,pair_pin,*,parent_receipt_sha256):
    with store.lock():
        index = store.read_index()
        tool_faults.require_clear(store.cache_dir,index)
        proof = settlement_locked(store,index,consumer,pair_pin)
        return first._commit_settlement_locked(store,index,consumer,proof,parent_receipt_sha256)
