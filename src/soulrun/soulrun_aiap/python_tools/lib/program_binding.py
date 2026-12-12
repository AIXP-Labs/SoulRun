"""Raw program identity. No business/history scan, semantic inference or writes."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import stat


_INITIAL_UNREADABLE = 'initial_unreadable'
_CANONICAL_EXTERNAL = re.compile(r'[A-Za-z_][A-Za-z0-9_]*\.aisop\.json')
_FILE_IDENTITY_FIELDS = ('st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_ctime_ns')
_SIGNATURE_FIELDS = (*_FILE_IDENTITY_FIELDS, 'parent_dev', 'parent_ino', 'reason')


def _ordinary_info(path, *, directory=False):
    value = path.lstat()
    kind_is_correct = stat.S_ISDIR if directory else stat.S_ISREG
    if not kind_is_correct(value.st_mode) or not value.st_dev or not value.st_ino:
        raise ValueError('Unknown local file identity')
    if getattr(value, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError('Reparse targets do not establish this identity')
    if not directory and value.st_nlink != 1:
        raise ValueError('Expected a single-link regular file')
    return value


def _windows_legacy_matches(original, directory, file_id, parent_id, root_volume,
                            file_legacy, parent_legacy, volume_serial):
    # A legacy serial is not proof of a full volume ID. Anchor both objects to
    # the same full volume, with each native file ID bound to its lstat identity.
    return (bool(file_id[0] and parent_id[0] and volume_serial)
            and file_id[0] == parent_id[0] == root_volume
            and file_id[1] == original.st_ino and parent_id[1] == directory.st_ino
            and file_legacy == (original.st_dev, original.st_ino)
            and parent_legacy == (directory.st_dev, directory.st_ino)
            and original.st_dev == directory.st_dev == volume_serial)


def _windows_sharing_identity(path):
    """Prove ERROR_SHARING_VIOLATION on a regular original file, without reading it."""
    import ctypes
    from ctypes import wintypes

    class FileIdInfo(ctypes.Structure):
        _fields_ = [('device', ctypes.c_uint64), ('file', ctypes.c_ubyte * 16)]

    native = ctypes.WinDLL('kernel32', use_last_error=True)
    get_id = native.GetFileInformationByHandleEx
    get_id.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
    get_id.restype = wintypes.BOOL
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
    invalid = (None, ctypes.c_void_p(-1).value)
    path = path.absolute()
    if not re.fullmatch(r'[A-Za-z]:\\', path.anchor) or drive_type(path.anchor) != 3:
        return None

    def native_id(handle):
        observed = FileIdInfo()
        if not get_id(handle, 18, ctypes.byref(observed), ctypes.sizeof(observed)):
            return None
        return observed.device, int.from_bytes(bytes(observed.file), 'little')

    def matches_legacy(metadata, parent, file_id, parent_id, original, directory):
        class LegacyInfo(ctypes.Structure):
            _fields_ = [('attributes', wintypes.DWORD), ('creation', wintypes.FILETIME),
                        ('access', wintypes.FILETIME), ('write', wintypes.FILETIME),
                        ('volume', wintypes.DWORD), ('size_high', wintypes.DWORD),
                        ('size_low', wintypes.DWORD), ('links', wintypes.DWORD),
                        ('index_high', wintypes.DWORD), ('index_low', wintypes.DWORD)]

        volume_info = native.GetVolumeInformationByHandleW
        volume_info.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD,
                                ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD),
                                ctypes.POINTER(wintypes.DWORD), wintypes.LPWSTR, wintypes.DWORD]
        volume_info.restype = wintypes.BOOL
        serial = wintypes.DWORD()
        filesystem = ctypes.create_unicode_buffer(32)
        if not volume_info(metadata, None, 0, ctypes.byref(serial), None, None, filesystem, len(filesystem)):
            return False
        if filesystem.value != 'NTFS' or serial.value != original.st_dev:
            return False

        root = create(path.anchor, 0x80, 0x3, None, 3, 0x02200000, None)
        if root in invalid:
            return False
        try:
            root_id = native_id(root)
        finally:
            root_closed = close(root)
        if not root_closed or root_id is None:
            return False

        legacy_info = native.GetFileInformationByHandle
        legacy_info.argtypes = [wintypes.HANDLE, ctypes.POINTER(LegacyInfo)]
        legacy_info.restype = wintypes.BOOL

        def legacy_id(handle, *, is_directory=False):
            info = LegacyInfo()
            if not legacy_info(handle, ctypes.byref(info)):
                return None
            if info.attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                return None
            if bool(info.attributes & stat.FILE_ATTRIBUTE_DIRECTORY) != is_directory:
                return None
            if not is_directory and info.links != 1:
                return None
            return info.volume, (info.index_high << 32) | info.index_low

        return _windows_legacy_matches(original, directory, file_id, parent_id, root_id[0], legacy_id(metadata),
                                       legacy_id(parent, is_directory=True), serial.value)

    ancestors = (*reversed(path.parent.parents), path.parent)
    before = [_ordinary_info(parent, directory=True) for parent in ancestors]
    original = _ordinary_info(path)
    # READ_ATTRIBUTES, sharing reads and writes only, OPEN_EXISTING and OPEN_REPARSE_POINT.
    metadata = create(str(path), 0x80, 0x3, None, 3, 0x00200000, None)
    if metadata in invalid:
        return None
    record = None
    parent = parent_id = None
    try:
        observed = native_id(metadata)
        if observed is None or not observed[0] or observed[1] != original.st_ino:
            return None
        if observed[0] != original.st_dev:
            # Hold the directory itself through the final path check.
            parent = create(str(path.parent), 0x80, 0x3, None, 3, 0x02200000, None)
            if parent in invalid:
                return None
            parent_id = native_id(parent)
            if parent_id is None or not matches_legacy(metadata, parent, observed, parent_id, original, before[-1]):
                return None
        access = create(str(path), 0x80000000, 0x7, None, 3, 0x00200000, None)
        if access not in invalid:
            if not close(access):
                return None
        elif ctypes.get_last_error() == 32:
            current = _ordinary_info(path)
            after = [_ordinary_info(parent, directory=True) for parent in ancestors]
            signature = {key: getattr(original, key) for key in _FILE_IDENTITY_FIELDS}
            if signature == {key: getattr(current, key) for key in _FILE_IDENTITY_FIELDS} \
                    and all(os.path.samestat(left, right) for left, right in zip(before, after)) \
                    and (parent is None or native_id(metadata) == observed and native_id(parent) == parent_id):
                record = dict(signature, reason='windows_sharing_violation',
                              parent_dev=after[-1].st_dev, parent_ino=after[-1].st_ino)
    finally:
        parent_closed = parent in invalid or close(parent)
        closed = close(metadata)
    return record if closed and parent_closed else None


def _sharing_identity(path):
    if os.name != 'nt' or not _CANONICAL_EXTERNAL.fullmatch(path.name):
        return None
    try:
        return _windows_sharing_identity(path)
    except (OSError, ValueError):
        return None


def read_files(directory, *, blocked=None):
    root = Path(directory)
    names = sorted(p.name for p in root.glob('*.aisop.json')) if root.is_dir() else []
    raw, errors = {}, {}
    for name in names + ['AIAP.md']:
        try:
            raw[name] = (root / name).read_bytes()
        except FileNotFoundError:
            if name != 'AIAP.md':
                errors[name] = 'MISSING_DURING_READ'
            else:
                try:
                    (root / name).lstat()
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    errors[name] = type(exc).__name__
                else:
                    errors[name] = 'MISSING_DURING_READ'
        except OSError as exc:
            claim = _sharing_identity(root / name) if blocked is not None and isinstance(exc, PermissionError) else None
            if claim is not None:
                blocked[name] = claim
            else:
                errors[name] = type(exc).__name__
    if not root.is_dir():
        errors['.'] = 'DIRECTORY_UNAVAILABLE'
    return raw, errors


def identity(directory, entry_file, raw, errors, blocked=None):
    result = dict(directory=str(Path(directory).resolve()), entry_file=entry_file,
                  files={name: dict(bytes=len(value), sha256=hashlib.sha256(value).hexdigest())
                         for name, value in raw.items()}, errors=errors)
    if blocked:
        result[_INITIAL_UNREADABLE] = blocked
    return result


def _plain_normal_entry(raw, errors, entry_file):
    from . import aisop_parse
    import json

    if entry_file not in raw or 'AIAP.md' in raw or 'AIAP.md' in errors:
        return False
    try:
        document = aisop_parse.parse_aisop_document(json.loads(raw[entry_file].decode('utf-8-sig')))
    except (ValueError, UnicodeError, aisop_parse.AisopFormatError):
        return False
    system, user = document['system'], document['user']
    return (document['shape'] == 'array2' and system.get('protocol') == 'AISOP V1.0.0'
            and system.get('loading_mode', 'normal') == 'normal' and 'dispatch_requirements' not in system
            and user.get('instruction') == 'RUN aisop.main' and 'aisp_contract' not in user)


def observe_run(directory, entry_file, *, inspect_blocked):
    blocked = {}
    raw, errors = read_files(directory, blocked=blocked if inspect_blocked else None)
    if blocked and not _plain_normal_entry(raw, errors, entry_file):
        errors.update((name, 'PermissionError') for name in blocked)
        blocked.clear()
    return raw, errors, blocked


def capture_run(directory, entry_file):
    return identity(directory, entry_file, *observe_run(directory, entry_file, inspect_blocked=True))


def capture(directory, entry_file):
    return identity(directory, entry_file, *read_files(directory))


def differences(expected, actual):
    for binding in (expected, actual):
        if not isinstance(binding, dict) or not isinstance(binding.get('files'), dict) \
                or not isinstance(binding.get('errors'), dict) or not binding.get('directory') or not binding.get('entry_file'):
            return [dict(kind='BASELINE_INVALID')]
        blocked = binding.get(_INITIAL_UNREADABLE, {})
        if not isinstance(blocked, dict) or any(
                type(name) is not str or not _CANONICAL_EXTERNAL.fullmatch(name)
                or name == binding['entry_file'] or name in binding['files'] or name in binding['errors']
                or not isinstance(claim, dict) or set(claim) != set(_SIGNATURE_FIELDS)
                or claim['reason'] != 'windows_sharing_violation'
                or any(type(claim[key]) is not int for key in _SIGNATURE_FIELDS if key != 'reason')
                or not all(claim[key] > 0 for key in ('st_dev', 'st_ino', 'parent_dev', 'parent_ino'))
                for name, claim in blocked.items()):
            return [dict(kind='BASELINE_INVALID')]
    rows = []
    initial = expected.get(_INITIAL_UNREADABLE, {})
    observed = actual.get(_INITIAL_UNREADABLE, {})
    for name in sorted(initial.keys() | observed.keys()):
        if initial.get(name) != observed.get(name):
            rows.append(dict(kind='UNREADABLE', file=name, reason='INITIAL_UNREADABLE_IDENTITY_CHANGED'))
    for key in ('directory', 'entry_file'):
        if expected.get(key) != actual.get(key):
            rows.append(dict(kind='IDENTITY_CHANGED', file=key, expected=expected.get(key), actual=actual.get(key)))
    for name in sorted(set(expected['files']) | set(actual['files'])):
        before, after = expected['files'].get(name), actual['files'].get(name)
        if before != after:
            rows.append(dict(kind='ADDED' if before is None else 'REMOVED' if after is None else 'CHANGED',
                             file=name, expected=before, actual=after))
    for name, reason in actual['errors'].items():
        rows.append(dict(kind='UNREADABLE', file=name, reason=reason))
    if expected['errors']:
        rows.append(dict(kind='BASELINE_UNREADABLE', files=expected['errors']))
    return rows
