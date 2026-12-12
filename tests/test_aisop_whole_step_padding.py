"""Legacy-prose classification cannot hide malformed AISOP SYS padding."""
import pytest

from conftest import write_json
from soulrun import host
from test_external_document_metadata import _program
from test_native_node_inline_loading import route_with_host


@pytest.mark.parametrize("step", [
    "\ufeff sys.io.confirm('Question?')",
    "\u0085\u00a0\ufeff sys.io.confirm('Question?')",
    "sys.io.confirm('Question?') -> receiver\u0085",
    "[ASSERT] Earlier executed | \ufeff sys.io.confirm('Question?')",
])
def test_registered_whole_call_rejects_bad_outer_padding(soulrun, agent, tmp_path, step):
    folder = agent / "aiap/demo_aiap"
    body = _program("Work")
    body[0]["content"]["protocol"] = "AISOP V1.0.0"
    body[1]["content"]["functions"]["Work"]["step1"] = step
    write_json(folder / "main.aisop.json", body)
    core, store = route_with_host(soulrun, folder, tmp_path, False)
    index = store.read_index()
    assert index["run_state"] == "FAILED" and index["current"]["name"] == "Router.match"
    assert "Work" not in index["nodes"] and not index["gate"]["history"]
    assert not list(store.cache_dir.glob("_gate.*.json"))
    assert any(row["severity"] == "FATAL" and "invalid padding" in row["detail"]
               for row in index["program"]["checks"])


def test_registered_legal_padding_and_quoted_data_remain_distinct():
    parser = host.engine("lib.aisop_parse")
    text = "\u00a0sys.io.confirm('Question\u0085?') -> café\u2028"
    parsed = parser.describe_step("step1",text,"AISOP V1.0.0")["sys"]
    assert parsed["args"] == "'Question\u0085?'" and parsed["store"] == "café"
    assert parser.describe_step("step1","A prose use of sys.io.confirm.","AISOP V1.0.0")["sys"] is None
