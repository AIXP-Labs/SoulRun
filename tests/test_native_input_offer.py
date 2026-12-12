"""Local native offer receipts from the same run and host, using synthetic data."""
from hashlib import sha256

import pytest

from conftest import write_json
from soulrun import SoulRunError
from test_native_input_select import CHANGE, KEEP, PROMPT, REFUSE, open_input as open_input_fixture

open_input = open_input_fixture


def raw_state(store, question_id):
    return (store.index_path.read_bytes(), store.gate_path(question_id).read_bytes(), store.evidence_path.read_bytes())


def native_attempt(core, store, question_id, kind):
    rows = core._read_ledger(store)
    assert not core.ledger_errors(rows)
    return [row for row in rows if row["kind"] == kind and row.get("question_id") == question_id]


def get_offer(owner, store, question_id, kind, options):
    before = raw_state(store, question_id)
    offer = owner.inspect_input_offer(question_id)
    assert offer == owner.inspect_input_offer(question_id)
    assert raw_state(store, question_id) == before
    expected = {"question": PROMPT, "kind": kind, "options": options}
    assert {key: offer[key] for key in expected} == expected
    menu = (store.public_dir/f"menu.{question_id}.txt").read_bytes()
    assert offer["menu"].encode("utf-8") == menu
    index = store.read_index()
    assert offer["witness"]["trace_id"] == index["trace_id"]
    assert (offer["witness"]["question_id"], offer["witness"]["node"], offer["witness"]["visit"]) == (
        question_id, index["current"]["name"], index["current"]["visit"])
    assert offer["witness"]["menu_sha256"] == sha256(menu).hexdigest()
    return offer["witness"]


def test_witnessed_explicit_empty_never_turns_draft_into_final(open_input, tmp_path):
    owner, core, store, result = open_input(kind="input", rows=(REFUSE,))
    qid = result["gate"]["question_id"]
    witness = get_offer(owner, store, qid, "input", [REFUSE])
    before = raw_state(store, qid)
    with pytest.raises(SoulRunError, match="INPUT_NOT_READY"):
        owner.submit_input(qid, "", host_input=witness)
    assert owner.answer_gate(qid, "")["errors"][0]["code"] == "INPUT_EXPLICIT_SUBMISSION_REQUIRED"
    assert raw_state(store, qid) == before

    ready = owner.mark_input_ready(qid, host_input=witness)
    assert ready["status"] == "DELIVERED"
    assert native_attempt(core, store, qid, "native_input_witness")[0]["witness"] == witness
    ready_state = raw_state(store, qid)
    assert owner.mark_input_ready(qid, host_input=witness) == ready
    with pytest.raises(SoulRunError, match="INPUT_HOST_INPUT_REQUIRED"):
        owner.mark_input_ready(qid)
    with pytest.raises(SoulRunError, match="INPUT_HOST_INPUT_REQUIRED"):
        owner.submit_input(qid, "")
    with pytest.raises(SoulRunError, match="INPUT_HOST_INPUT_REQUIRED"):
        owner.end_input(qid, reason="host_ended")
    assert owner.answer_gate(qid, "synthetic draft")["errors"][0]["code"] == "INPUT_EXPLICIT_SUBMISSION_REQUIRED"
    with pytest.raises(SoulRunError, match="INPUT_HOST_INPUT_MISMATCH"):
        owner.submit_input(qid, "", host_input={**witness, "visit": True})
    assert raw_state(store, qid) == ready_state

    settled = owner.submit_input(qid, "", host_input=witness)
    assert settled["status"] == "ANSWERED"
    native = owner.serve()["input_authority"]
    assert native["node_local_bindings"]["value"] == ""
    assert native["gate_answer"]["question_id"] == qid
    assert len(native_attempt(core, store, qid, "gate_answer")) == 1
    assert not store.read_index()["nodes"].get("Protected", {}).get("serves")
    with pytest.raises(SoulRunError, match="INPUT_OCCURRENCE_MISMATCH"):
        owner.submit_input(qid, "", host_input=witness)
    write_json(tmp_path/"empty-input.receipt.json", {
        "synthetic": True, "witness": witness, "result": native["node_local_bindings"], "settled": settled,
        "records": native_attempt(core, store, qid, "gate_answer"), "approved": False,
    })


@pytest.mark.parametrize("answer,value", [("2", "Change"), ("Outside", None)])
def test_exact_author_rows_and_witnessed_final_route(open_input, answer, value, tmp_path):
    owner, core, store, result = open_input(labels=("Keep", "Change"), rows=(KEEP, CHANGE, REFUSE))
    qid = result["gate"]["question_id"]
    witness = get_offer(owner, store, qid, "select", [KEEP, CHANGE, REFUSE])
    owner.mark_input_ready(qid, host_input=witness)
    prior = raw_state(store, qid)
    wrong = {**witness, "prompt_sha256": "0" * 64}
    with pytest.raises(SoulRunError, match="INPUT_HOST_INPUT_MISMATCH"):
        owner.submit_input(qid, answer, host_input=wrong)
    assert raw_state(store, qid) == prior
    settled = owner.submit_input(qid, answer, host_input=witness)
    if value is None:
        assert settled["status"] == "INPUT_UNAVAILABLE" and settled["reason"] == "invalid_choice"
        assert settled["next"]["node"] == owner.serve()["node"]["name"] == "Unavailable"
        event, = native_attempt(core, store, qid, "native_input_failure")
        assert event["host_input"] == witness and event["route"] == "Unavailable"
        assert not native_attempt(core, store, qid, "gate_answer")
    else:
        assert settled["status"] == "ANSWERED"
        assert owner.serve()["input_authority"]["node_local_bindings"]["value"] == value
        event, = native_attempt(core, store, qid, "gate_answer")
        assert event["chosen_intent"] is None
    assert not store.read_index()["nodes"].get("Protected", {}).get("serves")
    write_json(tmp_path/"select.receipt.json", {
        "synthetic": True, "witness": witness, "settled": settled, "event": event, "approved": False,
    })


@pytest.mark.parametrize("reason", ["cancelled", "host_ended", "no_interface"])
def test_witnessed_ending_keeps_original_route(open_input, reason):
    owner, core, store, result = open_input()
    qid = result["gate"]["question_id"]
    witness = get_offer(owner, store, qid, "select", [KEEP, REFUSE])
    if reason != "no_interface":
        owner.mark_input_ready(qid, host_input=witness)
    before = raw_state(store, qid)
    with pytest.raises(SoulRunError, match="INPUT_HOST_INPUT_MISMATCH"):
        owner.end_input(qid, reason=reason, host_input={**witness, "question_id": "q000-00000000"})
    assert raw_state(store, qid) == before
    ended = owner.end_input(qid, reason=reason, host_input=witness)
    assert ended["status"] == "INPUT_UNAVAILABLE" and ended["next"]["node"] == "Unavailable"
    event, = native_attempt(core, store, qid, "native_input_failure")
    assert event["reason"] == reason and event["host_input"] == witness
    assert not native_attempt(core, store, qid, "gate_answer")


@pytest.mark.parametrize("replacement", [None, b"", b"\xff", b"Altered menu."])
def test_unavailable_or_changed_published_offer_cannot_enable_input(open_input, replacement):
    owner, _, store, result = open_input()
    qid = result["gate"]["question_id"]
    witness = get_offer(owner, store, qid, "select", [KEEP, REFUSE])
    before = raw_state(store, qid)
    menu = store.public_dir/f"menu.{qid}.txt"
    original = menu.read_bytes()
    try:
        if replacement is None:
            menu.unlink()
        else:
            menu.write_bytes(replacement)
        with pytest.raises(SoulRunError, match="INPUT_HOST_INPUT_MISMATCH"):
            owner.inspect_input_offer(qid)
        with pytest.raises(SoulRunError, match="INPUT_HOST_INPUT_MISMATCH"):
            owner.mark_input_ready(qid, host_input=witness)
        assert raw_state(store, qid) == before
    finally:
        menu.write_bytes(original)


def test_drift_after_readiness_blocks_final_submission_and_end(open_input):
    owner, _, store, result = open_input()
    qid = result["gate"]["question_id"]
    witness = get_offer(owner, store, qid, "select", [KEEP, REFUSE])
    owner.mark_input_ready(qid, host_input=witness)
    menu = store.public_dir/f"menu.{qid}.txt"
    menu.write_bytes(menu.read_bytes() + b" Changed")
    before = raw_state(store, qid)
    with pytest.raises(SoulRunError, match="INPUT_HOST_INPUT_MISMATCH"):
        owner.submit_input(qid, "Keep", host_input=witness)
    with pytest.raises(SoulRunError, match="INPUT_HOST_INPUT_MISMATCH"):
        owner.end_input(qid, reason="host_ended", host_input=witness)
    assert raw_state(store, qid) == before


def test_old_local_ready_path_cannot_adopt_the_new_witness(open_input):
    owner, _, store, result = open_input()
    qid = result["gate"]["question_id"]
    witness = get_offer(owner, store, qid, "select", [KEEP, REFUSE])
    owner.mark_input_ready(qid)
    before = raw_state(store, qid)
    with pytest.raises(SoulRunError, match="INPUT_HOST_INPUT_MISMATCH"):
        owner.inspect_input_offer(qid)
    with pytest.raises(SoulRunError, match="INPUT_HOST_INPUT_MISMATCH"):
        owner.mark_input_ready(qid, host_input=witness)
    with pytest.raises(SoulRunError, match="INPUT_HOST_INPUT_MISMATCH"):
        owner.submit_input(qid, "Keep", host_input=witness)
    assert raw_state(store, qid) == before
    assert owner.submit_input(qid, "Keep")["status"] == "ANSWERED"


def test_readiness_interruption_retries_only_with_original_witness(open_input, monkeypatch):
    owner, core, store, result = open_input()
    qid = result["gate"]["question_id"]
    witness = get_offer(owner, store, qid, "select", [KEEP, REFUSE])
    append = core._ledger_append

    def interrupt(store_arg, index, event):
        if event["kind"] == "native_input_witness":
            raise OSError("synthetic witness receipt interruption")
        return append(store_arg, index, event)

    with monkeypatch.context() as patch:
        patch.setattr(core, "_ledger_append", interrupt)
        with pytest.raises(OSError, match="synthetic"):
            owner.mark_input_ready(qid, host_input=witness)
    assert owner.inspect_input_offer(qid)["witness"] == witness
    before = raw_state(store, qid)
    with pytest.raises(SoulRunError, match="INPUT_HOST_INPUT_REQUIRED"):
        owner.mark_input_ready(qid)
    assert raw_state(store, qid) == before
    assert owner.mark_input_ready(qid, host_input=witness)["status"] == "DELIVERED"
    assert len(native_attempt(core, store, qid, "native_input_witness")) == 1
    assert owner.submit_input(qid, "Keep", host_input=witness)["status"] == "ANSWERED"


def test_host_end_interruption_preserves_witness_without_ready(open_input, monkeypatch):
    owner, core, store, result = open_input()
    qid = result["gate"]["question_id"]
    witness = get_offer(owner, store, qid, "select", [KEEP, REFUSE])

    def interrupt(*_):
        raise OSError("synthetic final index interruption")

    with monkeypatch.context() as patch:
        patch.setattr(core, "_write_index", interrupt)
        with pytest.raises(OSError, match="synthetic"):
            owner.end_input(qid, reason="no_interface", host_input=witness)
    before = raw_state(store, qid)
    with pytest.raises(SoulRunError, match="INPUT_HOST_INPUT_REQUIRED"):
        owner.end_input(qid, reason="no_interface")
    assert raw_state(store, qid) == before
    assert owner.end_input(qid, reason="no_interface", host_input=witness)["reason"] == "no_interface"
    assert len(native_attempt(core, store, qid, "native_input_failure")) == 1


def test_removing_ready_binding_does_not_restore_legacy_submit(open_input):
    owner, _, store, result = open_input()
    qid = result["gate"]["question_id"]
    witness = get_offer(owner, store, qid, "select", [KEEP, REFUSE])
    owner.mark_input_ready(qid, host_input=witness)
    path = store.gate_path(qid)
    tampered = store.read_json(path)
    del tampered["native_input_host_binding"]
    write_json(path, tampered)
    before = raw_state(store, qid)
    with pytest.raises(SoulRunError, match="INPUT_EVIDENCE_CHANGED"):
        owner.submit_input(qid, "Keep")
    assert raw_state(store, qid) == before


def test_rewritten_ready_timestamp_cannot_change_the_original_wait(open_input):
    owner, _, store, result = open_input()
    qid = result["gate"]["question_id"]
    witness = get_offer(owner, store, qid, "select", [KEEP, REFUSE])
    owner.mark_input_ready(qid, host_input=witness)
    path = store.gate_path(qid)
    tampered = store.read_json(path)
    del tampered["native_input_ready_at"]
    write_json(path, tampered)
    before = raw_state(store, qid)
    with pytest.raises(SoulRunError, match="INPUT_EVIDENCE_CHANGED"):
        owner.mark_input_ready(qid, host_input=witness)
    assert raw_state(store, qid) == before


def test_rewritten_terminal_gate_cannot_drop_an_original_witness(open_input, monkeypatch):
    owner, core, store, result = open_input()
    qid = result["gate"]["question_id"]
    witness = get_offer(owner, store, qid, "select", [KEEP, REFUSE])

    def interrupt(*_):
        raise OSError("synthetic final index interruption")

    with monkeypatch.context() as patch:
        patch.setattr(core, "_write_index", interrupt)
        with pytest.raises(OSError, match="synthetic"):
            owner.end_input(qid, reason="no_interface", host_input=witness)
    path = store.gate_path(qid)
    tampered = store.read_json(path)
    del tampered["native_input_failure"]["host_input"]
    write_json(path, tampered)
    before = raw_state(store, qid)
    with pytest.raises(SoulRunError, match="INPUT_EVIDENCE_CHANGED"):
        owner.end_input(qid, reason="no_interface")
    assert raw_state(store, qid) == before
