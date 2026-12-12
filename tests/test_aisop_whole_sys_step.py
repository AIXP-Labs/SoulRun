"""Whole registered SYS step validation for AISOP V1.0.0 and legacy boundaries."""

import pytest

from conftest import write_json
from soulrun import host
from test_external_document_metadata import _program
from test_native_node_inline_loading import route_with_host


@pytest.mark.parametrize("text", [
    "sys.io.confirm 'Question?'",
    "sys.io.confirm('Question?'",
    "sys.io.confirm('Question?', options=['Yes')",
    "sys.io.confirm('Question?') then describe",
    "sys.io.confirm('Question?') ->",
    "sys.io.confirm('Question?') -> first second",
    "sys.io.confirm('Question?')\u00a0-> result",
    "sys.io.confirm('Question?') ->\u2028result",
    "sys.io.confirm('Question?')\u0085",
    "sys.io.print('value') then report",
])
def test_malformed_registered_call_fails_before_serving_root(soulrun, agent, tmp_path, text):
    folder = agent / "aiap/demo_aiap"
    document = _program("Work")
    document[0]["content"]["protocol"] = "AISOP V1.0.0"
    document[1]["content"]["functions"]["Work"]["step1"] = text
    write_json(folder / "main.aisop.json", document)
    core, store = route_with_host(soulrun, folder, tmp_path, False)
    index = store.read_index()
    assert index["run_state"] == "FAILED" and index["current"]["name"] == "Router.match"
    assert not index["nodes"].get("Work") and not index["context"] and not index["gate"]["history"]
    assert not list(store.cache_dir.glob("_gate.*.json"))
    assert any(row["severity"] == "FATAL" and "main.aisop.json:Work" in row["detail"]
               for row in index["program"]["checks"])


@pytest.mark.parametrize("text", [
    "sys.io.confirm('Question?') -> café",
    "sys.io.confirm('An arrow -> and (brackets) in the message')",
    "sys.io.confirm('Question?')\u2028",
    "[ASSERT] Earlier executed | sys.io.confirm('Question?') -> café",
])
def test_exact_aisop_scope_admits_one_native_call(text):
    parse = host.engine("lib.aisop_parse")
    call = parse.describe_step("step1", text, "AISOP V1.0.0")["sys"]
    assert call["name"] == "sys.io.confirm" and call["valid"] and call["forced_blocking"]
    assert call["store"] == ("café" if "café" in text else None)


def test_legacy_public_helper_keeps_original_result():
    parse = host.engine("lib.aisop_parse")
    text = "sys.io.confirm('Question?') then describe"
    assert parse.parse_sys_call(text) == parse.parse_sys_call(text, "AIAP V1.0.0")
    assert parse.parse_sys_call(text)["name"] == "sys.io.confirm"
