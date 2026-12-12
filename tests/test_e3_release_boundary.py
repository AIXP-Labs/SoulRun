"""The stable runtime recognizes exclusive creation without granting execution."""

from importlib.util import find_spec
import json
from pathlib import Path

import pytest

from conftest import write_json
from test_external_function_first_use import route, scenario


@pytest.mark.parametrize(("shape", "protocol", "step", "diagnostic"), [
    ("direct", "AISOP V1.1.0", "sys.io.create_exclusive('ledger/example.json', 7) -> outcome", "E3_CAPABILITY_UNAVAILABLE"),
    ("reached", "AISOP V1.1.0", "sys.io.create_exclusive('ledger/example.json', 7) -> outcome", "E3_CAPABILITY_UNAVAILABLE"),
    ("direct", "AISOP V1.0.0", "sys.io.create_exclusive('ledger/example.json', 7) -> outcome", "E3_PROTOCOL_UNSUPPORTED"),
    ("direct", "AISOP V1.1.0", "sys.io.create_exclusive('ledger/example.json')", "E3_CALL_INVALID"),
    ("no_permission", "AISOP V1.1.0", "sys.io.create_exclusive('ledger/example.json', 7) -> outcome", "E3_PERMISSION_REQUIRED"),
])
def test_exclusive_create_is_refused_before_business_dispatch(soulrun, agent, tmp_path, shape, protocol, step, diagnostic):
    folder = scenario(agent, "direct" if shape == "no_permission" else shape)
    config = folder / "AIAP.md"
    metadata = '---\nprotocol: "AIAP V1.1.0"\ntrust_level: 3\npermissions: {file_system: {operations: [create], scope: "<working folder>/ledger/"}}\n---\n'
    if shape == "no_permission":
        metadata = metadata.replace("[create]", "[read]")
    config.write_text(metadata, encoding="utf-8")
    source = folder / ("child.aisop.json" if shape == "reached" else "main.aisop.json")
    doc = json.loads(source.read_bytes())
    doc[0]["content"]["protocol"] = protocol
    doc[1]["content"]["functions"]["Bad"]["step1"] = step
    write_json(source, doc)
    original = {p.name: p.read_bytes() for p in folder.iterdir()}
    ledger = agent / "ledger"
    ledger.mkdir()
    target = ledger / "example.json"
    target.write_bytes(b"original")
    identity = target.stat()

    core, store, reply = route(soulrun, folder, tmp_path / "cache")

    assert reply["status"] == "COMMITTED"  # the route decision, not a successful business step
    state = store.read_index()
    assert state["run_state"] in core.TERMINAL_STATES and state["run_state"] != "COMPLETED"
    assert state["current"]["name"] == "Router.match"
    assert any(row["code"] == diagnostic and row["severity"] == "FATAL" for row in state["program"]["checks"])
    assert all(entry["kind"] != "business" for entry in state["catalog"])
    assert not state["call_stack"] and not state["gate"]["history"]
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == original
    assert list(ledger.iterdir()) == [target] and target.read_bytes() == b"original"
    assert (target.stat().st_ino, target.stat().st_mtime_ns) == (identity.st_ino, identity.st_mtime_ns)


def test_stable_package_does_not_offer_the_e3_provider(soulrun):
    from soulrun import host

    assert "bind_e3" not in host.__all__ and not hasattr(host, "bind_e3")
    for name in ("e3", "_e3_native", "_e3_value"):
        assert find_spec(f"soulrun.{name}") is None
    engine = Path(soulrun.__file__).parent / "soulrun_aiap"
    assert not (engine / "python_tools/lib/e3_host_context.py").exists()
    assert callable(host.read_confirmation_failure_report)


def test_native_completion_check_does_not_accept_a_claim(soulrun):
    from soulrun import host

    core = host.engine("lib.engine_core")
    served = [{"key": "step1", "sys": {"name": "sys.io.create_exclusive"}}]
    payload = {"status": "PASS", "steps": {"done": ["step1"]}, "output": {"destination_identity": {}}}
    with pytest.raises(core.EngineError) as denied:
        core._check_e3_completion(payload, served)
    assert denied.value.code == "E3_PROVIDER_EVIDENCE_REQUIRED"
    payload["steps"]["done"] = []
    with pytest.raises(core.EngineError) as incomplete:
        core._check_e3_completion(payload, served)
    assert incomplete.value.code == "E3_COMPLETION_REQUIRED"


def test_historical_loader_flag_cannot_grant_an_exclusive_create(soulrun, agent):
    from soulrun import host

    folder = scenario(agent, "direct")
    (folder / "AIAP.md").write_text(
        '---\nprotocol: "AIAP V1.1.0"\npermissions: {file_system: {operations: [create], scope: "<working folder>/ledger/"}}\n---\n',
        encoding="utf-8",
    )
    source = folder / "main.aisop.json"
    doc = json.loads(source.read_bytes())
    doc[0]["content"]["protocol"] = "AISOP V1.1.0"
    doc[1]["content"]["functions"]["Bad"]["step1"] = "sys.io.create_exclusive('ledger/example.json', 7)"
    write_json(source, doc)
    loader = host.engine("lib.program_loader")
    program = loader.load_program(folder)
    ordinary = loader.analyze(program)
    assert ordinary == loader.analyze(program, e3_admitted=True)
    assert any(row["code"] == "E3_CAPABILITY_UNAVAILABLE" and row["severity"] == "FATAL" for row in ordinary["findings"])
    assert host.engine("lib.engine_core")._permission_for(program, "sys.io.create_exclusive") == "denied"
