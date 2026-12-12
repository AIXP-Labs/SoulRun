"""Qualify native AISP source and capture declared read-only resource identities."""

from contextlib import ExitStack
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat

from .run_store import strict_loads


ENTRY_FILE = "aisp.aisop.json"
PROTOCOL = "AISP V1.0.0"
AUTHOR_INSTRUCTION = "STRICTLY OBEY aisp_contract; its non_negotiable rules are inviolable; then RUN aisop.main"
PROFILE = "aisp.skill.v1"
MAX_RESOURCE_FILES = 128
MAX_RESOURCE_BYTES = 2 * 1024 * 1024
MAX_TOTAL_BYTES = 16 * 1024 * 1024
_MODES = frozenset(("read_only", "execute_only", "read_and_execute"))
_DEVICE = re.compile(r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³])\Z", re.I)
_INVALID = frozenset('<>:"\\|?*')


class AispEntryError(ValueError):
    """An explicitly opted-in AISP entry or its declared resource is invalid."""


@dataclass(frozen=True)
class AispEntry:
    author_instruction: str
    contract: dict


def _canonical(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False,
                      separators=(",", ":")).encode("utf-8")


def qualify(raw: bytes, entry_file: str, parsed: dict) -> AispEntry | None:
    """Read the exact AISP V1.0.0 entry form; leave other runtime forms with their existing path."""
    if entry_file != ENTRY_FILE or not isinstance(parsed, dict):
        return None
    system, user = parsed.get("system"), parsed.get("user")
    if (not isinstance(system, dict) or not isinstance(user, dict)
            or system.get("protocol") != PROTOCOL or user.get("instruction") != AUTHOR_INSTRUCTION):
        return None

    try:
        document = strict_loads(raw.decode("utf-8-sig"))
        if not isinstance(document, list) or len(document) != 2:
            raise AispEntryError("The native AISP entry must have exactly two messages.")
        for row, role, content in zip(document, ("system", "user"), (system, user), strict=True):
            if (not isinstance(row, dict) or row.get("role") != role
                    or not isinstance(row.get("content"), dict) or _canonical(row["content"]) != _canonical(content)):
                raise AispEntryError("The native AISP messages do not match the captured source.")
        _canonical(document)
    except AispEntryError:
        raise
    except (UnicodeError, TypeError, ValueError, RecursionError) as exc:
        raise AispEntryError("The native AISP source is not strict UTF-8 JSON.") from exc

    contract = document[1]["content"].get("aisp_contract")
    if not isinstance(contract, dict) or contract.get("profile") != PROFILE:
        raise AispEntryError("The native AISP entry requires the aisp.skill.v1 contract profile.")
    return AispEntry(AUTHOR_INSTRUCTION, contract)


def _components(path: str) -> list[str]:
    parts = path.split("/")
    if any(not part or part in (".", "..") or part.endswith((" ", "."))
           or _DEVICE.fullmatch(part.split(".", 1)[0].rstrip(" ."))
           or any(ord(char) < 32 or ord(char) == 127 or char in _INVALID for char in part)
           for part in parts):
        raise AispEntryError("An AISP resource is not a portable relative path.")
    return parts


def _checked(info, *, directory: bool):
    expected = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
    reparse = getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    if not expected or reparse or (not directory and info.st_nlink != 1):
        raise AispEntryError("An AISP resource has a link or an unexpected file type.")
    return info


def _file_stamp(info) -> tuple:
    return info.st_dev, info.st_ino, info.st_mode, info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _read_stream(stream, selected, current, limit: int) -> bytes:
    if selected.st_size > limit:
        raise AispEntryError("An AISP resource exceeds the capture limit.")
    selected_stamp = _file_stamp(selected)
    opened = _checked(os.fstat(stream.fileno()), directory=False)
    # Windows path and handle queries give st_ctime different meanings. Compare it only within one query API.
    if (_file_stamp(opened)[:-1] != selected_stamp[:-1]
            or _file_stamp(current()) != selected_stamp):
        raise AispEntryError("The opened AISP resource differs from the selected file.")
    raw = stream.read(limit + 1)
    finished = _checked(os.fstat(stream.fileno()), directory=False)
    if (len(raw) != opened.st_size or _file_stamp(finished) != _file_stamp(opened)
            or _file_stamp(current()) != selected_stamp):
        raise AispEntryError("The AISP resource changed during capture.")
    return raw


def _read_windows(root: Path, parts: list[str], limit: int) -> bytes:
    import ctypes
    from ctypes import wintypes
    import msvcrt

    native = ctypes.WinDLL("kernel32", use_last_error=True)
    create = native.CreateFileW
    create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    create.restype = wintypes.HANDLE
    close = native.CloseHandle
    close.argtypes = [wintypes.HANDLE]
    close.restype = wintypes.BOOL
    drive_type = native.GetDriveTypeW
    drive_type.argtypes = [wintypes.LPCWSTR]
    drive_type.restype = wintypes.UINT
    invalid = ctypes.c_void_p(-1).value
    if not re.fullmatch(r"[A-Za-z]:\\", root.anchor) or drive_type(root.anchor) != 3:
        raise AispEntryError("AISP resource capture requires a local fixed drive.")

    def open_original(path, directory):
        access = 0x80 if directory else 0x80000000  # READ_ATTRIBUTES or GENERIC_READ.
        # Deny write and delete sharing on the object being pinned.
        flags = 0x00200000 | (0x02000000 if directory else 0)  # OPEN_REPARSE_POINT / BACKUP_SEMANTICS.
        handle = create(str(path), access, 0x1, None, 3, flags, None)  # OPEN_EXISTING.
        if handle in (None, invalid):
            raise ctypes.WinError(ctypes.get_last_error())
        return handle

    def exact_member(path):
        if not any(member.name == path.name for member in path.parent.iterdir()):
            raise AispEntryError("An AISP resource path does not use its original spelling.")

    path = root.joinpath(*parts)
    directory = path.parent
    with ExitStack() as held:
        for parent in (*reversed(directory.parents), directory):
            if parent.parent != parent:
                exact_member(parent)
            before = _checked(parent.lstat(), directory=True)
            held.callback(close, open_original(parent, True))
            after = _checked(parent.lstat(), directory=True)
            if not os.path.samestat(before, after):
                raise AispEntryError("An AISP resource directory changed while being pinned.")
        selected = _checked(path.lstat(), directory=False)
        exact_member(path)
        if selected.st_size > limit:
            raise AispEntryError("An AISP resource exceeds the capture limit.")
        handle = open_original(path, False)
        try:
            descriptor = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
        except BaseException:
            close(handle)
            raise
        with os.fdopen(descriptor, "rb") as stream:
            return _read_stream(stream, selected, lambda: _checked(path.lstat(), directory=False), limit)


def _read_posix(root: Path, parts: list[str], limit: int) -> bytes:
    if not hasattr(os, "O_NOFOLLOW") or not hasattr(os, "O_DIRECTORY"):
        raise AispEntryError("This host cannot pin AISP resource directories without following links.")
    directory_flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
    file_flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    path = root.joinpath(*parts)
    directory = path.parent
    with ExitStack() as held:
        descriptor = os.open(directory.anchor, directory_flags)
        held.callback(os.close, descriptor)
        pinned = [(Path(directory.anchor), _checked(os.fstat(descriptor), directory=True))]
        cursor = Path(directory.anchor)
        for part in directory.parts[1:]:
            descriptor = os.open(part, directory_flags, dir_fd=descriptor)
            held.callback(os.close, descriptor)
            cursor /= part
            pinned.append((cursor, _checked(os.fstat(descriptor), directory=True)))

        def current():
            return _checked(os.stat(path.name, dir_fd=descriptor, follow_symlinks=False), directory=False)

        selected = current()
        if selected.st_size > limit:
            raise AispEntryError("An AISP resource exceeds the capture limit.")
        with os.fdopen(os.open(path.name, file_flags, dir_fd=descriptor), "rb") as stream:
            raw = _read_stream(stream, selected, current, limit)
        for original, info in pinned:
            if not os.path.samestat(info, _checked(original.lstat(), directory=True)):
                raise AispEntryError("An AISP resource directory changed during capture.")
    return raw


def capture_resources(directory: Path, entry: AispEntry) -> dict:
    """Bind only read-only declarations, without granting access or executing any resource."""
    declarations = entry.contract.get("resources", [])
    if not isinstance(declarations, list):
        raise AispEntryError("AISP resources must be an array.")
    package = Path(directory).absolute()
    if ".." in package.parts or "." in package.parts:
        raise AispEntryError("The AISP package directory is not in canonical form.")
    read_original = _read_windows if os.name == "nt" else _read_posix

    records = {}
    total = 0
    for resource in declarations:
        if not isinstance(resource, dict):
            raise AispEntryError("An AISP resource declaration must be an object.")
        mode = resource.get("mode")
        if not isinstance(mode, str) or mode not in _MODES:
            raise AispEntryError("An AISP resource must declare a supported access mode.")
        if mode != "read_only":
            continue
        scope = resource.get("scope", "skill")
        name, resource_id, kind = (resource.get(field) for field in ("path", "id", "kind"))
        if scope not in ("skill", "shared") or any(not isinstance(value, str) or not value
                                                   for value in (name, resource_id, kind)):
            raise AispEntryError("An AISP read-only resource has an invalid identity or scope.")
        parts = _components(name)
        key = f"{scope}:{name}"
        if key in records or len(records) >= MAX_RESOURCE_FILES:
            raise AispEntryError("AISP declares a duplicate or too many read-only resources.")
        root = package if scope == "skill" else package.parent / "_shared"
        skill_identity = None
        if scope == "shared":
            # A real skill directory must anchor the sibling shared root.
            try:
                skill_identity = _checked(package.lstat(), directory=True)
            except OSError as exc:
                raise AispEntryError("The AISP package directory is unavailable.") from exc
        try:
            raw = read_original(root, parts, min(MAX_RESOURCE_BYTES, MAX_TOTAL_BYTES - total))
            if skill_identity and not os.path.samestat(skill_identity, _checked(package.lstat(), directory=True)):
                raise AispEntryError("The AISP skill directory changed while reading its shared resource.")
        except OSError as exc:
            raise AispEntryError(f"A declared AISP read-only resource cannot be read: {scope}:{name}") from exc
        total += len(raw)
        digest = sha256(raw).hexdigest()
        if "sha256" in resource:
            expected = resource["sha256"]
            if not isinstance(expected, str) or digest != expected.lower():
                raise AispEntryError(f"An AISP resource does not match its declared SHA-256: {scope}:{name}")
        records[key] = {"id": resource_id, "path": name, "scope": scope, "mode": mode,
                        "kind": kind, "bytes": len(raw), "sha256": digest}
    return records
