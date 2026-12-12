"""Fail closed when the confirmation fixture runs against the wrong engine."""

from types import SimpleNamespace

import pytest

import conftest
from soulrun import host


def test_selected_engine_passes_its_origin_check():
    conftest.assert_engine_core_origin(host.engine("lib.engine_core").__file__)


def test_same_bytes_outside_selected_engine_are_rejected(tmp_path):
    other = tmp_path / "soulrun" / conftest._ENGINE_CORE
    other.parent.mkdir(parents=True)
    other.write_bytes((conftest._package_dir() / conftest._ENGINE_CORE).read_bytes())
    with pytest.raises(AssertionError):
        conftest.assert_engine_core_origin(str(other))


def test_other_mode_cannot_satisfy_selected_origin(monkeypatch):
    actual = host.engine("lib.engine_core").__file__
    monkeypatch.setattr(conftest, "INSTALLED", not conftest.INSTALLED)
    with pytest.raises(AssertionError):
        conftest.assert_engine_core_origin(actual)


@pytest.mark.parametrize("problem", ["missing", "duplicate", "wrong-root", "missing-hash", "wrong-hash", "wrong-size"])
def test_installed_record_must_attest_selected_file(tmp_path, monkeypatch, problem):
    # Synthetic installation records exercise this guard in both real test modes.
    package = tmp_path / "purelib/soulrun"
    path = package / conftest._ENGINE_CORE
    path.parent.mkdir(parents=True)
    path.write_bytes(b"synthetic module")
    record = SimpleNamespace(as_posix=lambda: f"soulrun/{conftest._ENGINE_CORE.as_posix()}",
                             hash=SimpleNamespace(mode="sha256", value=""), size=path.stat().st_size)
    from base64 import urlsafe_b64encode
    from hashlib import sha256

    record.hash.value = urlsafe_b64encode(sha256(path.read_bytes()).digest()).decode("ascii").rstrip("=")
    rows = [record]
    locate = path
    if problem == "missing":
        rows = []
    elif problem == "duplicate":
        rows.append(record)
    elif problem == "wrong-root":
        locate = tmp_path / "copy.py"
        locate.write_bytes(path.read_bytes())
    elif problem == "missing-hash":
        record.hash = None
    elif problem == "wrong-hash":
        record.hash.value = "A" * 43
    elif problem == "wrong-size":
        record.size += 1
    monkeypatch.setattr(conftest, "INSTALLED", True)
    monkeypatch.setattr(conftest.sysconfig, "get_path", lambda _key: str(package.parent))
    monkeypatch.setattr(conftest, "_package_dir", lambda: package)
    monkeypatch.setattr(conftest, "distribution", lambda _name: SimpleNamespace(files=rows, locate_file=lambda _entry: locate))
    with pytest.raises(AssertionError):
        conftest.assert_engine_core_origin(str(path))
