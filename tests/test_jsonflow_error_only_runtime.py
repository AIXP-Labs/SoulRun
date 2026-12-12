"""Native JSON Flow error-only nodes still execute before ending their path."""

from copy import deepcopy
import json
from pathlib import Path

import pytest

from conftest import AIAP_DOC, write_json
from helpers import HOST, QUESTION, route_payload
from soulrun import host


def test_jsonflow_runtime_error_only_distinguishes_terminal_and_other_shapes():
    parse = host.engine("lib.aisop_parse")
    types = parse.parse_jsonflow({
        "Work": {"error": "Recover"},
        "Empty": {},
        "Unknown": {"other": "extra"},
        "Reserved": {"output_mapping": "treat_as_before"},
        "Recover": {"next": ["Empty"]},
        "Fork": {"next": ["Work", "Recover"]},
        "Wait": {"wait_for": ["Work"]},
        "Delegate": {"delegate_to": "sample"},
        "Branch": {"branches": {}},
    })["node_types"]
    assert types == {"Work": "process", "Empty": "end", "Unknown": "end", "Reserved": "end",
                     "Recover": "process", "Fork": "fork", "Wait": "join", "Delegate": "delegate",
                     "Branch": "decision"}
    assert parse.parse_mermaid("graph TD\nWork -.-> Recover[Recover]")["node_types"]["Work"] == "end"


@pytest.mark.parametrize("status,target", [("PASS", "Engine.execute-report"), ("FAIL", "Recover")])
def test_native_jsonflow_error_only_executes_and_routes_only_on_failure(soulrun, agent, tmp_path, status, target):
    folder = agent / "aiap/demo_aiap"
    doc = deepcopy(AIAP_DOC)
    doc[0]["content"].update(protocol="AISOP V1.0.0", flow_format="jsonflow")
    doc[1]["content"].update(
        instruction="RUN aisop.main",
        aisop={"main": {"Work": {"error": "Recover"},
                       "Recover": {"next": ["End"]}, "End": {}}},
        functions={"Work": {"step1": "Complete the synthetic work."},
                   "Recover": {"step1": "Record the synthetic failure."}},
    )
    write_json(folder/"main.aisop.json", doc)
    ctx = soulrun(user_message=QUESTION, aiap=folder, session_id="only-error",
                  soulrun_cache_dir=tmp_path/"cache", channel="cli", **HOST)
    cache = Path(ctx.cache_dir)
    core = host.engine("lib.engine_core")
    def commit(frame, proposal):
        return core.commit(cache, frame["node"]["name"], json.dumps(proposal))
    match = core.serve(cache)
    assert commit(match, route_payload(match, "demo_aiap"))["status"] == "COMMITTED"
    setup = core.serve(cache)
    payload = setup["payload_skeleton"]
    payload.update(output="Work", outer_nodes_in_path=["Work"], user_summary="Plan the sole success path.")
    assert commit(setup, payload)["status"] == "COMMITTED"
    work = core.serve(cache)
    assert work["node"]["name"] == "Work"
    payload = work["payload_skeleton"]
    payload.update(status=status, output="Synthetic result.", user_summary="Audit the original result.",
                   user_message={"has": False, "items": [], "not_applicable": [],
                                 "none_reason": "This fixture leaves evidence for the next native node."},
                   steps={"done": ["step1"], "not_applicable": [], "remaining": []})
    if status == "FAIL":
        payload.update(error_type="io_error", explain="Synthetic work failed.")
    committed = commit(work, payload)
    assert committed["status"] == "COMMITTED", committed.get("errors")
    index = core.RunStore(cache).read_index()
    assert index["current"] == {"name": target, "visit": 1}
    assert ("Recover" in index["nodes"]) == (status == "FAIL")
    assert core.serve(cache)["node"]["name"] == target
