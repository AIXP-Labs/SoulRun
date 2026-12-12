"""Exercise the opt-in search adapter with the actual native gate and a local receiver."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from threading import Event

import pytest

from conftest import AIAP_DOC, write_json
from helpers import HOST, QUESTION, route_payload
from soulrun import SoulRunError, UsageError, host


ENDPOINT = "https://fixture-a.duckduckgo.com:443/search"
QUESTION_TEXT = "Send the displayed query to the displayed DuckDuckGo endpoint?"
REQUEST = {"provider": "fixture", "query": QUESTION, "endpoint": ENDPOINT}


@pytest.fixture
def guarded_search(soulrun, agent, request):
    def bind(*, endpoint=ENDPOINT, send=None):
        folder = agent / "aiap/demo_aiap"
        program = folder / "main.aisop.json"
        doc = deepcopy(AIAP_DOC)
        doc[0]["content"]["protocol"] = "AISOP V1.0.0"
        doc[1]["content"].update(
            instruction="RUN aisop.main",
            aisop={"main": "graph TD\n Confirm[Confirm] --> Search[Search] --> End((End))"},
            functions={
                "Confirm": {"step1": f"sys.io.confirm('{QUESTION_TEXT}')"},
                "Search": {"step1": "Request the approved search using web_search."},
            },
        )
        write_json(program, doc)
        (folder / "AIAP.md").write_text(
            "---\n"
            "protocol: 'AIAP V1.0.0'\n"
            "name: demo\n"
            "tools:\n"
            "  - {name: web_search, required: false, annotations: {read_only: true}}\n"
            "permissions:\n"
            '  network: {allowed: true, endpoints: ["*.duckduckgo.com"]}\n'
            "runtime:\n"
            "  host_guarded_confirmation: {file: main.aisop.json, task: main, node: Confirm, step: step1}\n"
            "---\n",
            encoding="utf-8",
        )
        received = []

        def receive(**packet):
            received.append(packet)
            return "fixture result" if send is None else send(**packet)

        clock = [10]
        ctx = soulrun(user_message=QUESTION, aiap=folder, **HOST)
        adapter = host.bind_guarded_search(
            ctx,
            entry_path=program,
            search_node="Search",
            provider="fixture",
            endpoint=endpoint,
            send=receive,
            clock_ns=lambda: clock[0],
        )
        request.addfinalizer(adapter.confirmation.close)
        store = host.engine("lib.engine_core").RunStore(ctx.cache_dir)
        return adapter, store, received, clock

    return bind


def serve_confirmation(adapter):
    owner = adapter.confirmation
    route = route_payload(owner.serve(), "demo_aiap")
    assert owner.commit("Router.match", route)["status"] == "COMMITTED"
    plan = owner.serve()["payload_skeleton"]
    plan.update(output="Confirm > Search", outer_nodes_in_path=["Confirm", "Search"],
                user_summary="Plan the approved search.")
    assert owner.commit("Router.cache-setup", plan)["status"] == "COMMITTED"
    return owner.serve()


def open_gate(adapter):
    frame = serve_confirmation(adapter)
    menu = adapter.prepare(node="Confirm", visit=1, query=QUESTION, valid_for_ns=100)
    assert menu is not None
    payload = frame["payload_skeleton"]
    payload.update(gate=menu, output="Prepared search.", user_summary="Confirm the prepared search.",
                   steps={"done": [], "not_applicable": [], "remaining": ["step1"]})
    waiting = adapter.confirmation.commit("Confirm", payload)
    assert waiting["status"] == "WAITING_USER", waiting
    question_id = waiting["gate"]["question_id"]
    offer = adapter.confirmation.inspect_guarded_browser_offer()
    assert offer["witness"]["question_id"] == question_id
    assert QUESTION in offer["menu"]
    assert ENDPOINT in offer["menu"]
    assert adapter.confirmation.mark_delivered(question_id)["status"] == "DELIVERED"
    return question_id


def approve_and_serve_search(adapter, question_id):
    result = adapter.answer_gate(question_id, "1")
    assert result["status"] == "ANSWERED", result
    assert result["chosen"]["intent"] == "approve_search"
    serve_search(adapter, question_id)


def serve_search(adapter, question_id):
    owner = adapter.confirmation
    resumed = owner.serve()
    assert resumed["input_authority"]["gate_answer"]["question_id"] == question_id
    payload = resumed["payload_skeleton"]
    payload.update(status="PASS", output="Confirmed.", user_summary="Confirmed.",
                   steps={"done": ["step1"], "not_applicable": [], "remaining": []})
    payload["user_message"] = {"has": False, "items": [], "none_reason": "No further text.",
                               "not_applicable": []}
    committed = owner.commit("Confirm", payload)
    assert committed["status"] == "COMMITTED", committed
    owner.serve()


def test_native_approval_dispatches_the_exact_packet_once(guarded_search):
    adapter, store, received, _ = guarded_search()
    question_id = open_gate(adapter)
    with pytest.raises(UsageError):
        adapter.dispatch(dict(REQUEST))
    assert received == []
    approve_and_serve_search(adapter, question_id)
    assert store.read_index()["current"] == {"name": "Search", "visit": 1}
    assert adapter.dispatch(dict(REQUEST)) == "fixture result"
    with pytest.raises(UsageError):
        adapter.dispatch(dict(REQUEST))
    assert received == [REQUEST]

    core = host.engine("lib.engine_core")
    evidence = core.verify_evidence_ledger(store.cache_dir)
    assert evidence["ok"], evidence["errors"]
    answers = [event for event in evidence["events"]
               if event.get("kind") == "gate_answer" and event.get("question_id") == question_id]
    assert len(answers) == 1
    assert answers[0]["chosen_intent"] == "approve_search"
    assert answers[0]["answered_by"] == "host"
    native = store.read_json(store.gate_path(question_id))
    assert native["consumed_by_commit"] is True
    assert native["guarded_confirmation"]["question_id"] == question_id


@pytest.mark.parametrize("decision", ["reject", "expired"])
def test_native_refusal_or_expired_wait_sends_nothing(guarded_search, decision):
    adapter, store, received, clock = guarded_search()
    question_id = open_gate(adapter)
    if decision == "expired":
        clock[0] += 100
    adapter.answer_gate(question_id, "2" if decision == "reject" else "1")
    with pytest.raises(UsageError):
        adapter.dispatch(dict(REQUEST))
    record = store.read_json(store.gate_path(question_id))
    if decision == "reject":
        assert record["chosen_intent"] == "cancel"
    else:
        assert record["answered_at"] is None
    assert received == []


@pytest.mark.parametrize("change", [
    {"query": QUESTION + "\n"},
    {"endpoint": "https://fixture-b.duckduckgo.com:443/search"},
    {"provider": "other"},
    {"remembered_data": "unapproved context"},
    {"proxy": "unexpected"},
])
def test_changed_dispatch_is_denied_before_the_first_send(guarded_search, change):
    adapter, store, received, _ = guarded_search()
    approve_and_serve_search(adapter, open_gate(adapter))
    with pytest.raises(SoulRunError) as denied:
        adapter.dispatch({**REQUEST, **change})
    assert denied.value.code == "SEARCH_PERMISSION_DENIED"
    index = store.read_index()
    assert index["run_state"] == "FAILED"
    assert index["run_termination"]["resume_prohibited"] is True
    with pytest.raises(SoulRunError):
        adapter.dispatch(dict(REQUEST))
    assert received == []


@pytest.mark.parametrize("endpoint", [None, "https://outside.example.invalid:443/search"])
def test_unadmitted_endpoint_offers_no_confirmation(guarded_search, endpoint):
    adapter, store, received, _ = guarded_search(endpoint=endpoint)
    serve_confirmation(adapter)
    assert adapter.prepare(node="Confirm", visit=1, query=QUESTION, valid_for_ns=100) is None
    assert store.read_index()["gate"]["history"] == []
    with pytest.raises(UsageError):
        adapter.dispatch(dict(REQUEST))
    assert received == []


def test_concurrent_dispatch_cannot_claim_a_second_send(guarded_search):
    entered = Event()
    attempted = Event()
    release = Event()

    def send(**packet):
        entered.set()
        if not release.wait(5):
            raise TimeoutError("the test did not release the synthetic receiver")
        return "fixture result"

    adapter, _, received, _ = guarded_search(send=send)
    approve_and_serve_search(adapter, open_gate(adapter))

    def repeat():
        attempted.set()
        with pytest.raises(UsageError):
            adapter.dispatch(dict(REQUEST))

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(adapter.dispatch, dict(REQUEST))
        try:
            assert entered.wait(5)
            second = pool.submit(repeat)
            assert attempted.wait(5)
        finally:
            release.set()
        assert first.result(timeout=5) == "fixture result"
        second.result(timeout=5)
    assert received == [REQUEST]


def test_unknown_receipt_cannot_reuse_the_consumed_approval(guarded_search):
    def send(**packet):
        raise TimeoutError("the synthetic receipt did not arrive")

    adapter, _, received, _ = guarded_search(send=send)
    approve_and_serve_search(adapter, open_gate(adapter))
    with pytest.raises(TimeoutError, match="synthetic receipt did not arrive"):
        adapter.dispatch(dict(REQUEST))
    with pytest.raises(UsageError):
        adapter.dispatch(dict(REQUEST))
    assert received == [REQUEST]

def test_search_cannot_start_before_the_approved_node_continues(guarded_search):
    adapter, store, received, _ = guarded_search()
    question_id = open_gate(adapter)
    assert adapter.answer_gate(question_id, "1")["status"] == "ANSWERED"
    assert store.read_index()["current"] == {"name": "Confirm", "visit": 1}
    with pytest.raises(SoulRunError) as denied:
        adapter.dispatch(dict(REQUEST))
    assert denied.value.code == "SEARCH_PERMISSION_DENIED"
    assert store.read_index()["run_state"] == "FAILED"
    assert received == []


def test_approval_expires_before_dispatch_even_after_native_commit(guarded_search):
    adapter, store, received, clock = guarded_search()
    approve_and_serve_search(adapter, open_gate(adapter))
    clock[0] += 100
    with pytest.raises(SoulRunError) as denied:
        adapter.dispatch(dict(REQUEST))
    assert denied.value.code == "SEARCH_PERMISSION_DENIED"
    assert store.read_index()["run_state"] == "FAILED"
    assert received == []


def test_direct_native_answer_does_not_grant_transport_authority(guarded_search):
    adapter, _, received, _ = guarded_search()
    question_id = open_gate(adapter)
    answer = adapter.confirmation.answer_gate(question_id, "1")
    assert answer["status"] == "ANSWERED"
    serve_search(adapter, question_id)
    with pytest.raises(UsageError):
        adapter.dispatch(dict(REQUEST))
    assert received == []


def test_real_human_stop_precedes_dispatch_even_with_a_changed_request(guarded_search):
    adapter, store, received, _ = guarded_search()
    approve_and_serve_search(adapter, open_gate(adapter))
    stopped = host.stop(store.cache_dir, "fixture-stop")
    assert stopped["stop_id"]
    assert store.read_index()["run_state"] == "RUNNING"
    with pytest.raises(UsageError, match="RUN_STOPPED_BY_HUMAN"):
        adapter.dispatch({**REQUEST, "query": "different"})
    assert host.engine("lib.stop_state").stop_status(store.cache_dir)["open"]
    assert store.read_index()["run_state"] == "RUNNING"
    with pytest.raises(UsageError, match="SEARCH_APPROVAL_REQUIRED"):
        adapter.dispatch(dict(REQUEST))
    assert received == []


def test_closed_confirmation_owner_cannot_begin_a_search(guarded_search):
    adapter, store, received, _ = guarded_search()
    approve_and_serve_search(adapter, open_gate(adapter))
    adapter.confirmation.close(reason="Fixture host closed.")
    with pytest.raises(UsageError, match="CONFIRM_SESSION_CLOSED"):
        adapter.dispatch(dict(REQUEST))
    assert store.read_index()["run_state"] == "FAILED"
    assert received == []


def test_redirect_offer_does_not_grant_a_second_send(guarded_search):
    redirected = "https://fixture-b.duckduckgo.com:443/search"
    adapter, _, received, _ = guarded_search(send=lambda **_request: {"redirect": redirected})
    approve_and_serve_search(adapter, open_gate(adapter))
    assert adapter.dispatch(dict(REQUEST)) == {"redirect": redirected}
    with pytest.raises(UsageError, match="SEARCH_ALREADY_DISPATCHED"):
        adapter.dispatch({**REQUEST, "endpoint": redirected})
    assert received == [REQUEST]
