"""Explicit accepted-output bindings from a trusted host's current operation."""

from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from pathlib import Path
import json
import re

from . import module_completion
from .run_store import _regular_path, _write_guard, os_path, sha256_bytes, strict_loads


_ACTIVE = ContextVar('host_module_inputs', default=None)
_NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_]{0,63}\Z')
_HASH = re.compile(r'[a-f0-9]{64}\Z')
_TYPES = {'object': (dict,), 'array': (list,), 'string': (str,), 'integer': (int,),
          'number': (int, float), 'boolean': (bool,), 'null': (type(None),)}
_MAX_CACHE_BYTES = 4 * 1024 * 1024
_MAX_VALUE_BYTES = 256 * 1024
_MAX_TOTAL_BYTES = 1024 * 1024


class HostInputError(ValueError):
    def __init__(self, code, detail):
        super().__init__(detail)
        self.code = code


def _reject(kind, detail):
    raise HostInputError('HOST_MODULE_INPUTS_' + kind, detail)


def _shape(item, keys):
    return type(item) is dict and set(item) == set(keys)


def _name(value):
    return isinstance(value, str) and _NAME.fullmatch(value)


def _hash(value):
    return type(value) is str and _HASH.fullmatch(value)


def _visit(value):
    return type(value) is int and value > 0


def _text(value):
    return type(value) is str and 0 < len(value) <= 1024


def _absolute(value):
    return _text(value) and Path(value).is_absolute()


def _canonical(value):
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')
    except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
        raise HostInputError('HOST_MODULE_INPUTS_VALUE', 'An accepted input is not strict JSON.') from exc


def _filter(restriction, names):
    if type(restriction) is not dict or set(restriction) not in ({'include'}, {'exclude'}):
        _reject('FILTER', 'Use one explicit include or exclude filter per side.')
    mode, = restriction
    stated = restriction[mode]
    if (type(stated) is not list or any(not _name(name) for name in stated)
            or len(stated) != len(set(stated)) or not set(stated) <= names):
        _reject('FILTER', 'A filter has duplicate, invalid or undeclared input names.')
    return set(stated) if mode == 'include' else names - set(stated)


def valid_pair(caller, callee):
    if type(caller) is not dict or not caller.get("include"):
        return False
    for side in (caller, callee):
        if type(side) is not dict or set(side) not in ({"include"}, {"exclude"}):
            return False
        names, = side.values()
        if (type(names) is not list or len(names) > 16 or not all(_name(k) for k in names)
                or len(set(names)) != len(names)):
            return False
    return True


class HostContext:
    """Validate an in-process host policy carrying pins and selectors, never values."""

    def __init__(self, policy):
        if not _shape(policy, ('engine', 'run', 'entry', 'call', 'views', 'caller_filter', 'callee_filter')):
            _reject('POLICY', 'Require the exact trusted input policy fields.')
        engine, run, entry, call, views = (policy[key] for key in ('engine', 'run', 'entry', 'call', 'views'))
        if not (_shape(engine, ('version', 'sha256', 'transport_sha256')) and _text(engine['version'])
                and _hash(engine['sha256']) and _hash(engine['transport_sha256'])
                and _shape(run, ('cache_dir', 'trace_id', 'started_at')) and _absolute(run['cache_dir'])
                and all(_text(run[key]) for key in ('trace_id', 'started_at'))
                and _shape(entry, ('path', 'sha256')) and _absolute(entry['path']) and _hash(entry['sha256'])):
            _reject('POLICY', 'Require exact local engine, run and entry identities.')
        text_keys = ('parent', 'doc', 'task', 'ns', 'step', 'callee')
        if not (_shape(call, (*text_keys, 'parent_visit', 'callee_visit', 'receiver', 'source_sha256'))
                and all(_text(call[key]) for key in text_keys) and _visit(call['parent_visit'])
                and _visit(call['callee_visit']) and _name(call['receiver']) and _hash(call['source_sha256'])):
            _reject('POLICY', 'Require the exact authored call and child occurrence coordinates.')
        if type(views) is not dict or not 1 <= len(views) <= 16:
            _reject('POLICY', 'Register between one and sixteen named input sources.')
        for name, source in views.items():
            if not (_name(name) and _shape(source, ('node', 'visit', 'sha256', 'type'))
                    and _text(source['node']) and _visit(source['visit']) and _hash(source['sha256'])
                    and type(source['type']) is str and source['type'] in _TYPES):
                _reject('POLICY', 'The input selector must pin one named producer occurrence, digest and JSON type.')
        names = set(views)
        caller = _filter(policy['caller_filter'], names)
        callee = _filter(policy['callee_filter'], names)
        if caller & callee != names:
            _reject('FILTERED', 'An explicitly required input is excluded by a filter.')
        self._policy = deepcopy(policy)


@contextmanager
def activate(context):
    if type(context) is not HostContext:
        raise TypeError('Expected the trusted host input context')
    token = _ACTIVE.set(context)
    try:
        yield
    finally:
        _ACTIVE.reset(token)


def is_active():
    return _ACTIVE.get() is not None


def _verify_run(store, index, program, policy):
    from . import engine_core as ec
    from . import module_inputs
    run, engine = policy['run'], policy['engine']
    lock = _write_guard(store.index_path) if store else None
    if (lock is None or lock.path != store.cache_dir / store.LOCK or not program or index.get('run_state') != 'RUNNING'
            or Path(run['cache_dir']).resolve() != store.cache_dir
            or any(index.get(key) != run[key] for key in ('trace_id', 'started_at'))
            or index.get('engine_version') != engine['version'] or ec.ENGINE_VERSION != engine['version']
            or sha256_bytes(Path(ec.__file__).read_bytes()) != engine['sha256']
            or sha256_bytes(_canonical([sha256_bytes(Path(path).read_bytes()) for path in
                                        (__file__, module_inputs.__file__)])) != engine['transport_sha256']
            or (program.dir / program.entry_file).resolve() != Path(policy['entry']['path']).resolve()
            or program.entry.source_sha256 != policy['entry']['sha256']):
        _reject('SCOPE', 'The current locked run, engine or author entry differs from the host binding.')


def _current_binding(store, index, program, entry, frame, policy):
    from . import engine_core as ec
    _verify_run(store, index, program, policy)

    expected = policy['call']
    binding = (frame or {}).get('call_binding')
    if (not binding or not index.get('call_stack') or index['call_stack'][-1] is not frame
            or entry['kind'] != 'sub' or entry['parent'] != expected['parent']
            or index.get('current') != {'name': expected['callee'], 'visit': expected['callee_visit']}
            or entry['name'] != expected['callee']
            or any(frame.get(key) != expected[key] for key in ('parent', 'parent_visit', 'doc', 'task', 'ns'))
            or any(binding.get(key) != expected[key] for key in ('step', 'receiver', 'source_sha256'))):
        _reject('SCOPE', 'Only the exact active child entry occurrence can receive these inputs.')
    caller = index['nodes'][ec._node_key(frame['parent'], frame['parent_visit'])]
    try:
        module = module_completion._verify_parent(store, index, binding)
    except module_completion.CompletionError as exc:
        raise HostInputError('HOST_MODULE_INPUTS_SCOPE', str(exc)) from exc
    if module['state'] != 'OPEN' or entry['node'] != module['entry_node']:
        _reject('SCOPE', 'The registered child is not the original open module entry.')
    return caller


def _producer(index, program, caller, name):
    """A later successful assignment supersedes all producers of this binding."""
    from . import engine_core as ec
    scope = (caller.get('parent'), caller.get('parent_visit'))
    for occurrence in reversed(index["completed"]):
        node, visit = occurrence["name"], occurrence["visit"]
        state = index["nodes"].get(ec._node_key(node, visit)) or {}
        if (state.get("parent"), state.get("parent_visit")) != scope or state.get("status") == "FAILED":
            continue
        entry = ec._catalog_entry(index, node)
        if not entry or entry["kind"] not in ("business", "sub"):
            continue
        if ec._view_for(program, entry)["reserved"].get("output_mapping") == name:
            if state.get("status") != "COMMITTED" or state.get("visit") != visit:
                _reject("SOURCE", "The current assignment is not a committed output.")
            return entry, visit, state.get("cache_sha256")
    _reject("SOURCE", "No current accepted producer for this input.")


def _read_source(store, index, program, caller, name, selector):
    from . import engine_core as ec
    node, visit, digest = (selector[key] for key in ('node', 'visit', 'sha256'))
    entry, latest, recorded = _producer(index, program, caller, name)
    if (node, visit, digest) != (entry["name"], latest, recorded):
        _reject('SOURCE', 'The selected input is not the current assignment.')
    path = ec._cache_path_for(store, index, entry, visit)
    try:
        if not _regular_path(path) or not path.resolve().is_relative_to(store.cache_dir) or path.stat().st_size > _MAX_CACHE_BYTES:
            _reject('SOURCE', f'The producer cache for {name} is outside the bounded local scope.')
        with open(os_path(path), 'rb') as stream:
            raw = stream.read(_MAX_CACHE_BYTES + 1)
    except OSError as exc:
        raise HostInputError('HOST_MODULE_INPUTS_SOURCE', f'The producer cache for {name} is unavailable.') from exc
    if len(raw) > _MAX_CACHE_BYTES or sha256_bytes(raw) != digest:
        _reject('SOURCE', f'The producer cache digest differs for {name}.')
    try:
        cache = strict_loads(raw.decode('utf-8'))
        last = cache['continuations'][-1] if cache.get('continuations') else cache
        payload, machine = last['payload'], last['machine']
        value = payload['output']
    except (KeyError, TypeError, AttributeError, ValueError, UnicodeError, RecursionError) as exc:
        raise HostInputError('HOST_MODULE_INPUTS_SOURCE', f'The producer cache for {name} is invalid.') from exc
    if (cache.get('node') != node or cache.get('kind') != entry['kind'] or cache.get('visit') != visit
            or payload.get('node') != node or payload.get('status') != 'PASS' or machine.get('assertion_failed')
            or machine.get('trace_id') != index['trace_id'] or machine.get('engine_version') != ec.ENGINE_VERSION):
        _reject('SOURCE', f'The latest native producer evidence differs for {name}.')
    if type(value) not in _TYPES[selector['type']] or len(_canonical(value)) > _MAX_VALUE_BYTES:
        _reject('VALUE', f'The accepted output for {name} differs from the registered JSON shape or size.')
    return value


def _collect(store, index, program, caller, policy):
    result = {name: _read_source(store, index, program, caller, name, selector)
              for name, selector in policy['views'].items()}
    encoded = _canonical(result)
    if len(encoded) > _MAX_TOTAL_BYTES:
        _reject('VALUE', 'The explicit input projection exceeds its total size limit.')
    return result, sha256_bytes(encoded)


def accepted_mapping(store, index, program, caller, name):
    """Resolve an explicit top-level binding by mapping name, not just producer name."""
    if name not in index['context']:
        _reject('SOURCE', 'The requested mapping has not been accepted.')
    value = index['context'][name]
    kind = next((k for k, types in _TYPES.items() if type(value) in types), None)
    if not kind:
        _reject('VALUE', 'Expected a JSON value.')
    entry, visit, digest = _producer(index, program, caller, name)
    selector = dict(node=entry['name'], visit=visit, sha256=digest, type=kind)
    actual = _read_source(store, index, program, caller, name, selector)
    if _canonical(actual) != _canonical(value):
        _reject('SOURCE', 'The current mapping differs from its accepted output.')
    return actual, selector


def filtered_values(store, index, program, caller, view, *, entering):
    """Pass only explicitly named, currently accepted outputs, never ambient context."""
    policy = view["reserved"]["context_filter"]
    module = view.get("module") or {}
    if ("context_filter" in view["unsupported_reserved"] or not module.get("bound_call")
            or module["doc"] != program.entry_file or view["task"] != "main" or caller.get("parent")):
        _reject("SCOPE", "Expected a filtered top-level call with a local bound entry.")
    target = program.entry.functions[module["entry_node"]]["context_filter"]
    if not valid_pair(policy, target) or is_active():
        _reject("CONFLICT", "Do not combine a filtered call with another input authority.")
    names = [k for k in policy["include"] if k in index["context"]]
    if entering:
        names = [k for k in names if k in target.get("include", names) and k not in target.get("exclude", ())]
    if not names:
        _reject("FILTERED", "No explicit accepted input reaches this call.")
    values, selectors = {}, {}
    for name in names:
        values[name], selectors[name] = accepted_mapping(store, index, program, caller, name)
    raw = _canonical(values)
    if len(raw) > _MAX_TOTAL_BYTES:
        _reject("VALUE", "The explicit input projection exceeds its total size limit.")
    return values, selectors, sha256_bytes(raw)


def filtered_entry(store, index, program, entry, frame, view):
    from . import engine_core as ec
    binding = (frame or {}).get("call_binding")
    if not binding or index["call_stack"] != [frame] or entry["kind"] != "sub":
        _reject("SCOPE", "A filtered child requires its original bound call.")
    parent = ec._catalog_entry(index, frame["parent"])
    caller = index["nodes"][ec._node_key(frame["parent"], frame["parent_visit"])]
    source = ec._view_for(program, parent) if parent else None
    target = (source or {}).get("module") or {}
    try:
        opened = module_completion._verify_parent(store, index, binding)
    except module_completion.CompletionError as exc:
        raise HostInputError("HOST_MODULE_INPUTS_SCOPE", str(exc)) from exc
    if (not source or "context_filter" not in source["reserved"] or opened["state"] != "OPEN"
            or view["node"] != target.get("entry_node") or opened["entry_node"] != view["node"]
            or any(frame.get(k) != target.get(k) for k in ("doc", "task", "ns"))
            or target.get("bound_call") is None
            or any(binding.get(k) != v for k, v in target["bound_call"].items())):
        _reject("SCOPE", "Only the original open filtered entry may consume these inputs.")
    values, producers, digest = filtered_values(store, index, program, caller, source, entering=True)
    return values, dict(node=frame["parent"], visit=frame["parent_visit"], file=source["file"],
                        task=source["task"], target=dict(doc=frame["doc"], task=frame["task"]),
                        sha256=digest, producers=producers,
                        rule="Filtered accepted output mappings for this call only; never use parent history.")


def preflight(store, index, program, *, agent_ticket=None):
    """Prove the current or immediately opening child and all sources before native state writes."""
    from . import engine_core as ec, module_inputs, module_order, program_loader
    policy = _ACTIVE.get()._policy
    _verify_run(store, index, program, policy)
    wanted = policy['call']
    current = index['current']
    entry = ec._catalog_entry(index, current['name'])
    if entry is None or entry['kind'] not in ('business', 'sub'):
        _reject('SCOPE', 'An explicit host input serve requires the original parent or its child entry.')
    if current == {'name': wanted['parent'], 'visit': wanted['parent_visit']}:
        caller = index['nodes'].get(ec._node_key(entry['name'], current['visit'])) or {}
        view = ec._view_for(program, entry)
        target = view.get('module') or {}
        authored = target.get('bound_call') or {}
        if (agent_ticket or caller.get('module') or not authored or module_order.pending(index, entry, current['visit'],
                    module_order.boundary(program, entry, view))
                or any(target.get(key) != wanted[key] for key in ('doc', 'task', 'ns'))
                or any(authored.get(key) != wanted[key] for key in ('step', 'receiver', 'source_sha256'))):
            _reject('SCOPE', 'The expected parent is not ready to open the original bound subgraph.')
        planned = program_loader.sub_entry(entry['name'], entry['depth'] + 1, target['doc'], target['task'],
                                           target['ns'], target['entry_node'], entry['ordinal'] + 1)
        prior = [row['visit'] for row in index['completed'] if row['name'] == planned['name']]
        if planned['name'] != wanted['callee'] or wanted['callee_visit'] != max(prior, default=0) + 1:
            _reject('SCOPE', 'The next child entry is not the exact registered occurrence.')
    else:
        frame = ec._frame_of(index, entry)
        caller = _current_binding(store, index, program, entry, frame, policy)
        view = ec._view_for(program, ec._catalog_entry(index, wanted['parent']))
    if 'context_filter' in view['reserved']:
        _reject('CONFLICT', 'An authored projection cannot be replaced by a host input policy.')
    if module_inputs.values(view) is not None:
        _reject('CONFLICT', 'Authored literals and host-selected objects cannot claim the same input authority.')
    _collect(store, index, program, caller, policy)


def project(store, index, program, entry, frame):
    active = _ACTIVE.get()
    if active is None:
        return None
    policy = active._policy
    caller = _current_binding(store, index, program, entry, frame, policy)
    result, digest = _collect(store, index, program, caller, policy)
    return result, {'source': 'trusted_host_explicit_bindings', 'call': deepcopy(policy['call']),
                    'inputs_sha256': digest, 'producers': deepcopy(policy['views'])}
