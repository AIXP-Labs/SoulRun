from hashlib import sha256
import json
import os
from pathlib import Path

import pytest

from conftest import AIAP_DOC, write_json
from helpers import HOST, QUESTION, commit, route_payload


@pytest.mark.skipif(os.name != "nt", reason="native proof reads use fixed-drive Win32 handles")
@pytest.mark.parametrize("case", ["bound", "unlisted", "working-path", "shadow", "newer-sub", "nested", "reserved", "after-denied"])
def test_v1_signed_package_read_does_not_expand_workspace_permissions(soulrun, agent, case):
    from soulrun import host

    folder = agent / "aiap" / "demo_aiap"
    document = json.loads(json.dumps(AIAP_DOC))
    document[0]["content"]["protocol"] = "AISOP V1.0.0"
    user = document[1]["content"]
    user["instruction"] = "RUN aisop.main"
    resource = {"nested": "review_aiap/notes.json", "after-denied": "review_aiap/notes.json", "reserved": "SKILL.md"}.get(case, "reference/rates.json")
    chosen = "<working folder>/ledger/rates.json" if case == "working-path" else resource
    user["functions"] = {"Start": {"step1": f"sys.io.read('{chosen}') -> rates_text"}}
    work = folder / resource
    work.parent.mkdir(exist_ok=True)
    exact = "{\"rate\": 10}\n"
    work.write_bytes(exact.encode())
    program = folder / "main.aisop.json"
    rows = {}
    if case == "newer-sub":
        child = json.loads(json.dumps(document))
        child[0]["content"]["protocol"] = "AISOP V1.1.0"
        child_path = folder / "reader.aisop.json"
        write_json(child_path, child)
        rows[child_path.name] = sha256(child_path.read_bytes()).hexdigest()
        user["aisop"]["main"] = "graph TD\n Start[aisop.reader] --> endNode((End))"
        user["functions"] = {"Start": {"step1": "Use the module."}}
    if case == "nested":
        (work.parent / "AIAP.md").write_text("---\nname: review\n---\n", encoding="utf-8")
    if case == "after-denied":
        later = folder / "reference/next.json"
        later.parent.mkdir()
        later.write_bytes(exact.encode())
        rows["reference/next.json"] = sha256(later.read_bytes()).hexdigest()
        user["functions"]["Start"]["step2"] = "sys.io.read('reference/next.json') -> next_rates"
    write_json(program, document)
    rows[program.name] = sha256(program.read_bytes()).hexdigest()
    if case != "unlisted":
        rows[resource] = sha256(work.read_bytes()).hexdigest()
    lines = [
        "---", 'protocol: "AIAP V1.0.0"', "name: demo", "permissions:",
        "  file_system:", "    operations: [write]", '    scope: "<working folder>/ledger/"', "integrity:",
        *(f'  {name}: "{digest}"' for name, digest in rows.items()),
        *(["sub_aiaps:", "  - name: review_aiap", "    path: ./review_aiap/",
           "    version: '1.0.0'", "    pipeline_position: 1"] if case == "nested" else []),
        "---", "",
    ]
    (folder / "AIAP.md").write_text("\n".join(lines), encoding="utf-8")
    core = host.engine("lib.engine_core")
    ctx = soulrun(user_message=QUESTION, aiap=folder, **HOST)
    router = core.serve(ctx.cache_dir)
    assert commit(soulrun, ctx, route_payload(router, "demo_aiap"))["status"] == "COMMITTED"
    setup = core.serve(ctx.cache_dir)["payload_skeleton"]
    setup.update(output="Start", outer_nodes_in_path=["Start"], user_summary="Plan one node.")
    assert commit(soulrun, ctx, setup, "Router.cache-setup")["status"] == "COMMITTED"
    visible = core.serve(ctx.cache_dir)
    if case in {"unlisted", "working-path", "newer-sub", "nested", "reserved", "after-denied"}:
        if case == "newer-sub":
            assert visible["node"]["name"] == "Start/reader.Start"
        assert visible["steps"][0]["permission"] == "denied"
        if case == "after-denied":
            assert [step["permission"] for step in visible["steps"]] == ["denied", "denied"]
        assert "observed_local_reads" not in visible
        return

    assert visible["steps"][0]["permission"] == "allowed"
    [readback] = visible["observed_local_reads"]
    assert readback["path"] == resource and readback["text"] == exact
    payload = visible["payload_skeleton"]
    payload.update(output={"rate": 10}, user_summary="Read the bound package resource.",
                   vars={"rates_text": "forged"},
                   user_message={"has": False, "items": [], "not_applicable": [],
                                 "none_reason": "This fixture only reads a package resource."})
    if case == "shadow":
        shadowed = Path(ctx.cache_dir) / "_work" / resource
        shadowed.parent.mkdir(parents=True, exist_ok=True)
        shadowed.write_bytes(exact.encode())
        rejected = commit(soulrun, ctx, payload, "Start")
        assert "PACKAGE_REFERENCE_NOT_ESTABLISHED" in {e["code"] for e in rejected["errors"]}
        return
    rejected = commit(soulrun, ctx, payload, "Start")
    assert "PACKAGE_REFERENCE_EVIDENCE_INVALID" in {e["code"] for e in rejected["errors"]}
    payload["vars"]["rates_text"] = exact
    result = commit(soulrun, ctx, payload, "Start")
    assert result["status"] == "COMMITTED", result.get("errors")
