"""Opt-in local search dispatch under a guarded native confirmation."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
import re
from threading import RLock
from urllib.parse import urlsplit

from . import _engine
from .errors import SoulRunError, UsageError


_HOST = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+")
_APPROVE = "approve_search"
_QUESTION = "Send the displayed query to the displayed DuckDuckGo endpoint?"


def _hostname(endpoint):
    if type(endpoint) is not str or not endpoint.startswith("https://") or "#" in endpoint or any(
        ord(char) <= 32 or ord(char) >= 127 or char == "\\" for char in endpoint
    ):
        return None
    try:
        parts = urlsplit(endpoint)
        hostname = parts.hostname
        if (hostname is None or not _HOST.fullmatch(hostname) or parts.fragment
                or parts.netloc not in (hostname, f"{hostname}:443")):
            return None
    except ValueError:
        return None
    return hostname


def _network_allows(program, endpoint, search_file):
    host = _hostname(endpoint)
    network = (program.permissions or {}).get("network")
    tools = program.frontmatter.get("tools")
    if (host is None or not host.endswith(".duckduckgo.com") or not isinstance(network, dict) or network.get("allowed") is not True
            or not isinstance(network.get("endpoints"), list) or not isinstance(tools, list)
            or not any(isinstance(tool, dict) and tool.get("name") == "web_search"
                       and isinstance(tool.get("annotations"), dict)
                       and tool["annotations"].get("read_only") is True for tool in tools)):
        return False
    if search_file is not None:
        document = program.docs.get(search_file)
        declared = document.system.get("tools") if document else None
        if not isinstance(declared, list) or "web_search" not in declared:
            return False
    return any(
        isinstance(boundary, str) and (
            boundary in (endpoint, host)
            or (boundary.startswith("*.") and _HOST.fullmatch(boundary[2:]) is not None
                and host.endswith(boundary[1:]))
        )
        for boundary in network["endpoints"]
    )


def _has_host_stop(cache_dir):
    stopped = _engine.load("lib.stop_state").stop_status(cache_dir)
    return stopped["open"] or stopped["stop_id"] is not None or bool(stopped["resolved"])


@dataclass(frozen=True)
class _Plan:
    node: str
    visit: int
    query: str
    provider: str
    endpoint: str
    search_node: str
    search_visit: int
    frame: tuple

    def arguments(self):
        return {"query": self.query, "provider": self.provider, "endpoint": self.endpoint}

    def digest(self):
        data = {**self.arguments(), "node": self.node, "visit": self.visit,
                "search_node": self.search_node, "search_visit": self.search_visit, "frame": self.frame}
        return sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode("ascii")).hexdigest()

    def menu(self):
        query = json.dumps(self.query, ensure_ascii=False)
        query = "".join(char if char.isprintable() else ascii(char)[1:-1] for char in query)
        explanation = f"Provider: {self.provider}. Approval covers one request with this query and endpoint."
        if self.frame:
            explanation += " No remembered facts or other context will be sent."
        return {
            "question": _QUESTION,
            "options": [
                {"intent": _APPROVE, "kind": "execute", "label": "Approve one search"},
                {"intent": "cancel", "kind": "cancel", "label": "Cancel"},
            ],
            "closing": "Choose by number.",
            "recommendation": _APPROVE,
            "advice": f"Query: {query}\nActual endpoint: {self.endpoint}",
            "explanation": explanation,
        }


class GuardedSearch:
    """One search in a trusted in-process host. Keep this object away from model tools.

    The host owns the real transport. It must send the supplied immutable request
    fields as they stand, without a proxy, automatic redirect, or retry. This
    helper issues no network calls. An adapter unable to make that commitment
    must leave this route unavailable.
    """

    def __init__(self, confirmation, *, search_node, search_file, provider, endpoint, send):
        self.confirmation = confirmation
        self._search_node = search_node
        self._search_file = search_file
        self._provider = provider
        self._endpoint = endpoint
        self._send = send
        self._plan = None
        self._approved_question = None
        self._used = False
        self._lock = RLock()

    def _program(self, store, index):
        core = self.confirmation._core
        run_input = core._read_run_input(store)
        program = core._load_routed_program(run_input)
        if program is None:
            raise UsageError("SEARCH_ROUTE_REQUIRED", "A selected guarded program is required.")
        core._require_confirmation_guard_host(store, index, program, run_input)
        return program

    def _served_scope(self, index, program, node, visit):
        """Read the engine's current, served root or one bound local-module occurrence."""
        if index["run_state"] != "RUNNING" or index["current"] != {"name": node, "visit": visit}:
            return None
        core = self.confirmation._core
        entry = core._catalog_entry(index, node)
        occurrence = index["nodes"].get(core._node_key(node, visit), {})
        if entry is None or not occurrence.get("serves"):
            return None
        if self._search_file is None:
            if (entry["kind"] == "business" and not entry.get("parent")
                    and (entry.get("doc") or program.entry_file) == program.entry_file
                    and entry.get("task") == "main"):
                return ()
            return None
        if (entry["kind"] != "sub" or entry["depth"] != 1 or entry["doc"] != self._search_file
                or entry["task"] != "main" or len(index["call_stack"]) != 1):
            return None
        frame = core._frame_of(index, entry)
        if (frame is None or occurrence.get("parent") != frame["parent"]
                or occurrence.get("parent_visit") != frame["parent_visit"]
                or frame["doc"] != self._search_file or frame["task"] != "main"):
            return None
        parent = core._catalog_entry(index, frame["parent"])
        parent_node = index["nodes"].get(core._node_key(frame["parent"], frame["parent_visit"]), {})
        module = parent_node.get("module") or {}
        if (parent is None or parent["kind"] != "business" or parent.get("parent")
                or (parent.get("doc") or program.entry_file) != program.entry_file
                or module.get("state") != "OPEN"
                or any(module.get(field) != frame[field] for field in ("doc", "task", "ns", "dir"))):
            return None
        return tuple(frame[field] for field in ("parent", "parent_visit", "doc", "task", "ns", "dir", "entered_at"))

    def prepare(self, *, node, visit, query, valid_for_ns):
        """Hold the exact query and menu before opening the current native gate."""
        owner = self.confirmation
        with self._lock, owner._lock:
            owner._require_open()
            if self._plan is not None:
                raise UsageError("SEARCH_ALREADY_PREPARED", "This host already prepared its search.")
            if type(query) is not str or not query.strip():
                return None
            if self._send is None or _hostname(self._endpoint) is None:
                return None
            if type(visit) is not int:
                raise UsageError("SEARCH_OCCURRENCE_REQUIRED", "Expected the current served confirmation visit.")
            with owner._translate(), owner._guard.activate():
                store = owner._core.RunStore(owner._cache)
                with store.lock():
                    if _has_host_stop(store.cache_dir):
                        return None
                    index = store.read_index()
                    program = self._program(store, index)
                    if not _network_allows(program, self._endpoint, self._search_file):
                        return None
                    frame = self._served_scope(index, program, node, visit)
                    if frame is None:
                        raise UsageError("SEARCH_OCCURRENCE_REQUIRED", "Expected the current served confirmation visit.")
                    name, search_visit = self._search_node, 1
                    if frame:
                        parent, _, _, _, namespace, _, _ = frame
                        name = f"{parent}/{namespace}.{name}"
                        search_visit = 1 + max((row["visit"] for row in index["completed"] if row["name"] == name), default=0)
            plan = _Plan(node, visit, query, self._provider, self._endpoint, name, search_visit, frame)
            menu = plan.menu()
            owner.authorize_current(node=node, visit=visit, input_sha256=sha256(query.encode("utf-8")).hexdigest(),
                                    menu=menu, plan_sha256=plan.digest(), valid_for_ns=valid_for_ns)
            self._plan = plan
            return menu

    def answer_gate(self, question_id, answer):
        """Accept only the current prepared question through the actual native host."""
        return self._answer(question_id, answer, self.confirmation.answer_gate)

    def inspect_guarded_browser_offer(self):
        return self.confirmation.inspect_guarded_browser_offer()

    def mark_guarded_browser_ready(self, question_id, *, witness):
        return self.confirmation.mark_guarded_browser_ready(question_id, witness=witness)

    def answer_guarded_browser(self, question_id, answer, *, witness):
        """Accept the original native browser receipt through the search owner."""
        return self._answer(question_id, answer, self.confirmation.answer_guarded_browser, witness=witness)

    def _answer(self, question_id, answer, submit, **kwargs):
        with self._lock:
            if self._plan is None or self.confirmation._guard._question_id != question_id:
                raise UsageError("SEARCH_APPROVAL_REQUIRED", "Expected the original prepared search question.")
            result = submit(question_id, answer, **kwargs)
            if (result.get("status") == "ANSWERED" and result.get("question_id") == question_id
                    and result.get("chosen", {}).get("intent") == _APPROVE):
                self._approved_question = question_id
            return result

    def _matches_committed_plan(self, store, index, plan):
        core = self.confirmation._core
        occurrence = index["nodes"].get(core._node_key(plan.node, plan.visit), {})
        if (occurrence.get("status") != "COMMITTED" or occurrence.get("parent") != plan.frame[0]
                or occurrence.get("parent_visit") != plan.frame[1]):
            return False
        entry = core._catalog_entry(index, plan.node)
        raw = store.read_bytes(core._cache_path_for(store, index, entry, plan.visit))
        if sha256(raw).hexdigest() != occurrence["cache_sha256"]:
            return False
        cache = json.loads(raw)
        continuations = cache["continuations"]
        if cache["node"] != plan.node or cache["visit"] != plan.visit or not continuations:
            return False
        final = continuations[-1]
        output = final["payload"]["output"]
        return (isinstance(output, dict) and output == index["context"].get("approved_search")
                and output.get("status") == "ready" and output.get("query") == plan.query
                and output.get("endpoint") == plan.endpoint
                and (final.get("gate_answer") or {}).get("question_id") == self._approved_question)

    def _claim_dispatch(self, arguments):
        owner = self.confirmation
        core = owner._core
        plan = self._plan
        with owner._translate(), owner._guard.activate():
            store = core.RunStore(owner._cache)
            with store.lock():
                if _has_host_stop(store.cache_dir):
                    self._approved_question = None
                    raise UsageError("RUN_STOPPED_BY_HUMAN", "A host stop invalidated this search approval.")
                if (type(arguments) is not dict or any(type(key) is not str or type(value) is not str
                                                       for key, value in arguments.items())
                        or arguments != plan.arguments()):
                    return False
                index = store.read_index()
                program = self._program(store, index)
                frame = self._served_scope(index, program, plan.search_node, plan.search_visit)
                if frame != plan.frame or not _network_allows(program, plan.endpoint, self._search_file):
                    return False
                if frame and not self._matches_committed_plan(store, index, plan):
                    return False
                record = store.read_json(store.gate_path(self._approved_question))
                proof = owner._guard._proof
                ready = bool(
                    proof and record.get("guarded_confirmation") == {**proof, "question_id": self._approved_question}
                    and proof["plan_sha256"] == plan.digest()
                    and proof["node"] == plan.node and proof["visit"] == plan.visit
                    and record.get("answered_by") == "host" and record.get("resolution_kind") == "chosen"
                    and record.get("chosen_intent") == _APPROVE and record.get("consumed_by_commit") is True
                    and core._check_confirmation_guard(owner._guard._sample) < int(proof["expires_ns"])
                )
                if ready:
                    # Claim under the same lock used to record a human Stop.
                    self._used = True
                return ready

    def _deny(self):
        message = "The search request is outside the current approved dispatch."
        self.confirmation.close(reason=f"SEARCH_PERMISSION_DENIED: {message}")
        raise SoulRunError("SEARCH_PERMISSION_DENIED", message)

    def dispatch(self, arguments):
        """Consume the guarded approval once before invoking the trusted transport."""
        owner = self.confirmation
        with self._lock:
            if self._used:
                raise UsageError("SEARCH_ALREADY_DISPATCHED", "The search approval was already consumed.")
            if self._approved_question is None:
                raise UsageError("SEARCH_APPROVAL_REQUIRED", "This search has no approved native decision.")
            with owner._lock:
                owner._require_open()
                try:
                    ready = self._claim_dispatch(arguments)
                except SoulRunError as error:
                    if error.code == "RUN_STOPPED_BY_HUMAN":
                        raise
                    ready = False
                except (KeyError, TypeError, ValueError, OSError):
                    ready = False
            if not ready:
                self._deny()
            packet = self._plan.arguments()
        return self._send(**packet)
