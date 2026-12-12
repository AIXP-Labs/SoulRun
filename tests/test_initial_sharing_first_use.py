"""Native first-use handling for Windows files unavailable at initial binding."""
from contextlib import contextmanager
import ctypes
from ctypes import wintypes
from hashlib import sha256
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from conftest import write_json
from helpers import HOST, QUESTION, route_payload
from soulrun import host
from test_external_target_first_use import _program
from test_external_document_metadata import _plan

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows native sharing conflict")


@contextmanager
def hold_without_sharing(path):
    native = ctypes.WinDLL("kernel32", use_last_error=True)
    create = native.CreateFileW
    create.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    create.restype = wintypes.HANDLE
    close = native.CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    close.restype = wintypes.BOOL
    handle = create(str(path), 0x80000000, 0, None, 3, 0x80, None)
    assert handle not in (None, wintypes.HANDLE(-1).value), ctypes.get_last_error()
    try:
        yield
    finally:
        assert close(handle), ctypes.get_last_error()


@pytest.mark.parametrize(("change", "replacement"), [
    ("", None),
    ("file_id", (0x20000002A, 101)),  # Same low 32 bits as the parent, different full volume.
    ("file_id", (0x10000002A, (1 << 64) | 101)),
    ("parent_id", (0x10000002A, 999)),
    ("file_legacy", None),
    ("file_legacy", (42, 999)),
    ("root_volume", 0x20000002A),
    ("parent_legacy", (43, 202)),
    ("parent_legacy", (42, 999)),
    ("volume_serial", 0),
    ("volume_serial", 43),
], ids=["aligned", "foreign-volume-same-serial", "different-full-file-id", "wrong-parent-id",
        "legacy-api-unavailable", "wrong-legacy-file-id", "foreign-root-same-serial",
        "wrong-parent-volume", "wrong-legacy-parent-id",
        "missing-volume", "different-volume-api-serial"])
def test_legacy_serial_requires_full_native_volume_and_path_proof(change, replacement):
    binding = host.engine("lib.program_binding")
    proof = dict(original=SimpleNamespace(st_dev=42, st_ino=101),
                 directory=SimpleNamespace(st_dev=42, st_ino=202),
                 file_id=(0x10000002A, 101), parent_id=(0x10000002A, 202),
                 root_volume=0x10000002A, file_legacy=(42, 101), parent_legacy=(42, 202), volume_serial=42)
    if change:
        proof[change] = replacement
    assert binding._windows_legacy_matches(**proof) is (not change)


def test_native_sharing_requires_lock_and_single_link(tmp_path):
    binding = host.engine("lib.program_binding")
    path = tmp_path / "child.aisop.json"
    raw = b'{"synthetic": true}\n'
    path.write_bytes(raw)
    before = path.stat()
    assert binding._sharing_identity(path) is None
    with hold_without_sharing(path):
        result = binding._sharing_identity(path)
        assert result == dict(reason="windows_sharing_violation", st_dev=before.st_dev, st_ino=before.st_ino,
                              st_size=before.st_size, st_ctime_ns=before.st_ctime_ns,
                              st_mtime_ns=before.st_mtime_ns, parent_dev=tmp_path.stat().st_dev,
                              parent_ino=tmp_path.stat().st_ino)
    alias = path.with_name("alias.aisop.json")
    alias.hardlink_to(path)
    with hold_without_sharing(path):
        assert binding._sharing_identity(path) is None
        assert binding._sharing_identity(alias) is None
    assert path.read_bytes() == alias.read_bytes() == raw


def test_native_sharing_rejects_a_reparse_ancestor(tmp_path):
    import _winapi

    binding = host.engine("lib.program_binding")
    folder = tmp_path / "original"
    folder.mkdir()
    path = folder / "child.aisop.json"
    path.write_bytes(b"{}")
    junction = tmp_path / "junction"
    _winapi.CreateJunction(str(folder), str(junction))
    with hold_without_sharing(path):
        assert binding._sharing_identity(path) is not None
        assert binding._sharing_identity(junction / path.name) is None


def package(agent, *, call=True, protocol="AISOP V1.0.0", mode="normal", child_file=True):
    folder = agent / "aiap/demo_aiap"
    name = "Call" if call else "Work"
    root = _program(mode, node=name, delegate="child" if call else None, protocol=protocol)
    if call:
        body = root[1]["content"]
        body["aisop"]["main"]["Handled"] = {"next": ["End"]}
        body["functions"]["Handled"] = {"step1": "Read failure."}
        body["functions"]["Call"]["on_error"] = {"module_target_unreadable": "Handled"}
    write_json(folder / "main.aisop.json", root)
    child = folder / "child.aisop.json"
    if child_file:
        write_json(child, _program("normal", node="Inside"))
    return folder, child, name


def routed(soulrun, folder, tmp_path):
    context = soulrun(user_message=QUESTION, aiap=folder, session_id="sharing-test",
                      soulrun_cache_dir=tmp_path / "cache", channel="cli", **HOST)
    core = host.engine("lib.engine_core")
    store = core.RunStore(Path(context.cache_dir))
    offered = core.serve(store.cache_dir)
    assert offered["node"]["name"] == "Router.match"
    reply = core.commit(store.cache_dir, "Router.match", json.dumps(route_payload(offered, "demo_aiap")))
    return core, store, reply


@pytest.mark.parametrize("call", [False, True])
def test_original_sharing_conflict_only_fails_when_reached(soulrun, agent, tmp_path, call):
    folder, child, name = package(agent, call=call)
    before = sha256(child.read_bytes()).hexdigest()
    with hold_without_sharing(child):
        core, store, reply = routed(soulrun, folder, tmp_path)
        assert reply["status"] == "COMMITTED", reply
        running = store.read_json(store.cache_dir / "_run_input.json")
        proof = next(record for record in running["program_bindings"].values()
                     if Path(record["directory"]) == folder)
        identity = proof["initial_unreadable"]["child.aisop.json"]
        assert identity["reason"] == "windows_sharing_violation"
        assert "child.aisop.json" not in proof["files"] and proof["errors"] == {}
        _plan(core, store, name)
        served = core.serve(store.cache_dir)
        index = store.read_index()
        if call:
            assert served["node"]["name"] == "Handled"
            path = store.node_cache_path(index["program"]["name"], "Call", 1)
            row = store.read_json(path)
            assert row["payload"]["status"] == "FAIL"
            assert row["payload"]["error_type"] == "module_target_unreadable"
            assert row["payload"]["output"] == {} and row["payload"]["evidence"]["tool_calls"] == []
            binding = row["machine"]["module_load_failure"]
            assert binding["diagnostic"] == "EXTERNAL_TARGET_INITIALLY_UNREADABLE"
            assert binding["unreadable_identity"] == identity and binding["source_sha256"] is None
            assert binding["caller_node"] == "Call" and binding["caller_visit"] == 1
            revisited = core.commit(store.cache_dir, "Call", json.dumps(row["payload"]))
            assert revisited["status"] == "REJECTED"
            assert store.read_json(path) == row
        else:
            assert served["node"]["name"] == "Work"
        assert not index["call_stack"] and not index["context"]
        assert not (store.cache_dir / "_Call").exists()
    assert sha256(child.read_bytes()).hexdigest() == before


@pytest.mark.parametrize("replaced", [False, True])
def test_unknown_initial_bytes_never_become_an_admitted_file(soulrun, agent, tmp_path, replaced):
    folder, child, name = package(agent)
    raw = child.read_bytes()
    with hold_without_sharing(child):
        core, store, reply = routed(soulrun, folder, tmp_path)
        assert reply["status"] == "COMMITTED", reply
        _plan(core, store, name)
    if replaced:
        clone = child.with_name("clone.tmp")
        clone.write_bytes(raw)
        clone.replace(child)
        with hold_without_sharing(child):
            core.serve(store.cache_dir)
    else:
        core.serve(store.cache_dir)
    index = store.read_index()
    assert index["run_state"] == "WAITING_USER"
    assert index["current"] == {"name": "Call", "visit": 1}
    assert not index["call_stack"] and not (store.cache_dir / "_Call").exists()
    assert child.read_bytes() == raw


def test_previous_byte_receipt_keeps_the_existing_drift_gate(soulrun, agent, tmp_path):
    folder, child, name = package(agent)
    core, store, reply = routed(soulrun, folder, tmp_path)
    assert reply["status"] == "COMMITTED", reply
    _plan(core, store, name)
    with hold_without_sharing(child):
        core.serve(store.cache_dir)
    index = store.read_index()
    assert index["run_state"] == "WAITING_USER"
    assert index["current"] == {"name": "Call", "visit": 1}
    assert not index["call_stack"]


@pytest.mark.parametrize("variant", ["directory", "foreign_protocol", "node_mode", "package_metadata"])
def test_unqualified_files_keep_existing_initial_gate(soulrun, agent, tmp_path, variant):
    folder, child, _ = package(agent, protocol="AIAP V1.0.0" if variant == "foreign_protocol" else "AISOP V1.0.0",
                               mode="node" if variant == "node_mode" else "normal", child_file=variant != "directory")
    if variant == "package_metadata":
        (folder / "AIAP.md").write_text("---\nname: sample\n---\n", encoding="utf-8")
    if variant == "directory":
        child.mkdir()
        _, store, reply = routed(soulrun, folder, tmp_path)
    else:
        with hold_without_sharing(child):
            _, store, reply = routed(soulrun, folder, tmp_path)
    assert reply["status"] == "WAITING_USER"
    assert [error["code"] for error in reply["errors"]] == ["PROGRAM_DRIFT_DETECTED"]
    assert not store.read_index()["call_stack"]

@pytest.mark.parametrize("entry_kind", ["file", "directory"])
def test_explicit_native_init_preserves_first_sharing_observation(soulrun, agent, tmp_path, entry_kind):
    folder, child, name = package(agent)
    core = host.engine("lib.engine_core")
    store = core.RunStore(tmp_path / "explicit")
    with hold_without_sharing(child):
        entry = folder / "main.aisop.json" if entry_kind == "file" else folder
        core.init_run(store.cache_dir, entry_path=str(entry), session_id="explicit", user_message=QUESTION)
        router = core.serve(store.cache_dir)
        reply = core.commit(store.cache_dir,"Router.match",json.dumps(route_payload(router,"demo_aiap")))
        assert reply["status"] == "COMMITTED", reply
        _plan(core, store, name)
        assert core.serve(store.cache_dir)["node"]["name"] == "Handled"
        assert not store.read_index()["call_stack"]


def test_unreadable_route_recovery_rechecks_native_object(soulrun, agent, tmp_path, monkeypatch):
    folder, child, name = package(agent)
    with hold_without_sharing(child):
        core, store, reply = routed(soulrun, folder, tmp_path)
        assert reply["status"] == "COMMITTED", reply
        _plan(core, store, name)
        write = core._write_index

        def interrupt(original_store, state):
            if state["nodes"]["Call"]["status"] == "FAILED":
                raise OSError("test interruption after original cache write")
            return write(original_store, state)

        with monkeypatch.context() as patch:
            patch.setattr(core,"_write_index",interrupt)
            with pytest.raises(OSError, match="test interruption"):
                core.serve(store.cache_dir)
        partial = host.engine("lib.partial_commit")
        intent = partial.original_intent(store, store.read_index())
        assert partial.proof(store.cache_dir, store.read_index(), intent) is not None
    assert partial.proof(store.cache_dir, store.read_index(), intent) is None
    assert store.read_index()["current"] == {"name":"Call","visit":1}
    assert not (store.cache_dir / "_Call").exists()


@pytest.mark.parametrize("form", ["delegate-phrase", "named-selector", "case-alias"])
def test_explicit_unreadable_legacy_reference_is_never_plain_work(soulrun, agent, tmp_path, form):
    folder, child, name = package(agent)
    main = folder / "main.aisop.json"
    root = json.loads(main.read_bytes())
    body = root[1]["content"]
    function = body["functions"]["Call"]
    call_graph = body["aisop"]["main"]["Call"]
    call_graph.pop("delegate_to", None)
    function["step1"] = {
        "delegate-phrase": "Delegate to child.aisop.json",
        "named-selector": "Delegate to child.aisop.json::task_other",
        "case-alias": "RUN aisop.Child",
    }[form]
    write_json(main, root)
    with hold_without_sharing(child):
        core, store, reply = routed(soulrun, folder, tmp_path)
        assert reply["status"] == "COMMITTED", reply
        _plan(core, store, name)
        with pytest.raises(core.EngineError) as refusal:
            core.serve(store.cache_dir)
        assert refusal.value.code == "MODULE_METADATA_ROUTE_UNAVAILABLE"
        index = store.read_index()
        assert index["current"] == {"name": "Call", "visit": 1}
        assert not index["call_stack"]
        assert not store.node_cache_path(index["program"]["name"], "Call", 1).exists()
