"""Target program loading for the v7 engine: directory -> executable model, load checks, catalog.

Rules (04 series doc 02): R-01 structure, R-05 load checks (min_protocol_version, archived, T4
permissions, trust normalisation), R-06/I-07 skipped reference files, R-14 unsupported reserved
keys, R-16 delegate depth and cycles, I-02 candidate successors, I-03 gate sources, I-11 AISP
defaults, I-13 entry file detection, I-14 soft structure problems. The conformance tool's program
mode is a thin wrapper over analyze(). Own implementation; nothing copied from v6.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path

from . import aiap_md, aisp_entry as native_aisp, aisop_parse, program_binding

SUPPORTED_PROTOCOL = "AIAP V1.0.0"
E3_AIAP_PROTOCOL = "AIAP V1.1.0"
# AIAP §17.3: the default recursion limit of 3 applies to CROSS-PROGRAM invocations (one AIAP package running
# another, Pattern D/F, deferred to P7). Module sub-graphs inside one program are unlimited (doc 05 §0/§4.2).
MAX_RECURSION_DEPTH = 3
ENTRY_CANDIDATES = ("main.aisop.json", "aisp.aisop.json")
SOFT_STRUCTURE_PROBLEMS = {"LOADING_MODE_INVALID", "SYSTEM_MISSING_FLOW_FORMAT"}
DEFAULT_TRUST_LEVEL = 3
ENGINE_NODES = ("Router.match", "Router.cache-setup", "Engine.execute-report", "Engine.final-answer",
                "Router.report", "Router.summary", "final")   # alpha.85: the two new names; the earlier identities stay engine nodes


def execution_loading_mode(declared: str | None) -> str:
    """Lite keeps its identity; it currently borrows normal's complete executor."""
    return "node" if declared == "node" else "normal"


class ProgramError(ValueError):
    def __init__(self, code: str, detail: str):
        super().__init__(f"{code}: {detail}")
        self.code, self.detail = code, detail


def _validate_security_metadata(fields):
    def reject(field):
        raise ProgramError("PROGRAM_INVALID", f"AIAP.md: invalid {field}")

    for name in ("permissions", "runtime"):
        if name in fields and not isinstance(fields[name], dict):
            reject(name)

    trust = fields.get("trust_level")
    if "trust_level" in fields and aiap_md.normalize_trust_level(trust) is None:
        reject("trust_level")

    permissions = fields.get("permissions", {})
    for name in ("shell", "network", "code_execution", "file_system"):
        if name not in permissions:
            continue
        value = permissions[name]
        # The legacy scalar boolean remains a supported declaration on these doors.
        if name != "file_system" and type(value) is bool:
            continue
        if not isinstance(value, dict):
            reject(f"permissions.{name}")
        if "allowed" in value and type(value["allowed"]) is not bool:
            reject(f"permissions.{name}.allowed")
        if name == "file_system" and "operations" in value:
            ops = value["operations"]
            if not isinstance(ops, list) or any(not isinstance(item, str) for item in ops):
                reject("permissions.file_system.operations")

    runtime = fields.get("runtime", {})
    if "timeout_seconds" in runtime:
        seconds = runtime["timeout_seconds"]
        if type(seconds) not in (int, float) or not 0 < seconds < float("inf"):
            reject("runtime.timeout_seconds")


@dataclass
class ProgramDoc:
    name: str
    doc: dict
    tasks: dict = field(default_factory=dict)      # task name -> parsed graph
    functions: dict = field(default_factory=dict)  # node name -> function body
    source_sha256: str | None = None
    requires_e3: bool = False

    @property
    def system(self) -> dict:
        return self.doc.get("system") or {}

    @property
    def user(self) -> dict:
        return self.doc.get("user") or {}


@dataclass
class Program:
    dir: Path
    entry_file: str
    docs: dict                       # file name -> ProgramDoc
    skipped: list                    # [{file, reason}]
    frontmatter: dict                # AIAP.md frontmatter or {}
    has_aiap_md: bool
    runtime_loading_mode: str | None = None
    aisp_entry: native_aisp.AispEntry | None = None
    unparsed_documents: dict = field(default_factory=dict)
    bound_filenames: frozenset[str] = field(default_factory=frozenset)
    initially_unreadable: dict = field(default_factory=dict)
    startup_binding: dict | None = None

    @property
    def entry(self) -> ProgramDoc:
        return self.docs[self.entry_file]

    @property
    def name(self) -> str:
        fm_name = self.frontmatter.get("name")
        if isinstance(fm_name, str) and fm_name:
            return fm_name
        sys_id = self.entry.system.get("id")
        if isinstance(sys_id, str) and sys_id:
            return sys_id.split(".")[0]
        return self.dir.name

    @property
    def trust_level(self):
        raw = self.frontmatter.get("trust_level", self.entry.system.get("trust_level", DEFAULT_TRUST_LEVEL))
        return aiap_md.normalize_trust_level(raw)

    @property
    def permissions(self) -> dict | None:
        p = self.frontmatter.get("permissions")
        return p if isinstance(p, dict) else None

    @property
    def permits_e3_create(self) -> bool:
        fs = (self.permissions or {}).get("file_system")
        operations = fs.get("operations") if isinstance(fs, dict) else None
        return (self.frontmatter.get("protocol") == E3_AIAP_PROTOCOL
                and type(operations) is list and "create" in operations
                and fs.get("scope") == "<working folder>/ledger/")

    @property
    def runtime(self) -> dict | None:
        r = self.frontmatter.get("runtime")
        return r if isinstance(r, dict) else None

    @property
    def loading_mode(self) -> str:
        lm = self.entry.system.get("loading_mode")
        return lm if lm in aisop_parse.LOADING_MODES else "normal"

    @property
    def execution_loading_mode(self) -> str:
        return 'node' if self.loading_mode == 'node' and self.runtime_loading_mode != 'normal' else 'normal'

    def permissions_digest(self) -> str | None:
        p = self.permissions
        if not p:
            return None
        fs = p.get("file_system") if isinstance(p.get("file_system"), dict) else {}
        shell = p.get("shell")
        net = p.get("network")
        def flag(v):
            if v is False:
                return "false"
            if isinstance(v, dict):
                return "true" if v.get("allowed") else "false"
            return "unset"
        return (f"fs:{'/'.join(fs.get('operations', [])) or 'unset'} {fs.get('scope', '')} | "
                f"shell:{flag(shell)} | network:{flag(net)} | code:{flag(p.get('code_execution'))}").strip()


# ---------------------------------------------------------------------------
# loading
# ---------------------------------------------------------------------------

def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig")), None
    except FileNotFoundError:
        return None, "missing"
    except json.JSONDecodeError as exc:
        return None, f"invalid JSON: {exc}"


def _requires_e3(document: ProgramDoc) -> bool:
    for fn in document.functions.values():
        if not isinstance(fn, dict):
            continue
        for key, text in fn.items():
            if not (isinstance(text, str) and aisop_parse.E3_SYS_CALL in text and aisop_parse.STEP_KEY_RE.fullmatch(key)):
                continue
            try:
                step = aisop_parse.describe_step(key, text, document.system.get("protocol"))
            except aisop_parse.AisopFormatError:
                continue  # The loader's standard analysis reports malformed steps.
            if (step.get("sys") or {}).get("name") == aisop_parse.E3_SYS_CALL:
                return True
    return False


def load_program(entry_path: str | Path, entry_file: str | None = None, *,
                 binding: dict | None = None, capture_initial: bool = False) -> Program:
    """entry_path may be the program directory or its entry .aisop.json file."""
    path = Path(entry_path)
    if path.is_file():
        entry_file = entry_file or path.name
        directory = path.parent
    else:
        directory = path
    initial_entry = entry_file
    if initial_entry is None and capture_initial:
        initial_entry = next((name for name in ENTRY_CANDIDATES if (directory / name).is_file()), None)
    raw_files, read_errors, blocked = program_binding.observe_run(
        directory, initial_entry,
        inspect_blocked=capture_initial or isinstance(binding, dict) and 'initial_unreadable' in binding)
    if binding is not None:
        observed = program_binding.identity(directory, entry_file, raw_files, read_errors, blocked)
        changes = program_binding.differences(binding, observed)
        if changes:
            error = ProgramError('PROGRAM_DRIFT_DETECTED', 'program bytes differ from the run binding; no new rules may execute')
            error.changes = changes
            raise error
    if not directory.is_dir():
        raise ProgramError("PROGRAM_INVALID", f"not a directory: {directory}")
    if read_errors:
        raise ProgramError('PROGRAM_UNREADABLE', str(read_errors))
    docs, skipped, unparsed = {}, [], {}
    for name, raw in sorted(raw_files.items()):
        if not name.endswith('.aisop.json'):
            continue
        file = directory / name
        try:
            data = json.loads(raw.decode('utf-8-sig'))
        except (ValueError, UnicodeError) as exc:
            skipped.append({"file": name, "reason": f'invalid JSON: {exc}'})
            unparsed[name] = ("EXTERNAL_JSON_INVALID", sha256(raw).hexdigest())
            continue
        try:
            parsed = aisop_parse.parse_aisop_document(data)
        except aisop_parse.AisopFormatError as exc:
            skipped.append({"file": file.name, "reason": str(exc)})
            unparsed[name] = ("EXTERNAL_DOCUMENT_INVALID", sha256(raw).hexdigest())
            continue
        pd = ProgramDoc(name=file.name, doc=parsed, source_sha256=sha256(raw).hexdigest())
        tasks = parsed["user"].get("aisop")
        for tname, body in (tasks.items() if isinstance(tasks, dict) else ()):
            try:
                pd.tasks[tname] = aisop_parse.parse_task(body)
            except aisop_parse.AisopFormatError:
                continue
        fns = parsed["user"].get("functions")
        pd.functions = fns if isinstance(fns, dict) else {}
        pd.requires_e3 = _requires_e3(pd)
        docs[file.name] = pd
    if entry_file is None:
        entry_file = next((n for n in ENTRY_CANDIDATES if n in docs), None)
        if entry_file is None and len(docs) == 1:
            entry_file = next(iter(docs))
    if entry_file is None or entry_file not in docs:
        raise ProgramError("PROGRAM_INVALID",
                           f"no entry program in {directory}: tried {list(ENTRY_CANDIDATES)} / explicit / single file; parseable={sorted(docs)}")
    fm, has_md = {}, False
    if 'AIAP.md' in raw_files:
        has_md = True
        try:
            fm, _ = aiap_md.parse_frontmatter(raw_files['AIAP.md'].decode('utf-8-sig'), security=True)
        except (ValueError, RecursionError) as exc:
            raise ProgramError("PROGRAM_INVALID", "AIAP.md frontmatter could not be parsed") from exc
        _validate_security_metadata(fm)
    try:
        qualification = native_aisp.qualify(raw_files[entry_file], entry_file, docs[entry_file].doc)
    except native_aisp.AispEntryError as exc:
        raise ProgramError("AISP_ENTRY_INVALID", str(exc)) from exc
    return Program(dir=directory, entry_file=entry_file, docs=docs, skipped=skipped,
                   frontmatter=fm, has_aiap_md=has_md, aisp_entry=qualification,
                   unparsed_documents=unparsed, bound_filenames=frozenset(raw_files.keys() | blocked.keys()),
                   initially_unreadable=blocked,
                   startup_binding=program_binding.identity(directory, entry_file, raw_files, read_errors, blocked)
                   if capture_initial else None)


def registry_snapshot(registry_root: str | Path) -> list[dict]:
    """Packages under a registry root: directories with an entry file (used by Router.match)."""
    root = Path(registry_root)
    out = []
    if not root.is_dir():
        return out
    for child in sorted(root.iterdir(), key=lambda p: p.name):
        if not child.is_dir():
            continue
        entry = next((n for n in ENTRY_CANDIDATES if (child / n).exists()), None)
        if entry:
            out.append({"package": child.name, "entry_file": entry, "dir": str(child)})
    return out


# ---------------------------------------------------------------------------
# analysis (load checks + doc 02 §2.2 scans)
# ---------------------------------------------------------------------------

def _protocol_version(value) -> tuple:
    m = re.search(r"V(\d+)\.(\d+)\.(\d+)", str(value or ""))
    return tuple(int(x) for x in m.groups()) if m else (0,)


def resolve_module(program: Program, doc_name: str, target: str) -> dict | None:
    """Resolve a module target (doc 05 §4.1) to a sub-graph of the same program.

    Order: a task named <target> in the same document; a document <target>.aisop.json (its main task);
    a document literally named <target> (label form X.aisop.json). None when nothing matches.
    Returns {doc, task, entry_node, ns} where ns is the cache namespace (doc stem or task name).
    """
    if not target:
        return None
    target, _, entry_override = target.partition("::")   # doc 12 §1.7: "X.aisop.json::Entry" enters the sub-document at Entry
    same = program.docs.get(doc_name)
    if same and target in same.tasks:
        parsed = same.tasks[target]
        entry = aisop_parse.entry_nodes(parsed)
        return {"doc": doc_name, "task": target, "entry_node": _entry_of(parsed, entry, entry_override), "ns": target}
    for candidate in (f"{target}.aisop.json", target):
        pd = program.docs.get(candidate)
        if pd and "main" in pd.tasks:
            if entry_override.startswith('task_') and entry_override not in pd.tasks['main']['nodes']:
                if entry_override not in pd.tasks:
                    raise ProgramError('MODULE_TASK_UNRESOLVED', f'{candidate} does not declare {entry_override}; no main-task fallback.')
                selected = pd.tasks[entry_override]
                stem = candidate[: -len('.aisop.json')] if candidate.endswith('.aisop.json') else candidate
                return {'doc': candidate, 'task': entry_override, 'entry_node': _entry_of(selected, aisop_parse.entry_nodes(selected), ''),
                        'ns': stem + '.' + entry_override}
            parsed = pd.tasks["main"]
            entry = aisop_parse.entry_nodes(parsed)
            stem = candidate[: -len(".aisop.json")] if candidate.endswith(".aisop.json") else candidate
            return {"doc": candidate, "task": "main", "entry_node": _entry_of(parsed, entry, entry_override), "ns": stem}
    return None


def _entry_of(parsed: dict, entry: list, override: str) -> str | None:
    if override and override in parsed.get("nodes", {}):
        return override
    return entry[0] if entry else None


def module_target(program: Program, doc_name: str, task: str, node: str) -> str | None:
    """The module target a node opens: its [aisop.x] / [x.aisop.json] label, else its first RUN aisop.<x> step, else
    (doc 12 §1.7) its first step whose work part starts with `Delegate to X.aisop.json` / `委托 X.aisop.json` where
    X.aisop.json is a document of this program (an optional `::Entry` names the sub-document node to enter at)."""
    pd = program.docs[doc_name]
    parsed = pd.tasks.get(task) or {}
    label_target = (parsed.get("nodes", {}).get(node) or {}).get("delegate_to")
    if label_target:
        return label_target
    fn = pd.functions.get(node)
    if isinstance(fn, dict):
        try:
            described = [aisop_parse.describe_step(step["key"], step["text"]) for step in aisop_parse.split_function(fn)["steps"]]
        except aisop_parse.AisopFormatError:
            return None  # analyze records the fatal error; invalid work is not a delegation.
        for d in described:
            if d["sub_task"]:
                return d["sub_task"]
        for d in described:
            if d.get("delegate_file") and d["delegate_file"].split("::")[0] in program.docs:
                return d["delegate_file"]
    return None


def _unresolved_native_call(program, document, target, module, steps):
    """Classify only a portable, whole RUN against the bound local program files."""
    if (program.aisp_entry is not None or document.system.get("protocol") != "AISOP V1.0.0"
            or not target or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", target)
            or (module and module.get("entry_node"))):
        return None
    call_steps = [step for step in steps if step.get("sub_task")]
    if len(call_steps) != 1 or call_steps[0]["text"].strip() != f"RUN aisop.{target}":
        return None
    local = document.user.get("aisop")
    if isinstance(local, dict) and target in local:
        return None
    name = f"{target}.aisop.json"
    if name in program.initially_unreadable:
        return dict(target=target, call_step=call_steps[0]["key"], document=name, task="main",
                    diagnostic="EXTERNAL_TARGET_INITIALLY_UNREADABLE", source_sha256=None,
                    unreadable_identity=program.initially_unreadable[name])
    found = program.docs.get(name)
    if found:
        diagnostic, digest = "EXTERNAL_MAIN_INVALID", found.source_sha256
    elif name in program.unparsed_documents:
        diagnostic, digest = program.unparsed_documents[name]
    else:
        # The existing resolver keys by exact name. A differently cased file
        # may name the same path on Windows, so it cannot prove absence.
        if any(item.casefold() == name.casefold() for item in program.bound_filenames):
            return None
        diagnostic, digest = "EXTERNAL_TARGET_ABSENT", None
    return dict(target=target, call_step=call_steps[0]["key"], document=name, task="main",
                diagnostic=diagnostic, source_sha256=digest)


_NAMED_EXTERNAL = re.compile(r"([A-Za-z_][A-Za-z0-9_]*\.aisop\.json)::(task_[A-Za-z0-9_]+)")


def exact_named_external_step(step, target):
    """Recognize the existing, standalone SoulRun named-selector spelling."""
    return (_NAMED_EXTERNAL.fullmatch(target) is not None and step.get("delegate_file") == target
            and step["text"].strip() == f"Delegate to {target}")


def _named_external_failure(program, document, node, target, steps=None):
    """Admit only a reached, bound named task without adding portable syntax."""
    address = _NAMED_EXTERNAL.fullmatch(target or "")
    mode = program.execution_loading_mode
    if (not address or program.aisp_entry is not None or mode not in ("normal", "node")
            or (mode == "node" and (program.loading_mode != "node" or document is not program.entry))
            or document.system.get("protocol") != "AISOP V1.0.0"):
        return None
    filename, task = address.groups()
    if mode == "node":
        preferred = program.docs.get(f"{filename}.aisop.json")
        if preferred and "main" in preferred.tasks:
            return None  # The existing resolver visits this candidate before the literal filename.
    external = program.docs.get(filename)
    if (not external or external is document or "main" not in external.tasks
            or external.system.get("protocol") != "AISOP V1.0.0"):
        return None
    if steps is None:
        function = document.functions.get(node)
        try:
            steps = aisop_parse.describe_function(node, function, document.system.get("protocol"))["steps"]
        except aisop_parse.AisopFormatError:
            return None  # The standard analysis records malformed caller steps.
    calls = [step for step in steps if step.get("delegate_file") or step.get("sub_task") or step.get("bound_sub_task")]
    if len(calls) != 1 or not exact_named_external_step(calls[0], target):
        return None

    if task in external.tasks["main"]["nodes"]:
        return None  # Keep the documented main-node override, even with a same-named task.
    if task not in external.user["aisop"]:
        diagnostic = "EXTERNAL_TASK_ABSENT"
    else:
        problems = aisop_parse.validate_document(external.doc)
        diagnostic = next((problem for problem in problems
                           if problem not in SOFT_STRUCTURE_PROBLEMS
                           and (not problem.startswith("TASK_") or problem.partition(":")[2] == task)), None)
        if "LOADING_MODE_TYPE_INVALID" in problems:
            diagnostic = "LOADING_MODE_TYPE_INVALID"
        if diagnostic is None and (task not in external.tasks or not aisop_parse.entry_nodes(external.tasks[task])):
            diagnostic = "EXTERNAL_TASK_INVALID"
        if diagnostic is None:
            return None
    return dict(target=target, call_step=calls[0]["key"], document=filename, task=task,
                diagnostic=diagnostic, source_sha256=external.source_sha256)


def _unsupported_known_unreadable_call(program, document, target, module, steps, unresolved):
    """Prevent a legacy or mixed reference from becoming plain work after read quarantine."""
    if not program.initially_unreadable:
        return False
    names = {name.casefold() for name in program.initially_unreadable}
    references = {target} if target else set()
    for step in steps:
        references.update(item for item in (step.get("sub_task"), step.get("delegate_file")) if item)
    for reference in sorted(references):
        name = reference.partition("::")[0]
        if not name.endswith(".aisop.json"):
            name += ".aisop.json"
        if name.casefold() not in names or reference in document.tasks:
            continue
        if reference == target and module and module.get("entry_node"):
            continue
        if (unresolved and reference == target
                and unresolved["diagnostic"] == "EXTERNAL_TARGET_INITIALLY_UNREADABLE"):
            continue
        return True
    return False


def bound_module(program: Program, doc_name: str, task: str, node: str, steps=None) -> dict | None:
    """Resolve one authored canonical AISP bound RUN without adopting eager legacy delegation."""
    if program.aisp_entry is None:
        return None
    document = program.docs[doc_name]
    if steps is None:
        fn = document.functions.get(node)
        if not isinstance(fn, dict):
            return None
        steps = aisop_parse.describe_function(node, fn, document.system.get('protocol'))['steps']
    calls = [(step['key'], step['bound_sub_task']) for step in steps if step.get('bound_sub_task')]
    for step in steps:
        text = step['text']
        if (isinstance(text, str) and '->' in text and not step.get('bound_sub_task')
                and re.match(r'^[\s\ufeff]*RUN\s+aisop[.\[]', text)):
            raise ProgramError('BOUND_RUN_SYNTAX', f'{doc_name}:{node}:{step["key"]}: expected a whole bound RUN step')
    if not calls:
        return None
    if len(calls) != 1 or any(step.get('sub_task') or step.get('delegate_file') for step in steps):
        raise ProgramError('BOUND_RUN_ORDER_UNSUPPORTED', f'{doc_name}:{node}: requires one explicit bound RUN per occurrence')
    step, call = calls[0]
    target = call['target']
    authored_graphs = document.user.get('aisop') or {}
    invalid_local = isinstance(authored_graphs, dict) and target in authored_graphs and target not in document.tasks
    module = resolve_module(program, doc_name, target) if target != 'main' and not invalid_local else None
    if not module or not module.get('entry_node'):
        raise ProgramError('BOUND_RUN_TARGET_INVALID', f'{doc_name}:{node}:{step}: cannot resolve {target!r} to a callable subgraph')
    label = document.tasks[task]['nodes'][node].get('delegate_to')
    if label and resolve_module(program, doc_name, label) != module:
        raise ProgramError('BOUND_RUN_ORDER_UNSUPPORTED', f'{doc_name}:{node}: bound RUN and node delegation target differ')
    selected = program.docs[module['doc']]
    graph = selected.tasks[module['task']]
    terminals = {key: bool(aisop_parse.split_function(selected.functions[key])['steps'])
                 if isinstance(selected.functions.get(key), dict) else False
                 for key, kind in graph['node_types'].items() if kind == 'end'}
    if not terminals or not selected.source_sha256:
        raise ProgramError('BOUND_RUN_TARGET_INVALID', f'{doc_name}:{node}:{step}: callable subgraph needs a pinned source and a terminal')
    return dict(module, target=target, bound_call=dict(step=step, receiver=call['store'],
                source_sha256=selected.source_sha256, terminals=terminals))


def _filtered_calls(program, doc):
    """Admit only matched, local bound calls with an explicit sender allowlist."""
    from . import module_input_context as inputs
    allowed = set()
    if program.aisp_entry is None or doc is not program.entry:
        return allowed
    for node in doc.tasks.get('main', {}).get('nodes', {}):
        fn = doc.functions.get(node)
        if not isinstance(fn, dict) or 'context_filter' not in fn:
            continue
        try:
            target = bound_module(program, doc.name, 'main', node)
        except (ProgramError, aisop_parse.AisopFormatError):
            continue
        if not target or target['doc'] != doc.name or target['bound_call']['step'] != 'step1':
            continue
        callee = target['entry_node']
        child = doc.functions.get(callee)
        if (not isinstance(child, dict) or 'context_filter' not in child
                or any(f.get('execute_mode', 'inline') != 'inline' or 'module_inputs' in f for f in (fn, child))
                or any(name in task['nodes'] for name, owner in ((node, 'main'), (callee, target['task']))
                       for task_name, task in doc.tasks.items() if task_name != owner)):
            continue
        if inputs.valid_pair(fn['context_filter'], child['context_filter']):
            allowed.update((node, callee))
    return allowed


def delegate_closure(program: Program) -> dict:
    """Task-level module graph over all documents (R-16). Keys are 'doc:task'.

    Cycles are reported (a sub-graph may reference itself; termination is the graph's own decision
    nodes, doc 05 §4.2) and depth is measured, but neither is a load failure: AIAP §17.3's limit is
    for cross-program calls (P7)."""
    edges: dict[str, set[str]] = {}
    unresolved: set[str] = set()
    bound_edges = set()
    for dname, pd in program.docs.items():
        for tname, parsed in pd.tasks.items():
            key = f"{dname}:{tname}"
            targets: set[str] = set()
            for node in parsed["nodes"]:
                try:
                    bound = bound_module(program, dname, tname, node)
                except (ProgramError, aisop_parse.AisopFormatError):
                    bound = None  # analyze reports the exact invalid occurrence.
                if bound:
                    destination = f"{bound['doc']}:{bound['task']}"
                    targets.add(destination)
                    bound_edges.add((key, destination))
                    continue
                target = module_target(program, dname, tname, node)
                if not target:
                    continue
                if _named_external_failure(program, pd, node, target):
                    unresolved.add(f"{dname}:{node} -> {target}")
                    continue
                resolved = resolve_module(program, dname, target)
                if resolved is None:
                    unresolved.add(f"{dname}:{node} -> {target}")
                else:
                    targets.add(f"{resolved['doc']}:{resolved['task']}")
            edges[key] = targets
    cycles, max_depth = [], 0

    def dfs(node, path):
        nonlocal max_depth
        if node in path:
            cycles.append(path[path.index(node):] + [node])
            return
        max_depth = max(max_depth, len(path))
        for nxt in sorted(edges.get(node, ())):
            dfs(nxt, path + [node])

    root = f"{program.entry_file}:main"
    if root in edges:
        dfs(root, [])
    result = {"edges": {k: sorted(v) for k, v in edges.items()}, "max_depth": max_depth,
              "cycles": cycles, "unresolved_targets": sorted(unresolved)}
    if bound_edges:
        result['bound_cycles'] = [cycle for cycle in cycles if any(edge in bound_edges for edge in zip(cycle, cycle[1:]))]
    return result


def _first_use_confirmation_scope(program, document, function):
    runtime = program.frontmatter.get("runtime")
    if not isinstance(function, dict):
        return False
    declaration = aisop_parse.split_function(function)
    reserved = declaration["reserved"]
    return (not declaration["unsupported_reserved"] and reserved.get("execute_mode", "inline") == "inline"
            and "retry_policy" not in reserved and document is not program.entry and not program.aisp_entry
            and not any(item.requires_e3 for item in program.docs.values())
            and program.loading_mode == program.execution_loading_mode
            and program.execution_loading_mode in ("normal", "node")
            and document.system.get("protocol") == program.entry.system.get("protocol") == "AISOP V1.0.0"
            and not (isinstance(runtime, dict) and "host_guarded_confirmation" in runtime))


def analyze(program: Program, supported_protocol: str = SUPPORTED_PROTOCOL, *, e3_admitted: bool = False,
            defer_external_confirmation_syntax: bool = False, isolated_map_driver: str | None = None) -> dict:
    # Retain the keyword for callers; this build does not admit E3.
    findings: list[dict] = []
    entry = program.entry
    declared_dispatch = entry.system.get('dispatch_requirements')
    if isinstance(declared_dispatch, dict) and 'execution_semantics' in declared_dispatch:
        findings.append(dict(code='EXECUTION_SEMANTICS_REMOVED', severity='WARN',
            detail='Obsolete execution_semantics is ignored; loading_mode and main-node execute_mode determine ownership.'))
    if program.entry_file != "main.aisop.json":
        findings.append({"code": "ENTRY_FILE", "severity": "INFO", "detail": f"entry file {program.entry_file} (not main.aisop.json)"})

    # R-01 structure
    problems = aisop_parse.validate_document(entry.doc)
    if entry.doc["shape"] == "single_object":
        findings.append({"code": "SINGLE_OBJECT_SHAPE", "severity": "WARN", "detail": "legacy single-object file (AIAP repo examples); executed with tolerance (I-15)"})
    for p in problems:
        if p in SOFT_STRUCTURE_PROBLEMS:
            findings.append({"code": p, "severity": "WARN", "detail": f"{program.entry_file}: {p} (protocol default applies, I-14)"})
    fatal = [p for p in problems if p not in SOFT_STRUCTURE_PROBLEMS]
    if fatal:
        findings.append({"code": "PROGRAM_INVALID", "severity": "FATAL", "detail": f"{program.entry_file}: {fatal}"})
    # The graph uses the common entry; the authored AISP directive and contract stay in the user layer.
    graph_instruction = aisop_parse.INSTRUCTION_CORE if program.aisp_entry is not None else entry.user.get("instruction")
    variant = aisop_parse.instruction_variant(graph_instruction)
    if variant == "invalid":
        findings.append({"code": "PROGRAM_INVALID", "severity": "FATAL", "detail": "instruction lacks 'RUN aisop.main' (I-04)"})
    elif variant != "aiap_canonical":
        findings.append({"code": "INSTRUCTION_VARIANT", "severity": "INFO", "detail": f"instruction variant {variant} accepted (I-04)"})

    # R-05 load checks
    fm = program.frontmatter
    if not program.has_aiap_md:
        findings.append({"code": "AIAP_MD_ABSENT", "severity": "INFO", "detail": "no AIAP.md; trust defaults to T3, permissions undeclared (I-11)"})
    mpv = fm.get("min_protocol_version")
    if mpv and _protocol_version(mpv) > _protocol_version(supported_protocol):
        findings.append({"code": "PROTOCOL_VERSION_UNSUPPORTED", "severity": "FATAL", "detail": f"min_protocol_version {mpv} > executor {supported_protocol}"})
    if fm.get("status") == "archived":
        findings.append({"code": "PROGRAM_ARCHIVED", "severity": "WARN", "detail": f"archived; successor={fm.get('successor')!r}"})
    trust = program.trust_level
    if trust is None:
        findings.append({"code": "TRUST_LEVEL_INVALID", "severity": "FATAL", "detail": f"trust_level={fm.get('trust_level', entry.system.get('trust_level'))!r}"})
    elif trust == 4 and program.permissions is None:
        findings.append({"code": "T4_WITHOUT_PERMISSIONS", "severity": "FATAL", "detail": "T4 program must declare permissions (§16.4, §17)"})
    for name, pd in program.docs.items():
        if "trust_level" in pd.system and not name.startswith(("AIAP_Standard", "AISP_Standard")):
            if aiap_md.normalize_trust_level(pd.system["trust_level"]) != trust:
                findings.append({"code": "TRUST_LEVEL_DRIFT", "severity": "WARN", "detail": f"{name} trust {pd.system['trust_level']!r} vs program {trust!r}"})

    # scans
    counts = {"files": len(program.docs), "skipped": len(program.skipped), "tasks": 0, "nodes": 0, "functional_nodes": 0,
              "functions": 0, "assert_steps": 0, "sys_calls": {}, "reserved_keys": {}, "extra_keys": {},
              "execute_mode": {}, "run_aisop_steps": 0, "mixed_steps": 0, "odd_step_keys": [],
              "gate_sources": {"sys_io_call": 0, "user_gate": 0, "advisory_text": 0},
              "instruction_variants": {}, "loading_modes": {}, "topology": {}}
    multi_candidates, gates_detail = [], []
    for fname, pd in program.docs.items():
        v = aisop_parse.instruction_variant(pd.user.get("instruction")) if "instruction" in pd.user else "absent"
        counts["instruction_variants"][v] = counts["instruction_variants"].get(v, 0) + 1
        lm = str(pd.system.get("loading_mode"))
        counts["loading_modes"][lm] = counts["loading_modes"].get(lm, 0) + 1
        counts["tasks"] += len(pd.tasks)
        for tname, parsed in pd.tasks.items():
            s = aisop_parse.graph_summary(parsed)
            for k in ("forks", "joins", "error_edges", "delegates", "decisions", "branch_edges", "loops"):
                counts["topology"][k] = counts["topology"].get(k, 0) + s[k]
            counts["nodes"] += s["nodes"]
            counts["functional_nodes"] += s["functional_nodes"]
            for name in parsed["nodes"]:
                cands = aisop_parse.next_candidates(parsed, name)
                if len(cands) > 1:
                    multi_candidates.append({"file": fname, "task": tname, "node": name, "candidates": cands})
        counts["functions"] += len(pd.functions)
        filtered = _filtered_calls(program, pd)
        for name, fn in pd.functions.items():
            try:
                desc = aisop_parse.describe_function(name, fn, pd.system.get("protocol"))
            except aisop_parse.AisopFormatError as exc:
                deferred = defer_external_confirmation_syntax and _first_use_confirmation_scope(program, pd, fn)
                findings.append({"code": "HUMAN_IO_CALL_INVALID", "severity": "WARN" if deferred else "FATAL",
                                 "detail": f"{fname}:{name}: {exc}"})
                continue
            for key in desc["unsupported_reserved"]:
                if key == "context_filter" and name in filtered:
                    continue
                if key == "map" and name == isolated_map_driver and fname == program.entry_file:
                    continue
                findings.append({"code": "UNSUPPORTED_RESERVED_KEY", "severity": "FATAL", "detail": f"{fname}:{name} uses {key} (R-14)"})
            from . import bounded_retry
            retry_error = bounded_retry.policy_error(desc['reserved'], name)
            if retry_error:
                findings.append({'code': 'BOUNDED_RETRY_POLICY_INVALID', 'severity': 'FATAL',
                                 'detail': f'{fname}:{name}: {retry_error}'})
            for key in desc["reserved"]:
                counts["reserved_keys"][key] = counts["reserved_keys"].get(key, 0) + 1
            for key in desc["extra"]:
                counts["extra_keys"][key] = counts["extra_keys"].get(key, 0) + 1
            em = desc["reserved"].get("execute_mode")
            if em is not None:
                counts["execute_mode"][str(em)] = counts["execute_mode"].get(str(em), 0) + 1
            if "EXECUTE_MODE_UNKNOWN" in desc["problems"]:
                findings.append({"code": "EXECUTE_MODE_UNKNOWN", "severity": "WARN", "detail": f"{fname}:{name} execute_mode={em!r} -> inline (AISOP §5.2.8)"})
            for step in desc["steps"]:
                if aisop_parse.STEP_KEY_RE.match(step["key"]).group(2):
                    counts["odd_step_keys"].append(step["key"])
                if step["mode"] == "assert_prefixed":
                    counts["assert_steps"] += 1
                if step["sub_task"]:
                    counts["run_aisop_steps"] += 1
                if step["mixed"]:
                    counts["mixed_steps"] += 1
                sysc = step["sys"]
                if sysc:
                    counts["sys_calls"][sysc["name"]] = counts["sys_calls"].get(sysc["name"], 0) + 1
                    if sysc["name"] == aisop_parse.E3_SYS_CALL:
                        failure = next((code for condition, code in (
                            (pd.system.get("protocol") != aisop_parse.E3_PROTOCOL, "E3_PROTOCOL_UNSUPPORTED"),
                            (not sysc["valid"], "E3_CALL_INVALID"),
                            (not program.permits_e3_create, "E3_PERMISSION_REQUIRED"),
                        ) if condition), "E3_CAPABILITY_UNAVAILABLE")
                        findings.append({"code": failure, "severity": "FATAL",
                                         "detail": f"{fname}:{name}:{step['key']} cannot dispatch {aisop_parse.E3_SYS_CALL}"})
                    elif not sysc["valid"]:
                        findings.append({"code": "SYS_CALL_UNKNOWN", "severity": "WARN",
                                         "detail": f"{fname}:{name}:{step['key']} {sysc['name']}"})
            for gate in desc["gate_sources"]:
                counts["gate_sources"][gate["source"]] += 1
                gates_detail.append({"file": fname, "function": name, **gate})
            for tname, graph in pd.tasks.items():
                if name not in graph['nodes']:
                    continue
                try:
                    bound_module(program, fname, tname, name, desc['steps'])
                except ProgramError as exc:
                    findings.append({'code': exc.code, 'severity': 'FATAL', 'detail': exc.detail})
    counts["odd_step_keys"] = sorted(set(counts["odd_step_keys"]))

    closure = delegate_closure(program)
    for cyc in closure["cycles"]:
        if cyc in closure.get('bound_cycles', ()):
            findings.append({'code': 'BOUND_RUN_CYCLE', 'severity': 'FATAL', 'detail': ' -> '.join(cyc)})
            continue
        findings.append({"code": "CIRCULAR_DEPENDENCY", "severity": "WARN",
                         "detail": " -> ".join(cyc) + " (module cycle inside one program: allowed, terminates through the graph's decision nodes)"})
    if closure["unresolved_targets"]:
        findings.append({"code": "MODULE_TARGET_UNRESOLVED", "severity": "WARN",
                         "detail": f"module targets without a sub-graph in this program: {closure['unresolved_targets']} (check call form and runtime target)"})

    return {"findings": findings, "fatal_count": sum(1 for f in findings if f["severity"] == "FATAL"),
            "trust_level": trust, "counts": counts, "multi_candidates": multi_candidates,
            "gate_sources": gates_detail, "delegate_closure": closure, "skipped_files": list(program.skipped)}


# ---------------------------------------------------------------------------
# catalog (Router.cache-setup) and node views (next-node)
# ---------------------------------------------------------------------------

def compile_outer_path(program: Program, outer_nodes_in_path: list, *, report_node: str = "Engine.execute-report") -> list[dict]:
    """Ordered catalog: engine match/setup, the outer business nodes, engine summary.

    Raises ProgramError(PATH_INVALID, ...) when the path is empty, has duplicates, names unknown
    nodes, includes end nodes, or is not a walk through the entry task's main graph.
    """
    main = program.entry.tasks.get("main")
    if main is None:
        raise ProgramError("PROGRAM_INVALID", "entry document has no parseable main task")
    if not isinstance(outer_nodes_in_path, list) or not outer_nodes_in_path:
        raise ProgramError("PATH_INVALID", "outer_nodes_in_path must be a non-empty list of node names")
    if len(set(outer_nodes_in_path)) != len(outer_nodes_in_path):
        raise ProgramError("PATH_INVALID", "outer_nodes_in_path contains duplicates")
    for name in outer_nodes_in_path:
        if name not in main["nodes"]:
            raise ProgramError("PATH_INVALID", f"{name!r} is not a node of the main graph; nodes={list(main['nodes'])}")
        if main["node_types"].get(name) == "end":
            raise ProgramError("PATH_INVALID", f"{name!r} is an end node; end nodes are implicit")
    for a, b in zip(outer_nodes_in_path, outer_nodes_in_path[1:]):
        if not any(e["src"] == a and e["dst"] == b for e in main["edges"]):
            raise ProgramError("PATH_INVALID", f"no edge {a} -> {b} in the main graph; the path must follow graph edges")
    catalog = [engine_entry("Router.match", 0), engine_entry("Router.cache-setup", 1)]
    for i, name in enumerate(outer_nodes_in_path, start=2):
        catalog.append(business_entry(name, i))
    catalog.append(engine_entry(report_node, len(catalog)))
    if report_node in ("Engine.execute-report", "Router.report"):   # alpha.45: the answer node follows the report node
        catalog.append(engine_entry("final" if report_node == "Router.report" else "Engine.final-answer", len(catalog)))
    return catalog


def engine_entry(name: str, ordinal: int) -> dict:
    return {"name": name, "kind": "engine", "ordinal": ordinal, "parent": None, "depth": 0, "task": None, "doc": None, "node": None}


def business_entry(name: str, ordinal: int) -> dict:
    return {"name": name, "kind": "business", "ordinal": ordinal, "parent": None, "depth": 0, "task": "main", "doc": None, "node": name}


def sub_entry(parent_id: str, depth: int, doc: str, task: str, ns: str, node: str, ordinal: int) -> dict:
    """Catalog entry of a sub-graph node: qualified id Parent/ns.Node (doc 05 §4.3)."""
    return {"name": f"{parent_id}/{ns}.{node}", "kind": "sub", "ordinal": ordinal, "parent": parent_id, "depth": depth,
            "task": task, "doc": doc, "node": node}


def node_view(program: Program, node: str, task: str = "main", doc_name: str | None = None, *,
              observe_external_confirmation_syntax: bool = False) -> dict:
    """Everything next-node needs about one program node: classified steps, reserved keys,
    extra keys, gate sources, topology (I-02 candidates, branches, error target, predecessors),
    and the module sub-graph the node opens (doc 05 §4.1), if any."""
    pd = program.docs[doc_name] if doc_name else program.entry
    parsed = pd.tasks.get(task)
    if parsed is None or node not in parsed["nodes"]:
        raise ProgramError("NODE_UNKNOWN", f"{node!r} not in task {task!r} of {pd.name}")
    fn = pd.functions.get(node)
    use_failure = None
    try:
        described = aisop_parse.describe_function(node, fn if isinstance(fn, dict) else {}, pd.system.get("protocol"))
    except aisop_parse.AisopFormatError as exc:
        if not observe_external_confirmation_syntax or not _first_use_confirmation_scope(program, pd, fn):
            raise ProgramError("PROGRAM_INVALID", f"{pd.name}:{node}: {exc}") from exc
        use_failure = {"diagnostic":"HUMAN_IO_CALL_INVALID", "document":pd.name,
                       "source_sha256":pd.source_sha256, "task":task, "node":node, "detail":str(exc)}
        described = aisop_parse.describe_function(node, {}, pd.system.get("protocol"))
    nd = parsed["nodes"][node]
    preds = aisop_parse.predecessors(parsed).get(node, [])
    module = None if use_failure else bound_module(program, pd.name, task, node, described['steps'])
    target = None if use_failure else (module['target'] if module else module_target(program, pd.name, task, node))
    named_failure = _named_external_failure(program, pd, node, target, described["steps"])
    if not module and target and not named_failure:
        module = resolve_module(program, pd.name, target)
    nested = program.frontmatter.get("sub_aiaps")
    nested_names = {
        child["name"] for child in nested
        if isinstance(child, dict) and isinstance(child.get("name"), str)
    } if isinstance(nested, list) else set()
    nested_unavailable = None
    if nested_names:
        references = [target]
        for step in described["steps"]:
            call = step.get("bound_sub_task")
            references.append(call["target"] if call else step["sub_task"])
        for reference in dict.fromkeys(references):
            if reference not in nested_names:
                continue
            resolved = module if reference == target else resolve_module(program, pd.name, reference)
            if not resolved or not resolved.get("entry_node"):
                nested_unavailable = reference
                break
    unresolved = named_failure or _unresolved_native_call(program, pd, target, module, described["steps"])
    unsupported = _unsupported_known_unreadable_call(program, pd, target, module, described["steps"], unresolved)
    return {
        "node": node, "task": task, "file": pd.name,
        "type": parsed["node_types"].get(node), "label": parsed["node_labels"].get(node),
        "steps": described["steps"], "reserved": described["reserved"], "extra": described["extra"],
        "gate_sources": described["gate_sources"], "problems": described["problems"],
        "unsupported_reserved": [k for k in described["unsupported_reserved"]
                                 if k != "context_filter" or node not in _filtered_calls(program, pd)],
        "module": dict(module, target=target) if module else None,
        "module_unresolved": target if (target and module is None) else None,
        "unresolved_native_call": unresolved,
        "known_unreadable_call_unavailable": unsupported,
        "nested_module_unavailable": nested_unavailable,
        **({"external_confirmation_syntax_failure": use_failure} if use_failure else {}),
        "topology": {
            "next_candidates": list(nd.get("next", [])),
            "branches": dict(nd.get("branches", {})),
            "error_target": None if use_failure else nd.get("error"),
            "delegate_to": nd.get("delegate_to"),
            "is_end": parsed["node_types"].get(node) == "end",
            "predecessors": preds,
            "primary_predecessor": preds[0] if preds else None,
        },
    }
