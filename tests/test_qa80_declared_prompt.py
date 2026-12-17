"""Paired contrast to the unrelated hard-coded title in the review fixture."""
import pytest

from test_refusal_and_typed_input import TAIL, TEXT, WORK, complete, current, start
from test_same_node_gate_sources import open_menu, proposal


@pytest.mark.parametrize("title", ["What should change?", "Save the note?"])
def test_only_the_declared_title_receives_the_original(soulrun, agent, title):
    graph = {"Ask": {"next": ["Save"]}, **TAIL}
    graph["Save"] = {"next": ["Declined"]}
    functions = {"Ask": {"step1": "sys.io.input('What should change?') -> request", "step2": "Return the exact request.",
                         "output_mapping": "request"}, **WORK}
    core, store = start(soulrun, agent, graph, functions, ["Ask", "Save"])
    path = store.cache_dir
    p = proposal(core.serve(path), 0, title, "describe")
    p.update(output="Waiting.", user_summary="Waiting.")
    p["gate"].update(closing="Choose one.", recommendation="describe",
                     explanation="Saving writes one file.", advice="Read it first.")
    q = open_menu(core, store, p)
    before = store.evidence_path.read_bytes()
    answer = core.answer_gate(path, q, TEXT)
    if title != "What should change?":
        assert answer["status"] == "REJECTED" and answer["errors"][0]["code"] == "HUMAN_REPLY_BINDING_INVALID"
        assert store.evidence_path.read_bytes() == before
        assert not store.read_json(store.gate_path(q)).get("answered_at")
        assert store.read_index()["tickets"][0]["state"] == "READY"
        return
    assert answer["status"] == "ANSWERED"
    auth = core.serve(path)["input_authority"]
    assert auth["gate_answer"]["answer_text_original"] == TEXT
    assert auth["gate_answer"]["resolution_kind"] == "free_text"
    assert auth["gate_answer"]["chosen_intent"] is None
    assert auth["node_local_bindings"]["request"] == TEXT
    assert complete(core, store, output=auth["node_local_bindings"]["request"])["status"] == "COMMITTED"
    assert current(core, store) == "Save"
    assert core.answer_gate(path, q, TEXT)["status"] == "REJECTED"
