"""Private fresh ordinary-child launch of one verified structured host input."""

from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
import json
from pathlib import Path
import re

from .run_store import _regular_path, dumps, sha256_bytes


_FRESH_ITEM = ContextVar("isolated_map_fresh_item",default=None)
_HASH = re.compile('[a-f0-9]{64}')
ENABLED_ASSERTION = "sys.assert('current_item.enabled == true')"
_MAX_EXPRESSION_NUMBER = 2**53 - 1


def canonical(value):
    return json.dumps(value,ensure_ascii=False,allow_nan=False,sort_keys=True,separators=(',',':')).encode()


def _fail(code,detail):
    from .engine_core import EngineError
    raise EngineError(code,detail,field='current_item')


@contextmanager
def permit_verified_item(*, cache_root, session_id, author, author_sha256, origin, item):
    """Only the private original host launch can supply a verified structured item."""
    fields = {'parent_trace','parent_node','parent_visit','position','producer_sha256',
              'producer_ledger_sha256','collection_sha256','item_sha256','item_type','claim_sha256'}
    if (_FRESH_ITEM.get() is not None or type(item) is not dict or type(origin) is not dict or set(origin)!=fields
            or origin['item_type']!='object' or origin['item_sha256']!=sha256_bytes(canonical(item))
            or type(origin['position']) is not int or origin['position']!=0
            or origin['parent_node']!='Batch' or type(origin['parent_visit']) is not int or origin['parent_visit']!=1
            or not isinstance(session_id,str) or not session_id
            or any(type(value) is not str or not _HASH.fullmatch(value) for value in
               (author_sha256,*(origin[name] for name in ('producer_sha256','producer_ledger_sha256','collection_sha256','item_sha256','claim_sha256'))))):
        _fail('MAP_ITEM_LAUNCH_INVALID','A verified structured initial item is required.')
    value = dict(cache_root=Path(cache_root).resolve(),session_id=session_id,author=Path(author).resolve(),
                 author_sha256=author_sha256,origin=deepcopy(origin),item=deepcopy(item),issued=False)
    token = _FRESH_ITEM.set(value)
    try:
        yield
    finally:
        _FRESH_ITEM.reset(token)


def initial_record(store,index,program_bindings):
    launch = _FRESH_ITEM.get()
    if launch is None:
        return None
    source = launch['author']
    if (launch['issued'] or store.cache_dir.parent!=launch['cache_root'] or index['session_id']!=launch['session_id']
            or str(source) not in program_bindings or not _regular_path(source)
            or sha256_bytes(source.read_bytes())!=launch['author_sha256']):
        _fail('MAP_ITEM_LAUNCH_SCOPE_INVALID','Fresh structured input is bound to the original selected local program.')
    launch['issued'] = True
    record = dict(schema_version=1,trace_id=index['trace_id'],session_id=index['session_id'],
                  child_build=index['engine_build_sha256'],author_path=source.as_posix(),
                  author_sha256=launch['author_sha256'],name='current_item',node='Work',visit=1,
                  origin=launch['origin'],value=launch['item'])
    index['map_item_launch_sha256'] = sha256_bytes(dumps(record).encode())
    return record


def for_work(index,run_input,program,entry,visit):
    record = run_input.get('map_item_launch')
    pin = index.get('map_item_launch_sha256')
    if record is None and pin is None:
        return None
    if (type(record) is not dict or pin!=sha256_bytes(dumps(record).encode())
            or any(record.get(name)!=index.get(name) for name in ('trace_id','session_id'))
            or record.get('child_build')!=index['engine_build_sha256'] or record.get('name')!='current_item'
            or type(record.get('value')) is not dict or record.get('origin',{}).get('item_sha256')!=sha256_bytes(canonical(record['value']))):
        _fail('MAP_ITEM_LAUNCH_EVIDENCE_CHANGED','The original structured item launch binding changed.')
    if entry['name']!=record['node'] or visit!=record['visit']:
        return None
    if (not program or entry['kind']!='business' or entry.get('task')!='main' or index['call_stack']
            or program.aisp_entry is not None or program.loading_mode!='normal'
            or program.execution_loading_mode!='normal' or program.entry.system['protocol']!='AISOP V1.0.0'
            or (program.dir/program.entry_file).resolve()!=Path(record['author_path']).resolve()
            or program.entry.source_sha256!=record['author_sha256']):
        _fail('MAP_ITEM_LAUNCH_SCOPE_INVALID','This business occurrence differs from the original structured launch.')
    return record


def evaluate_enabled_assertion(record):
    """Evaluate the fixed expression using only a verified original JSON object."""
    item = record["value"]
    if "enabled" not in item:
        from .engine_core import EngineError
        raise EngineError("ASSERTION_RESULT_MISMATCH",
                          "AISOP_E_EXPR_UNDEFINED: the original map item has no enabled member.",
                          field="evidence.sys_assert_results")
    value = item["enabled"]
    if type(value) in (int, float) and not -_MAX_EXPRESSION_NUMBER <= value <= _MAX_EXPRESSION_NUMBER:
        from .engine_core import EngineError
        raise EngineError("ASSERTION_RESULT_MISMATCH",
                          "AISOP_E_EXPR_RANGE: the original enabled member exceeds the expression number range.",
                          field="evidence.sys_assert_results")
    return value is True


def witness(record):
    return dict(name=record['name'],origin=deepcopy(record['origin']),author_sha256=record['author_sha256'])
