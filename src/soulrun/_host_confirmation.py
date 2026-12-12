"""Host-owned timer and input readiness for one native confirmation run."""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
from contextvars import Context, copy_context
from copy import deepcopy
from pathlib import Path
import json
import sys
import threading

from . import _engine
from .errors import UsageError


class TimedConfirmationSession:
    """Keep one native clock domain across a host's independent UI callbacks.

    The host calls mark_confirmation_ready only when the original menu's reply
    control can take input. The factory for timers, if supplied, creates an
    unstarted worker with start, non-blocking cancel, join(timeout), and is_alive.
    It must deliver its callback asynchronously and allow a failed start to
    be cancelled and joined.
    """

    def __init__(self, cache, core, *, clock_ns=None, bindings=None, timer_factory=None, translate=nullcontext, guard=None):
        if timer_factory is not None and not callable(timer_factory):
            raise TypeError("timer_factory must be callable")
        self._cache = Path(cache).resolve(strict=True)
        self._core = core
        self._translate = translate
        self._guard = guard
        self._timer_factory = threading.Timer if timer_factory is None else timer_factory
        self._lock = threading.RLock()
        self._join_lock = threading.Lock()
        self._timer = None
        self._starting_timer = None
        self._retired = []
        self._question = None
        self._deadline = None
        self._outcome = None
        self._interrupted_wait = None
        self._original_pause = None
        self._timer_error = None
        self._closed = False
        self._closing_result = None

        def bind():
            with self._core.confirmation_adapter(self._cache, clock_ns=clock_ns, bindings=bindings) as clock:
                return clock, copy_context()

        self._clock, self._context = Context().run(bind)

    @property
    def cache_dir(self):
        return self._cache

    @property
    def question_id(self):
        """The timed occurrence this host currently owns, if any."""
        with self._lock:
            return self._question

    @property
    def outcome(self):
        """Most recent timed outcome. A timer can publish it without human input."""
        with self._lock:
            return deepcopy(self._outcome)

    def inspect_failure_route(self) -> dict | None:
        """Read a route description for this host's most recent timed failure.

        The original native receipt must still agree with the settled outcome.
        The host may inspect it after closing this session. The description
        carries no authority to start the handler or resume the run.
        """
        with self._lock:
            fact = (self._outcome or {}).get("confirmation_failure")
            if fact is None:
                return None
            with self._translate():
                route = self._core.inspect_confirmation_failure_route(self._cache, fact["question_id"])
            if route is None or route.get("failure") != fact or route.get("applied") is not False:
                raise UsageError("CONFIRM_FAILURE_EVIDENCE_CHANGED",
                                 "The original native failure no longer agrees with this host's outcome.")
            return route

    @property
    def timer_error(self):
        """Report a timer failure even when there was no foreground host call."""
        with self._lock:
            return self._timer_error

    def _call(self, operation, *args, **kwargs):
        def call():
            with self._guard.activate() if self._guard else nullcontext():
                return operation(self._cache, *args, **kwargs)

        with self._translate():
            return self._context.run(call)

    def authorize_current(self, *, node, visit, input_sha256, menu, plan_sha256, valid_for_ns):
        """Commit one trusted prepared display to the currently served native occurrence.

        The host obtains input_sha256 from its original UTF-8 request and
        plan_sha256 from its independently prepared plan. The menu contains
        question, options, closing, recommendation, advice and explanation.
        Registering it writes no gate and confers no tool permission.
        """
        with self._lock, self._translate():
            self._require_open()
            if self._guard is None:
                raise UsageError("CONFIRM_GUARD_NOT_DECLARED", "This host has no guarded confirmation binding.")
            core = self._core
            native = core.confirmation_guard
            store = core.RunStore(self._cache)
            with self._guard.activate(), store.lock():
                index = store.read_index()
                run_input = core._read_run_input(store)
                program = core._load_routed_program(run_input)
                current = index["current"]
                entry = core._catalog_entry(index, current["name"])
                step = core._check_confirmation_guard(native.location, program, entry)
                key = core._node_key(current["name"], current["visit"])
                if (index["run_state"] != "RUNNING" or type(visit) is not int
                        or current != {"name": node, "visit": visit} or not step
                        or not index["nodes"][key].get("serves")):
                    raise UsageError("CONFIRM_OCCURRENCE_MISMATCH", "Expected the current served guarded occurrence.",
                                     field="node")
                core._require_confirmation_guard_host(store, index, program, run_input)
                core._check_confirmation_guard(
                    self._guard.authorize, node=node, visit=visit, step=step, menu=menu,
                    input_sha256=input_sha256, plan_sha256=plan_sha256, valid_for_ns=valid_for_ns)

    def _require_open(self):
        if self._closed:
            raise UsageError("CONFIRM_SESSION_CLOSED", "This host confirmation session has closed")

    def _current_wait(self, question_id):
        """Check the native occurrence before accepting any host UI event."""
        with self._translate():
            store = self._core.RunStore(self._cache)
            with store.lock():
                index = store.read_index()
                current = index["current"]
                actual = index["gate"]["question_id"]
                if (not isinstance(question_id, str) or not question_id or question_id != actual
                        or index["run_state"] != "WAITING_USER" or index["gate"]["state"] != "WAITING_USER"):
                    raise UsageError("GATE_MISMATCH", "This is not the current waiting question", field="question_id")
                record = store.read_json(store.gate_path(actual))
                if (record["question_id"] != question_id or record["node"] != current["name"]
                        or record["visit"] != current["visit"]):
                    raise UsageError("GATE_MISMATCH", "Native question occurrence does not match", field="question_id")
                window = record.get("confirmation_window")
                if window is not None and window["domain"] != self._clock.domain:
                    raise UsageError("CONFIRM_CLOCK_CAPABILITY_ERROR", "This host does not own the original clock domain",
                                     field="question_id")
                return window

    def inspect_input_offer(self, question_id):
        """Read the exact native input and witness after the Host authenticates the viewer."""
        with self._lock:
            self._require_open()
            return self._call(_engine.load("lib.native_input").inspect_offer, question_id)

    def mark_input_ready(self, question_id, *, host_input=None):
        """Acknowledge final input readiness, with the original witness when available."""
        with self._lock:
            self._require_open()
            return self._call(_engine.load("lib.native_input").ready, question_id, host_input=host_input)

    def submit_input(self, question_id, text, *, host_input=None):
        """Submit authenticated final text, including an explicit empty string."""
        with self._lock:
            self._require_open()
            return self._call(_engine.load("lib.native_input").submit, question_id, text, host_input=host_input)

    def end_input(self, question_id, *, reason, host_input=None):
        """Report no interface, human cancellation or a host-ended native input."""
        with self._lock:
            self._require_open()
            return self._call(_engine.load("lib.native_input").end, question_id, reason=reason, host_input=host_input)

    def _track_wait(self, question_id):
        if question_id:
            window = self._current_wait(question_id)
            if window is not None and self._question != question_id:
                self._question, self._deadline = question_id, None
                self._outcome = None

    def _native_pause_commit_basis(self, node):
        if self._guard is not None or type(node) is not str:
            return None
        store = self._core.RunStore(self._cache)
        with store.lock():
            if _engine.load("lib.stop_state").stop_fence(store.cache_dir) is not None:
                return None
            index = store.read_index()
            current = index["current"]
            if index["run_state"] != "RUNNING" or current["name"] != node:
                return None
            history = tuple(row["question_id"] for row in index["gate"]["history"])
            tickets = tuple(row["question_id"] for row in index["tickets"])
            return node, current["visit"], index["trace_id"], history, tickets

    def _interrupted_native_wait(self, basis, *, published, expected=None):
        node, visit, trace, previous_history, previous_tickets = basis
        core = self._core
        store = core.RunStore(self._cache)
        with store.lock():
            if _engine.load("lib.stop_state").stop_fence(store.cache_dir) is not None:
                return None
            index = store.read_index()
            if (index["run_state"] != "WAITING_USER" or index["current"] != {"name": node, "visit": visit}
                    or index["trace_id"] != trace):
                return None
            question = index["gate"]["question_id"]
            core._check_confirmation_question_id(question)
            history = tuple(row["question_id"] for row in index["gate"]["history"])
            tickets = tuple(row["question_id"] for row in index["tickets"])
            if (question in previous_history or question in previous_tickets
                    or history != previous_history + (question,) or tickets != previous_tickets + (question,)):
                return None
            gate = store.read_json(store.gate_path(question))
            window = gate.get("confirmation_window")
            if (window is None or window["domain"] != self._clock.domain or window["start_ns"] is not None
                    or gate.get("delivered_at") or gate.get("answered_at") or gate.get("guarded_confirmation")
                    or gate.get("conditional_reply") or gate["source"] != "sys_io_call"):
                return None
            core._require_timed_occurrence(index, gate)
            if store.exists_path(store.public_dir / f"menu.{question}.txt") != published:
                return None
            entry = core._catalog_entry(index, node)
            path = core._cache_path_for(store, index, entry, visit)
            raw_cache = store.read_bytes(path)
            native_cache_digest = core.sha256_bytes(raw_cache)
            cache = core.strict_loads(raw_cache.decode("utf-8"))
            last = (cache.get("continuations") or [cache])[-1]
            if (last["machine"].get("paused_gate") != question or last["machine"].get("trace_id") != index["trace_id"]
                    or last["payload"].get("status") != "PARTIAL"):
                return None
            ledger = core._read_ledger(store)
            pauses = [row for row in ledger if row.get("kind") == "pause" and row.get("question_id") == question]
            if (core.ledger_errors(ledger) or len(pauses) != 1
                    or (pauses[0]["node"], pauses[0]["visit"], pauses[0]["trace_id"]) != (node, visit, index["trace_id"])
                    or pauses[0]["cache_sha256"] != native_cache_digest
                    or index["nodes"][core._node_key(node, visit)]["cache_sha256"] != native_cache_digest):
                return None
            pin = (question, pauses[0]["entry_hash"], core._canonical_digest(gate))
            if expected == pin and self._question != question:
                self._question, self._deadline, self._outcome = question, None, None
            return pin

    def _observes_timed_pause(self, basis, payload_text):
        core = self._core
        payload = core.strict_loads(payload_text)
        if (not isinstance(payload, dict) or payload.get('status') != 'PARTIAL'
                or not isinstance(payload.get('gate'), dict) or payload['gate'].get('conditional_reply')):
            return False
        node, visit, trace, _, _ = basis
        store = core.RunStore(self._cache)
        with store.lock():
            index = store.read_index()
            if index['current'] != {'name': node, 'visit': visit} or index['trace_id'] != trace:
                return False
            program = core._load_routed_program(core._read_run_input(store))
            view = core._view_for(program, core._catalog_entry(index, node))
            if not view:
                return False
            calls = [step for step in view['steps'] if (step.get('sys') or {}).get('name') == 'sys.io.confirm']
            required = [gate for gate in view['gate_sources'] if gate['required']]
            return (len(calls) == len(required) == 1 and required[0]['source'] == 'sys_io_call'
                    and required[0]['step'] == calls[0]['key']
                    and core.confirm_timeout_policy.parse_timeout_argument(calls[0]['sys']['args']) is not None)

    def _commit_observed_pause(self, cache, basis, payload_text):
        native = _engine.load('lib.original_pause_owner')
        observer = _engine.load('lib.write_observation')
        node, visit, trace, _, _ = basis
        with native.originating(self._clock, node, visit, trace), observer.suboperation('node_commit', cache):
            observer.bind_request(node=node, agent_ticket=None, interpretation=False, payload_text=payload_text,
                                  original_sdk_timed_pause=1)
            try:
                return self._core.commit(cache, node, payload_text)
            except BaseException as error:
                try:
                    pin = native.capture(cache, basis, payload_text, observer.facts()['operation_id'])
                    if pin is not None:
                        self._original_pause = (basis, pin)
                except Exception as check_error:
                    error.add_note(f'Could not verify the original SDK pause intent: {check_error!r}')
                raise

    def recover_interrupted_confirmation(self):
        """Finish this live SDK owner's pre-index pause under the native opt-in policy.

        The original proposal is never submitted again. Return its native waiting
        view and leave the input clock disarmed until explicit readiness.
        """
        with self._lock:
            self._require_open()
            if self._original_pause is None:
                raise UsageError('CONFIRM_ORIGINAL_PAUSE_OWNER_REQUIRED', 'No original interrupted SDK pause belongs to this owner.')
            basis, pin = self._original_pause
            native = _engine.load('lib.original_pause_owner')
            policy = _engine.load('prepare_cache').resume_interrupted_policy()
            if policy.get('source') != 'explicit_env' or policy.get('enabled') is not True:
                raise UsageError('CONFIRM_ORIGINAL_PAUSE_POLICY_REQUIRED', 'Explicit original native recovery is disabled.')

            def serve_original(cache):
                with native.authorize(pin):
                    return self._core.serve(cache)

            result = self._call(serve_original)
            resume = result.get('resume') or {}
            if (resume.get('kind') != 'waiting_user' or resume.get('source') != pin.wait[0]
                    or not self._call(native.same_applied_evidence, pin)
                    or self._interrupted_native_wait(basis, published=True, expected=pin.wait) != pin.wait
                    or self._question != pin.wait[0]):
                raise UsageError('CONFIRM_ORIGINAL_PAUSE_EVIDENCE_CHANGED', 'The native recovery did not preserve this original wait.')
            self._original_pause = None
            return result

    def serve(self):
        with self._lock:
            self._require_open()
            result = self._call(self._core.serve)
            resume = result.get("resume") or {}
            if self._interrupted_wait is not None:
                (basis, original), self._interrupted_wait = self._interrupted_wait, None
                if resume.get("kind") == "waiting_user" and resume.get("source") == original[0]:
                    self._interrupted_native_wait(basis, published=True, expected=original)
            elif (self._outcome or {}).get("next") and resume.get("kind") == "waiting_user":
                self._track_wait(resume["source"])
            return result

    def commit(self, node, payload):
        payload_text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=True, allow_nan=False)
        with self._lock:
            self._require_open()
            if self._original_pause is not None:
                raise UsageError('CONFIRM_ORIGINAL_PAUSE_OWNER_REQUIRED', 'Recover the original SDK pause without another proposal.')
            self._interrupted_wait = None
            try:
                basis = self._native_pause_commit_basis(node)
            except Exception:
                basis = None  # The native operation still owns ordinary read failures.
            observe = False
            if basis is not None:
                try:
                    observe = self._observes_timed_pause(basis, payload_text)
                except Exception:
                    pass  # Native commit owns syntax, program and runtime diagnostics.
            try:
                result = (self._call(self._commit_observed_pause, basis, payload_text) if observe else
                          self._call(self._core.commit, node, payload_text))
            except BaseException as error:
                if basis is not None:
                    try:
                        observed = self._interrupted_native_wait(basis, published=False)
                        if observed is not None:
                            self._interrupted_wait = (basis, observed)
                    except Exception as check_error:
                        error.add_note(f"Could not verify the interrupted native wait: {check_error!r}")
                raise
            if result.get("status") == "WAITING_USER":
                self._track_wait((result.get("gate") or {}).get("question_id"))
            return result

    def mark_delivered(self, question_id):
        with self._lock:
            self._require_open()
            if self._current_wait(question_id) is not None:
                raise UsageError("CONFIRM_CLOCK_CAPABILITY_ERROR", "Timed delivery requires host input readiness",
                                 field="question_id")
            return self._call(self._core.mark_delivered, question_id)

    def inspect_guarded_browser_offer(self) -> dict | None:
        """Read the current protected menu for this owner after Host authentication."""
        with self._lock:
            self._require_open()
            if self._guard is None:
                return None
            return self._call(self._core._inspect_guarded_browser_offer)

    def mark_guarded_browser_ready(self, question_id, *, witness):
        """Record a separate readiness acknowledgment for the original protected menu."""
        with self._lock:
            self._require_open()
            if self._guard is None:
                raise UsageError("CONFIRM_HOST_INPUT_UNSUPPORTED", "This owner has no guarded browser input.")
            return self._call(self._core._mark_guarded_browser_ready, question_id, witness=witness)

    def answer_guarded_browser(self, question_id, answer, *, witness):
        """Submit an exact original row number after a matching ready acknowledgment."""
        with self._lock:
            self._require_open()
            if self._guard is None:
                raise UsageError("CONFIRM_HOST_INPUT_UNSUPPORTED", "This owner has no guarded browser input.")
            return self._call(self._core._answer_guarded_browser, question_id, answer, witness=witness)

    def mark_confirmation_ready(self, question_id):
        with self._joining_after():
            with self._lock:
                return self._mark_confirmation_ready_locked(question_id)

    def _mark_confirmation_ready_locked(self, question_id, *, host_input=None):
        self._require_open()
        if self._current_wait(question_id) is None or question_id != self._question:
            raise UsageError("CONFIRM_CLOCK_CAPABILITY_ERROR", "No eligible timed confirmation",
                             field="question_id")
        try:
            if host_input is None:
                result = self._call(self._core.mark_confirmation_ready, question_id)
            else:
                result = self._call(self._core._mark_owned_timed_ready, question_id, host_input=host_input)
            if result["status"] == "DELIVERED":
                self._deadline = int(result["deadline_ns"])
                if self._timer is None:
                    self._arm_timer()
            else:
                self._settle(result)
            return result
        except Exception as error:
            if getattr(error, "code", None) not in (
                "CONFIRM_HOST_INPUT_REQUIRED", "CONFIRM_HOST_INPUT_MISMATCH",
                "CONFIRM_HOST_INPUT_UNSUPPORTED", "RUN_STOPPED_BY_HUMAN",
            ):
                self._stop_after_failure(error, "Confirmation readiness or timer start failed.")
            raise

    def end_confirmation(self, question_id, *, reason):
        """Close the current native wait on a host cancel or unavailable input."""
        if reason not in ("cancelled", "no_interface"):
            raise UsageError("CONFIRM_END_REASON_INVALID", "Expected cancelled or no_interface", field="reason")
        with self._joining_after():
            with self._lock:
                return self._end_confirmation_locked(question_id, reason)

    def _end_confirmation_locked(self, question_id, reason):
        self._require_open()
        if question_id != self._question or self._current_wait(question_id) is None:
            raise UsageError("GATE_MISMATCH", "This host owns no such timed wait", field="question_id")
        try:
            result = self._call(self._core.end_confirmation, question_id, reason=reason)
        except Exception as error:
            if getattr(error, "code", None) not in (
                "GATE_MISMATCH", "CONFIRM_NOT_READY", "CONFIRM_ALREADY_READY",
                "CONFIRM_CLOCK_CAPABILITY_ERROR", "CONFIRM_OCCURRENCE_MISMATCH",
                "CONFIRM_DECISION_RECORDED",
            ):
                self._stop_after_failure(error, "The host could not end confirmation safely.")
            raise
        self._settle(result)
        return result

    def answer_gate(self, question_id, answer_text):
        with self._joining_after():
            with self._lock:
                self._require_open()
                window = self._current_wait(question_id)
                if window is not None and (question_id != self._question or self._deadline is None):
                    return {"status": "REJECTED", "run_state": "WAITING_USER", "question_id": question_id,
                            "errors": [{"code": "CONFIRM_NOT_READY", "message": "Host input is not ready."}]}
                try:
                    result = self._call(self._core.answer_gate, question_id, answer_text, by="host")
                except Exception as error:
                    if window is not None:
                        self._stop_after_failure(error, "Confirmation answer could not be recorded safely.")
                    raise
                if window is not None and result.get("run_state") != "WAITING_USER":
                    self._settle(result)
                return result

    def _arm_timer(self):
        remaining = self._deadline - self._clock.sample()
        # Bound the wait argument for platforms with a smaller native wait range.
        # The engine rechecks the integer deadline on every callback.
        delay = min(3600.0, max(1e-9, remaining / 1_000_000_000))
        token = object()
        worker = self._timer_factory(delay, lambda: self._on_timer(token))
        if not all(callable(getattr(worker, method, None))
                   for method in ("start", "cancel", "join", "is_alive")):
            raise TypeError("timer_factory must return a cancellable, joinable worker")
        if type(worker) is threading.Timer:
            worker.daemon = False
        self._timer = token, worker
        self._starting_timer = token
        try:
            worker.start()
        finally:
            self._starting_timer = None

    def _on_timer(self, token):
        with self._lock:
            if self._starting_timer is token:
                raise RuntimeError("Timer factory called its callback from start")
            if self._closed or self._timer is None or self._timer[0] is not token:
                return
            self._retire_timer(cancel=False)
            try:
                result = self._call(self._core.expire_confirmation, self._question)
                if result["status"] == "WAITING_USER":
                    self._arm_timer()
                else:
                    self._settle(result)
            except Exception as error:
                self._timer_error = error
                self._stop_after_failure(error, "Confirmation timer could not finish safely.")

    def _retire_timer(self, *, cancel=True):
        if self._timer is None:
            return
        _, worker = self._timer
        self._timer = None
        self._retired.append(worker)
        if cancel:
            worker.cancel()

    @contextmanager
    def _joining_after(self):
        try:
            yield
        finally:
            primary = sys.exception()
            try:
                self._join_retired()
            except Exception as join_error:
                if primary is None:
                    raise
                primary.add_note(f"Also failed to join a confirmation timer: {join_error!r}")

    def _join_retired(self):
        # The worker may still need _lock to complete. Never hold it while joining.
        with self._join_lock:
            while True:
                with self._lock:
                    if not self._retired:
                        return
                    worker = self._retired[0]
                try:
                    worker.join(5)
                except RuntimeError:
                    if type(worker) is not threading.Timer or worker.ident is not None:
                        raise
                    # A standard Timer rejected start before creating a thread.
                if worker.is_alive():
                    raise RuntimeError("Confirmation timer is still running after join")
                with self._lock:
                    self._retired.pop(0)

    def _settle(self, result):
        self._outcome = deepcopy(result)
        self._question = self._deadline = None
        self._retire_timer()

    def _close_locked(self, reason):
        self._closed = True
        try:
            if self._closing_result is None:
                result = self._call(self._core.terminate_run, kind="fatal", by="host", reason=reason)
                self._closing_result = deepcopy(result)
                if self._question is not None and self._outcome is None:
                    self._outcome = deepcopy(result)
            return deepcopy(self._closing_result)
        finally:
            self._question = self._deadline = None
            self._original_pause = None
            self._retire_timer()

    def _stop_after_failure(self, error, reason):
        try:
            self._close_locked(reason)
        except Exception as closing_error:
            error.add_note(f"Also failed to close the native session: {closing_error!r}")

    def close(self, reason="Confirmation host session ended."):
        """End a host session and synchronize all of its timer workers."""
        with self._joining_after():
            with self._lock:
                return self._close_locked(reason)

    def __enter__(self):
        with self._lock:
            self._require_open()
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.close()


class _PendingConfirmationAnswer:
    def __init__(self, proof):
        self.proof = proof
        self.result = None
        self.error = None


class OrderedTimedConfirmationSession(TimedConfirmationSession):
    """Opt-in before-lock arrival arbitration in one trusted local Host."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._arrival_lock = threading.Lock()
        self._arrival_question = None
        self._arrival_record = None
        self._arrival_ready = None
        self._pending_answer = None
        self._readiness_fenced = False

    def inspect_timed_confirmation_offer(self) -> dict | None:
        """Read the original timed menu and its witness without starting the wait.

        The embedding Host authenticates the viewer before calling this method.
        Use the same witness for readiness and the reply. Inspection does not
        start the clock, record delivery, or authorize any business action.
        """
        with self._lock:
            self._require_open()
            if self._arrival_question is None:
                return None
            return self._call(self._core._inspect_owned_timed_offer, self._arrival_question)

    def _track_ordering(self, question_id):
        window = self._current_wait(question_id)
        eligible = (window is not None and type(window.get("native_labels")) is dict
                    and self._guard is None and self._question == question_id)
        with self._arrival_lock:
            if question_id != self._arrival_question:
                self._arrival_question = question_id if eligible else None
                self._arrival_record = self._arrival_ready = None
                self._readiness_fenced = False

    def _track_wait(self, question_id):
        super()._track_wait(question_id)
        if question_id:
            self._track_ordering(question_id)

    def _ordered_ready_record(self, question_id):
        core = self._core
        store = core.RunStore(self._cache)
        with self._translate(), store.lock():
            index = store.read_index()
            record = core._timed_wait_record(store, index, question_id)
            core._require_timed_occurrence(index, record)
            window = record["confirmation_window"]
            if (window["domain"] != self._clock.domain or window["start_ns"] is None
                    or int(window["deadline_ns"]) != self._deadline or record.get("guarded_confirmation")
                    or record.get("conditional_reply") or not record.get("delivered_at")
                    or record["delivered_at"] != index["gate"]["delivered_at"]):
                raise UsageError("CONFIRM_OCCURRENCE_MISMATCH", "The original ready native wait changed.")
            return (index["trace_id"], question_id, record["node"], record["visit"]), record, core._canonical_digest(record)

    def mark_confirmation_ready(self, question_id, *, host_input=None):
        with self._joining_after():
            with self._lock:
                self._require_open()
                if question_id == self._question:
                    self._track_ordering(question_id)
                if host_input is not None and question_id != self._arrival_question:
                    raise UsageError("GATE_MISMATCH", "No such owned timed prompt", field="question_id")
                if question_id != self._arrival_question or self._arrival_ready is None:
                    result = self._mark_confirmation_ready_locked(question_id, host_input=host_input)
                    if question_id == self._arrival_question and result.get("status") == "DELIVERED":
                        try:
                            snapshot = self._ordered_ready_record(question_id)
                        except Exception as error:
                            self._stop_after_failure(error, "Confirmation readiness evidence changed.")
                            raise
                        with self._arrival_lock:
                            self._arrival_record = snapshot
                            self._arrival_ready = deepcopy(result)
                            self._readiness_fenced = False
                    return result
                if host_input is not None or self._arrival_record[1].get("host_input_binding") is not None:
                    self._call(self._core._verify_owned_timed_ready, question_id, host_input)
                pending, due = self._claim_arrival(only_when_due=True)
                if pending is not None:
                    return self._apply_arrival(pending)
                if due:
                    return self._finish_arrival_expiry()
                return deepcopy(self._arrival_ready)

    def _offer_arrival(self, question_id, text, host_input=None):
        with self._arrival_lock:
            if self._arrival_question is None:
                return ("LEGACY" if host_input is None else "CONFIRM_HOST_INPUT_UNSUPPORTED"), None
            if type(question_id) is not str or question_id != self._arrival_question:
                return "GATE_MISMATCH", None
            if self._readiness_fenced or self._arrival_record is None:
                return "CONFIRM_NOT_READY", None
            scope, record, gate_sha256 = self._arrival_record
            bound = record.get("host_input_binding")
            if bound is not None and host_input is None:
                return "CONFIRM_HOST_INPUT_REQUIRED", None
            if (bound is not None or host_input is not None) and not self._core._timed_witness_matches(host_input, bound):
                return "CONFIRM_HOST_INPUT_MISMATCH", None
            if self._pending_answer is not None:
                return "CONFIRM_REPLY_PENDING", None
            if not self._core._eligible_ordered_answer(record, text):
                return "CONFIRM_CHOICE_INVALID", None
            window = record["confirmation_window"]
            try:
                proof = self._clock._admit_ordered_answer(
                    scope=scope, gate_sha256=gate_sha256, text=text,
                    started_at=int(window["start_ns"]), deadline=int(window["deadline_ns"]),
                )
            except self._core.confirm_clock.ClockReadingError:
                self._readiness_fenced = True
                raise
            if proof is None:
                self._readiness_fenced = True
                return "LATE", None
            answer = _PendingConfirmationAnswer(proof)
            self._pending_answer = answer
            return "ADMITTED", answer

    def _claim_arrival(self, *, only_when_due=False):
        with self._arrival_lock:
            answer = self._pending_answer
            if only_when_due and answer is None and self._arrival_record is not None:
                try:
                    current = self._clock.sample()
                except self._core.confirm_clock.ClockReadingError:
                    self._readiness_fenced = True
                    raise
                if current < self._deadline:
                    return None, False
            self._pending_answer = None
            self._readiness_fenced = True
            return answer, True

    def _ordered_failure(self, code, question_id):
        return {"status": "REJECTED", "question_id": question_id,
                "errors": [{"code": code, "message": "No new input was admitted for this native wait."}]}

    def answer_gate(self, question_id, answer_text, *, host_input=None):
        """Submit input through the original menu's optional Host witness."""
        try:
            disposition, answer = self._offer_arrival(question_id, answer_text, host_input)
        except self._core.confirm_clock.ClockReadingError as error:
            # The clock cannot grant input authority. Preserve the existing
            # native fail-closed state even if expiry or close races this call.
            with self._joining_after():
                with self._lock:
                    self._stop_after_failure(error, "Ordered confirmation clock could not be read safely.")
                    return self._closing_result
        if disposition == "LEGACY":
            return super().answer_gate(question_id, answer_text)
        if disposition == "GATE_MISMATCH":
            raise UsageError("GATE_MISMATCH", "No such ordered native wait", field="question_id")
        if disposition not in ("ADMITTED", "LATE"):
            return self._ordered_failure(disposition, question_id)
        with self._joining_after():
            with self._lock:
                if disposition == "LATE":
                    if self._question != question_id or self._closed:
                        return self._ordered_failure("GATE_MISMATCH", question_id)
                    return self._finish_arrival_expiry()
                if answer.result is None and answer.error is None:
                    claimed, _ = self._claim_arrival()
                    if claimed is not answer:
                        raise RuntimeError("the original admitted input lost its settlement owner")
                    self._apply_arrival(answer)
                if answer.error is not None:
                    raise answer.error
                return deepcopy(answer.result)

    def _apply_arrival(self, answer):
        try:
            result = self._call(self._core._answer_admitted_confirmation, answer.proof)
        except Exception as error:
            answer.error = error
            self._stop_after_failure(error, "Admitted confirmation could not be recorded safely.")
            raise
        answer.result = result
        if any(row["code"] == "RUN_STOPPED_BY_HUMAN" for row in result.get("errors", [])):
            self._closing_result = deepcopy(result)
            self._closed = True
            self._settle(result)
        elif result.get("run_state") == "WAITING_USER":
            # A changed scope or unproven native response may never reopen
            # this admitted slot. Stop preserves the original refusal.
            self._close_locked("Admitted confirmation did not settle its original wait.")
        else:
            self._settle(result)
        return deepcopy(result)

    def _finish_arrival_expiry(self):
        try:
            result = self._call(self._core.expire_confirmation, self._question)
        except Exception as error:
            self._stop_after_failure(error, "Ordered confirmation expiry could not settle safely.")
            raise
        self._settle(result)
        return result

    def _on_timer(self, token):
        with self._lock:
            if self._starting_timer is token or self._arrival_question is None:
                return super()._on_timer(token)
            if self._closed or self._timer is None or self._timer[0] is not token:
                return
            self._retire_timer(cancel=False)
            try:
                answer, due = self._claim_arrival(only_when_due=True)
                if answer is not None:
                    self._apply_arrival(answer)
                elif due:
                    self._finish_arrival_expiry()
                else:
                    self._arm_timer()
            except Exception as error:
                self._timer_error = error
                self._stop_after_failure(error, "Ordered confirmation timer could not finish safely.")

    def end_confirmation(self, question_id, *, reason):
        with self._joining_after():
            with self._lock:
                if reason not in ("cancelled", "no_interface"):
                    raise UsageError("CONFIRM_END_REASON_INVALID", "Expected cancelled or no_interface", field="reason")
                if question_id == self._arrival_question and reason == "cancelled":
                    answer, _ = self._claim_arrival()
                    if answer is not None:
                        return self._apply_arrival(answer)
                return self._end_confirmation_locked(question_id, reason)

    def close(self, reason="Confirmation host session ended."):
        with self._joining_after():
            with self._lock:
                answer, _ = self._claim_arrival()
                if answer is not None:
                    self._apply_arrival(answer)
                return self._close_locked(reason)

    def _settle(self, result):
        with self._arrival_lock:
            self._readiness_fenced = True
        super()._settle(result)
