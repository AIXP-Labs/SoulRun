"""Invalid authored authority must stop at loading, not fall back to defaults."""

from pathlib import Path

import pytest


@pytest.mark.parametrize("body", [
    b"description: |\n  test\npermissions:\n  shell: false",
    b"permissions: []",
    b"permissions: null",
    b'permissions: {shell: {allowed: "false"}}',
    b'permissions: {network: "no"}',
    b"permissions: {file_system: {operations: read}}",
    b"permissions: {file_system: {operations: [read, 0]}}",
    b"permissions: {shell: false, shell: true}",
    b"permissions:\n  shell:\n    allowed: false\n    allowed: true",
    b"permissions: {shell: false}\npermissions: {}",
    b"trust_level: true",
    b"runtime: 300",
    b"runtime: {timeout_seconds: true}",
    b"name: \xff",
])
def test_invalid_security_metadata_refuses_before_analysis(soulrun, agent, body):
    from soulrun import host

    folder = agent / "aiap/demo_aiap"
    config = folder / "AIAP.md"
    raw = b"---\n" + body + b"\n---\n"
    config.write_bytes(raw)
    before = config.stat().st_mtime_ns
    loader = host.engine("lib.program_loader")
    with pytest.raises(loader.ProgramError, match="PROGRAM_INVALID: AIAP.md"):
        loader.load_program(folder, capture_initial=True)
    assert config.read_bytes() == raw and config.stat().st_mtime_ns == before
    assert not (agent / ".soulrun_cache").exists()


def test_real_absence_and_supported_declarations_keep_their_meaning(soulrun, agent):
    from soulrun import host

    folder = agent / "aiap/demo_aiap"
    loader = host.engine("lib.program_loader")
    assert loader.load_program(folder).permissions is None
    config = folder / "AIAP.md"
    config.write_text("---\npermissions: {}\n---\n", encoding="utf-8")
    assert loader.load_program(folder).permissions == {}
    config.write_text(
        '---\nprotocol: "AIAP V1.1.0"\ntrust_level: {level: 3}\n'
        'permissions:\n  shell: false\n  file_system:\n    operations: [create]\n'
        '    scope: "<working folder>/ledger/"\n---\n', encoding="utf-8",
    )
    program = loader.load_program(folder)
    assert program.trust_level == 3 and program.permits_e3_create
    assert host.engine("lib.engine_core")._permission_for(program, "sys.run") == "denied"


def test_unreadable_metadata_is_not_absence(soulrun, agent, monkeypatch):
    from soulrun import host

    folder = agent / "aiap/demo_aiap"
    config = folder / "AIAP.md"
    config.write_text("---\npermissions: {shell: false}\n---\n", encoding="utf-8")
    loader = host.engine("lib.program_loader")
    binding = loader.load_program(folder, capture_initial=True).startup_binding
    read = Path.read_bytes

    def refused(path):
        if path == config:
            raise PermissionError("synthetic read refusal")
        return read(path)

    monkeypatch.setattr(Path, "read_bytes", refused)
    with pytest.raises(loader.ProgramError, match="PROGRAM_UNREADABLE"):
        loader.load_program(folder)
    with pytest.raises(loader.ProgramError, match="PROGRAM_DRIFT_DETECTED"):
        loader.load_program(folder, "main.aisop.json", binding=binding)
