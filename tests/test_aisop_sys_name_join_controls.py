"""A confirmed registered name cannot absorb a forbidden join control."""
import pytest

from conftest import write_json
from soulrun import host
from test_external_document_metadata import _program
from test_native_node_inline_loading import route_with_host


@pytest.mark.parametrize("step", [
    "sys.io.con\u200cfirm('Question?')",
    "sys.io.confirm\u200d('Question?')",
    "sys.io.pr\u200dint('Original value')",
    "sys.io.confirm \u200c ('Question?')",
])
def test_registered_join_controls_leave_bare_root_statically_rejected(soulrun, agent, tmp_path, step):
    folder = agent / "aiap/demo_aiap"
    body = _program("Work")
    body[0]["content"]["protocol"] = "AISOP V1.0.0"
    body[1]["content"]["functions"]["Work"]["step1"] = step
    write_json(folder / "main.aisop.json", body)
    _, store = route_with_host(soulrun, folder, tmp_path, False)
    index = store.read_index()
    assert index["run_state"] == "FAILED" and index["current"]["name"] == "Router.match"
    assert "Work" not in index["nodes"] and not index["gate"]["history"]
    assert any(row["severity"] == "FATAL" and "join controls" in row["detail"] for row in index["program"]["checks"])


def test_join_controls_in_quoted_data_remain_literal():
    parser = host.engine("lib.aisop_parse")
    text = "sys.io.confirm('Question \u200c with original \u200d data?')"
    result = parser.parse_sys_call(text,"AISOP V1.0.0")
    assert result["args"] == "'Question \u200c with original \u200d data?'"
