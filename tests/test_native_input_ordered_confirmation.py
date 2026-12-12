"""Use both opt-ins in one local run with a synthetic refusal and no side effect."""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path

import pytest

from conftest import AIAP_DOC, write_json
from helpers import QUESTION, route_payload
from soulrun import SoulRunError, host
from test_native_input_select import PROMPT as INPUT_PROMPT, REFUSE
from test_timed_confirmation_retry import MENU as CONFIRM_MENU, PROMPT as CONFIRM_PROMPT, Timer


def open_gate(owner, node, prompt_rows):
    frame = owner.serve()
    assert frame["node"]["name"] == node
    proposal = frame["payload_skeleton"]
    proposal.update(status="PARTIAL", output="Await the native response.", user_summary="Local synthetic control.",
                    steps={"done": [], "not_applicable": [], "remaining": ["step1"]}, gate=deepcopy(prompt_rows))
    opened = owner.commit(node, proposal)
    assert opened["status"] == "WAITING_USER", opened
    return opened["gate"]["question_id"]


@pytest.mark.parametrize("witnessed", [False, True], ids=["local", "exact-menu-witness"])
def test_empty_native_input_then_ordered_timed_refusal(soulrun, agent, tmp_path, witnessed):
    package = agent/"aiap/demo_aiap"
    graph = {
        "Read": {"next": ["Confirm"]}, "Confirm": {"next": ["Protected"]},
        "Protected": {"next": ["End"]}, "Rejected": {"next": ["End"]}, "End": {},
    }
    functions = {
        "Read": {"step1": f"sys.io.input({INPUT_PROMPT!r}) -> value"},
        "Confirm": {"step1": f"sys.io.confirm({CONFIRM_PROMPT!r}, options=['Accept this record'], timeout=0.125) -> choice",
                    "on_error": {"confirm_rejected": "Rejected"}},
        "Protected": {"step1": "sys.io.print('The synthetic reject must leave this unserved.')"},
        "Rejected": {"step1": "sys.io.print('Observe the native refusal locally only.')"},
    }
    program = deepcopy(AIAP_DOC)
    program[0]["content"].update(protocol="AISOP V1.0.0", flow_format="jsonflow")
    program[1]["content"].update(instruction="RUN aisop.main", aisop={"main": graph}, functions=functions)
    write_json(package/"main.aisop.json", program)
    ctx = soulrun(user_message=QUESTION, aiap=package, agent_dir=agent, aisp_dir=agent/"aisp",
                     session_id="native-input-confirmation-cross", channel="cli", model="fixture",
                     soulrun_cache_dir=tmp_path/"cache", host_tools={"agent": False})
    clock = [1_000_000_000]
    timers = []

    def make_timer(delay, callback):
        assert delay > 0
        timer = Timer(callback)
        timers.append(timer)
        return timer

    with host.bind_timed_confirmation(ctx, clock_ns=lambda: clock[0], timer_factory=make_timer,
                                      native_input=True, ordered_ingress=True) as owner:
        core = host.engine("lib.engine_core")
        store = core.RunStore(Path(ctx.cache_dir))
        assert owner.commit("Router.match", route_payload(owner.serve(), "demo_aiap"))["status"] == "COMMITTED"
        plan = owner.serve()["payload_skeleton"]
        plan.update(output="Read > Confirm > Protected", outer_nodes_in_path=["Read", "Confirm", "Protected"],
                    user_summary="Plan the local input and timed confirmation.")
        assert owner.commit("Router.cache-setup", plan)["status"] == "COMMITTED"

        input_menu = deepcopy(CONFIRM_MENU)
        input_menu.update(question=INPUT_PROMPT, options=[REFUSE], recommendation="cancel")
        read_qid = open_gate(owner, "Read", input_menu)
        assert not timers
        if witnessed:
            assert owner.inspect_timed_confirmation_offer() is None
        assert owner.mark_input_ready(read_qid)["status"] == "DELIVERED"
        assert owner.submit_input(read_qid, "")["status"] == "ANSWERED"
        resumed = owner.serve()
        assert resumed["resume"]["source"] == read_qid
        assert resumed["input_authority"]["node_local_bindings"]["value"] == ""
        payload = resumed["payload_skeleton"]
        payload.update(status="PASS", output={"value": ""}, user_summary="Read the explicit empty input.",
                       steps={"done": ["step1"], "not_applicable": [], "remaining": []},
                       user_message={"has": False, "items": [], "none_reason": "Local observation.", "not_applicable": []})
        committed = owner.commit("Read", payload)
        assert committed["status"] == "COMMITTED", committed
        read_file = store.gate_path(read_qid)
        read_bytes = read_file.read_bytes()
        assert store.read_json(read_file)["consumed_by_commit"]

        confirm_qid = open_gate(owner, "Confirm", CONFIRM_MENU)
        assert read_qid != confirm_qid and owner.question_id == confirm_qid
        confirm_file = store.gate_path(confirm_qid)
        assert store.read_json(confirm_file)["question"] == CONFIRM_PROMPT
        before = confirm_file.read_bytes()
        with pytest.raises(SoulRunError, match="INPUT_OCCURRENCE_MISMATCH"):
            owner.submit_input(read_qid, "")
        with pytest.raises(SoulRunError, match="INPUT_HOST_REQUIRED"):
            owner.submit_input(confirm_qid, "")
        assert confirm_file.read_bytes() == before
        kwargs = {}
        if witnessed:
            offer = owner.inspect_timed_confirmation_offer()
            menu_raw = (store.public_dir/f"menu.{confirm_qid}.txt").read_bytes()
            assert offer["menu"].encode("utf-8") == menu_raw
            witness = offer["witness"]
            assert witness == {"trace_id": store.read_index()["trace_id"], "question_id": confirm_qid,
                               "node": "Confirm", "visit": 1, "menu_sha256": sha256(menu_raw).hexdigest()}
            kwargs = {"host_input": witness}
        assert owner.answer_gate(confirm_qid, "2", **kwargs)["errors"][0]["code"] == "CONFIRM_NOT_READY"
        ready = owner.mark_confirmation_ready(confirm_qid, **kwargs)
        assert len(timers) == 1 and timers[0].is_alive()
        if witnessed:
            stale_witness = dict(kwargs["host_input"], question_id=read_qid)
            rejected = owner.answer_gate(confirm_qid, "2", host_input=stale_witness)
            assert rejected["errors"][0]["code"] == "CONFIRM_HOST_INPUT_MISMATCH"
        clock[0] = int(ready["deadline_ns"]) - 1
        refusal = owner.answer_gate(confirm_qid, "2", **kwargs)
        assert refusal["status"] == "REJECTED_BY_USER", refusal
        assert not timers[0].is_alive()
        assert read_file.read_bytes() == read_bytes
        confirm_record = store.read_json(confirm_file)
        assert confirm_record["question_id"] == confirm_qid and confirm_record["question"] == CONFIRM_PROMPT
        assert confirm_record["chosen_intent"] == "cancel"
        assert confirm_record["confirmation_window"]["decision_ns"] == str(clock[0])
        original_refusal = confirm_file.read_bytes()
        assert owner.answer_gate(confirm_qid, "2", **kwargs)["status"] == "REJECTED"
        assert confirm_file.read_bytes() == original_refusal

        frame = owner.serve()
        assert frame["node"] is None and frame["run"]["state"] == "ABANDONED"
        report = refusal["confirmation_failure_report"]
        assert frame["confirmation_failure_report"] == report
        assert report["question_id"] == confirm_qid and report["source_node"] == "Confirm"
        assert report["handler_node"] == "Rejected" and report["route_source"] == "exact_type"
        assert report["error_type"] == "confirm_rejected" and report["authority"] == "none"
        assert report["gate_sha256"] == sha256(original_refusal).hexdigest()
        assert owner.inspect_failure_route()["applied"] is False
        assert not any(store.read_index()["nodes"].get(node, {}).get("serves")
                       for node in ("Protected", "Rejected"))
        ledger = core._read_ledger(store)
        assert not core.ledger_errors(ledger)
        decisions = [row for row in ledger if row["kind"] == "gate_answer"]
        assert [(row["question_id"], row["resolution_kind"], row["chosen_intent"]) for row in decisions] == [
            (read_qid, "free_text", None),
            (confirm_qid, "cancel", "cancel"),
        ]
        write_json(tmp_path/"synthetic-cross-receipt.json", {
            "synthetic": True, "input_qid": read_qid, "confirm_qid": confirm_qid,
            "selected_input": store.read_json(read_file)["native_input_result"]["value"],
            "refusal": refusal, "ready": ready, "route": report, "witnessed": witnessed,
            "approvals": sum(row["resolution_kind"] == "chosen" for row in decisions),
            "decisions": decisions, "protected_served": False,
        })
