"""Native observations of integrity-pinned, literal package resources."""
from contextlib import ExitStack
from hashlib import sha256
import os
from pathlib import Path
import re
import stat

from .run_store import dumps


LIMIT = 64 * 1024
_CALL = re.compile(r"""sys\.io\.read\([ \t]*(?P<quote>['"])(?P<path>[^'"\\\r\n]+)(?P=quote)[ \t]*\)[ \t]*->[ \t]*(?P<name>[A-Za-z_][A-Za-z_0-9]*)\Z""")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_WINDOWS_DEVICE = re.compile(r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³])\Z", re.I)
_INVALID_CHARS = frozenset('<>:"\\|?*')


class ObservationError(ValueError):
    """The original package bytes could not be established for this occurrence."""


def _package_parts(path):
    if path.startswith(("/", "~")):
        return None
    components = path.split("/")
    if any(component in ("", ".", "..") or component.endswith((" ", "."))
           or _WINDOWS_DEVICE.fullmatch(component.split(".", 1)[0])
           or any(ord(c) < 32 or c in _INVALID_CHARS for c in component)
           for component in components):
        return None
    return components


def requests(program, entry, visit, steps, *, route_bound):
    if not (route_bound and program and entry["kind"] in ("business", "sub")):
        return []
    integrity = program.frontmatter.get("integrity")
    module = entry.get("doc") or program.entry_file
    doc = program.docs.get(module)
    if not (type(integrity) is dict and doc and integrity.get(module) == doc.source_sha256):
        return []
    function = doc.functions.get(entry.get("node"))
    if not isinstance(function, dict):
        return []
    result = []
    names = set()
    for step in steps:
        syscall = step.get("sys")
        match = _CALL.fullmatch(step["text"])
        if not (step.get("mode") == "sys_call" and not step.get("mixed") and syscall
                and syscall.get("name") == "sys.io.read" and syscall.get("valid") and match
                and function.get(step["key"]) == step["text"]):
            break
        path, name = match["path"], match["name"]
        if not (_package_parts(path) and type(integrity.get(path)) is str and _DIGEST.fullmatch(integrity[path])
                and syscall.get("store") == name):
            break
        if name in names:
            raise ObservationError("Consecutive package loads require distinct original store bindings.")
        names.add(name)
        result.append({"node": entry["name"], "visit": visit, "step": step["key"], "literal": step["text"],
                       "path": path, "binding": name, "module": module, "module_sha256": doc.source_sha256})
    return result


def _normal(path, directory):
    info = path.lstat()
    matches = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
    if not matches or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ObservationError("The package reference contains a redirected or unexpected file object.")
    return info


def _read_original(root, parts):
    if os.name != "nt":
        raise ObservationError("The isolated package-reference reader requires Windows.")

    import ctypes
    from ctypes import wintypes
    import msvcrt

    native = ctypes.WinDLL("kernel32", use_last_error=True)
    create_file = native.CreateFileW
    create_file.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                            wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    create_file.restype = wintypes.HANDLE
    close_handle = native.CloseHandle
    close_handle.argtypes = [wintypes.HANDLE]
    close_handle.restype = wintypes.BOOL
    drive_type = native.GetDriveTypeW
    drive_type.argtypes = [wintypes.LPCWSTR]
    drive_type.restype = wintypes.UINT
    invalid_handle = ctypes.c_void_p(-1).value

    def open_original(path, directory):
        access = 0x80 if directory else 0x80000000  # FILE_READ_ATTRIBUTES / GENERIC_READ
        share = 0x3 if directory else 0x1  # Never FILE_SHARE_DELETE, and no shared writes to the file.
        flags = 0x00200000 | (0x02000000 if directory else 0)  # OPEN_REPARSE_POINT / BACKUP_SEMANTICS
        handle = create_file(str(path), access, share, None, 3, flags, None)  # OPEN_EXISTING
        if handle in (None, invalid_handle):
            raise ctypes.WinError(ctypes.get_last_error())
        return handle

    package = Path(root).absolute()
    path = package.joinpath(*parts)
    directory = path.parent
    if not re.fullmatch(r"[A-Za-z]:\\", directory.anchor) or drive_type(directory.anchor) != 3:
        raise ObservationError("A local fixed drive is required for the bound package reference.")

    def exact_member(child):
        if not any(candidate.name == child.name for candidate in child.parent.iterdir()):
            raise ObservationError("A declared package path component is absent with that exact spelling.")

    with ExitStack() as held:
        for parent in (*reversed(directory.parents), directory):
            held.callback(close_handle, open_original(parent, True))
            _normal(parent, True)
            if parent != package and parent.is_relative_to(package):
                exact_member(parent)
        handle = open_original(path, False)
        try:
            exact_member(path)
            info = _normal(path, False)
            if info.st_nlink != 1 or info.st_size > LIMIT:
                raise ObservationError("The package reference has an unexpected link count or size.")
            descriptor = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
        except BaseException:
            close_handle(handle)
            raise
        with os.fdopen(descriptor, "rb") as stream:
            observed = os.fstat(stream.fileno())
            if not os.path.samestat(info, observed) or not stat.S_ISREG(observed.st_mode):
                raise ObservationError("The opened file is not the selected package reference.")
            raw = stream.read(LIMIT + 1)
        if len(raw) != observed.st_size:
            raise ObservationError("The package reference length changed during capture.")
    return raw


def _reject_shadow(cache_dir, parts):
    cursor = Path(cache_dir)
    for part in ("_work", *parts[:-1]):
        cursor /= part
        try:
            _normal(cursor, True)
        except FileNotFoundError:
            return
    try:
        (cursor / parts[-1]).lstat()
    except FileNotFoundError:
        return
    raise ObservationError("A run-local path shadows the package resource and requires its own read.")


def observe(program, trace_id, requested, cache_dir):
    digest = program.frontmatter["integrity"][requested["path"]]
    parts = _package_parts(requested["path"])
    if parts is None:
        raise ObservationError("The declared package path is not safely relative.")
    try:
        _reject_shadow(cache_dir, parts)
        raw = _read_original(program.dir, parts)
        _reject_shadow(cache_dir, parts)
        if sha256(raw).hexdigest() != digest:
            raise ObservationError("The package reference does not match its declared SHA-256.")
        text = raw.decode("utf-8-sig")
    except ObservationError:
        raise
    except (OSError, ValueError) as exc:
        raise ObservationError("The declared package reference is unreadable or invalid UTF-8.") from exc
    return dict(requested, trace_id=trace_id, bytes=len(raw), sha256=digest, text=text)


def receipt_path(store, trace_id, requested):
    identity = dumps([trace_id, requested["node"], requested["visit"], requested["step"]])
    return store.cache_dir / f"_package_reference.{sha256(identity.encode('utf-8')).hexdigest()}.json"
