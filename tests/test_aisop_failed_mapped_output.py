"""A failed AISOP attempt retains evidence but cannot publish a mapped result."""
from copy import deepcopy
import json

import pytest

from conftest import AIAP_DOC, write_json
from helpers import HOST, QUESTION, route_payload
from soulrun import host


@pytest.mark.parametrize("protocol, prior, status, output, expected", [
    ("AISOP V1.0.0", False, "FAIL", {"failed": True}, {}),
    ("AISOP V1.0.0", True, "FAIL", "Synthetic failed value.", {"result": {"original": True}}),
    ("AISOP V1.0.0", False, "PASS", {}, {"result": {}}),
    ("AISOP V1.0.0", True, "PASS", "Synthetic value.", {"result": "Synthetic value."}),
    ("AIAP V1.0.0", True, "FAIL", {"legacy": True}, {"result": {"legacy": True}}),
])
def test_native_mapped_output_is_not_published_by_failed_aisop_attempt(
        soulrun, agent, tmp_path, protocol, prior, status, output, expected):
    folder = agent / "aiap/demo_aiap"
    doc = deepcopy(AIAP_DOC)
    doc[0]["content"].update(protocol=protocol, flow_format="jsonflow")
    path = ["Seed", "Work"] if prior else ["Work"]
    graph = {
        "Work": {"next": ["End"], "error": "Recover"},
        "Recover": {"next": ["End"]},
        "End": {},
    }
    if prior:
        graph = {"Seed": {"next": ["Work"]}, **graph}
    doc[1]["content"].update(
        instruction="RUN aisop.main",
        aisop={"main": graph},
        functions={
            "Seed": {"step1": "Supply the prior fixture result.", "output_mapping": "result"},
            "Work": {"step1": "Evaluate the fixture attempt.", "output_mapping": "result"},
            "Recover": {"step1": "Handle the original error."},
        },
    )
    write_json(folder / "main.aisop.json", doc)
    ctx = soulrun(user_message=QUESTION, aiap=folder, session_id="failed-mapped-output",
                  soulrun_cache_dir=tmp_path / "cache", channel="cli", **HOST)
    core = host.engine("lib.engine_core")
    store = core.RunStore(ctx.cache_dir)

    def complete(frame, payload):
        result = core.commit(ctx.cache_dir, frame["node"]["name"], json.dumps(payload))
        assert result["status"] == "COMMITTED", result.get("errors")
        return result

    def business(frame, outcome, value):
        data = frame["payload_skeleton"]
        data.update(status=outcome, output=value, user_summary="The fixture attempt is recorded.",
                    user_message={"has": False, "items": [], "not_applicable": [],
                                  "none_reason": "A local fixture records machine evidence."})
        if outcome == "FAIL":
            data.update(error_type="io_error", explain="The original synthetic operation failed.")
        return complete(frame, data)

    router = core.serve(ctx.cache_dir)
    complete(router, route_payload(router, "demo_aiap"))
    setup = core.serve(ctx.cache_dir)
    payload = setup["payload_skeleton"]
    payload.update(output=" > ".join(path), outer_nodes_in_path=path, user_summary="Plan the original graph.")
    complete(setup, payload)
    if prior:
        seed = core.serve(ctx.cache_dir)
        assert seed["node"]["name"] == "Seed"
        business(seed, "PASS", {"original": True})
        assert store.read_index()["context"]["result"] == {"original": True}
    work = core.serve(ctx.cache_dir)
    assert work["node"]["name"] == "Work"
    business(work, status, output)
    index = store.read_index()
    assert index["current"]["name"] == ("Recover" if status == "FAIL" else "Engine.execute-report")
    assert index["nodes"]["Work"]["status"] == ("FAILED" if status == "FAIL" else "COMMITTED")
    entry = core._catalog_entry(index, "Work")
    cache = store.read_json(core._cache_path_for(store, index, entry, 1))
    assert cache["payload"]["output"] == output
    assert cache["payload"].get("error_type") == ("io_error" if status == "FAIL" else None)
    assert {key: value for key, value in index["context"].items() if key == "result"} == expected
