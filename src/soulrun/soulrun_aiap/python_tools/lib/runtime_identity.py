"""Public SoulRun identity; preserve the inherited runtime's feature boundaries."""
from hashlib import sha256
import os
from pathlib import Path
import re
import stat

NAME = 'soulrun_aiap'
VERSION = '1.0.3'
HOMEPAGE = 'https://soulrun.dev'
LICENSE_URL = 'https://github.com/AIXP-Labs/SoulRun/blob/main/LICENSE'
COPYRIGHT = 'Copyright 2026 AIXP Labs AIXP.dev | SoulRun.dev'


def installed_digest():
    """Return the installed engine resource digest defined by the SoulRun manifest."""
    from .run_store import os_path, read_bytes

    root = Path(__file__).resolve().parents[2]
    ignored_dirs = {'__pycache__', '.pytest_cache', '.execution_cache'}
    excluded_prefixes = ('tests/', 'RELEASE', 'pytest.ini')
    files = {}
    pending = [(os_path(root), '')]
    while pending:
        directory, prefix = pending.pop()
        with os.scandir(directory) as entries:
            for entry in entries:
                relative = prefix + entry.name
                if entry.name in ignored_dirs or relative.startswith(excluded_prefixes):
                    continue
                directory_entry = entry.is_dir()
                if (directory_entry and relative == 'tests') or (
                        not directory_entry and entry.name != '.pyc' and entry.name.endswith('.pyc')):
                    continue
                # Use fresh no-follow metadata, not Windows' cached enumeration attributes.
                info = os.lstat(entry.path)
                if getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT \
                        or not (stat.S_ISDIR if directory_entry else stat.S_ISREG)(info.st_mode):
                    raise OSError(f'Engine resource is not an ordinary file or directory: {entry.path}')
                if directory_entry:
                    pending.append((entry.path, relative + '/'))
                else:
                    files[relative] = sha256(read_bytes(entry.path)).hexdigest()
    return sha256(''.join(f'{name}\0{digest}\n' for name, digest in sorted(files.items())).encode('utf-8')).hexdigest()


def revision_match(version):
    # This is a compatibility selector, never a rewritten persisted version. Every SoulRun 1.x engine (1.0.0 and any later
    # 1.y.z) carries the feature set the inherited 7.0.0-alpha.155 runtime enabled, so a run recorded by an earlier 1.x
    # version keeps its features after an upgrade. A feature added after 1.0.0 is switched by its own name, never by
    # comparing release numbers against this selector.
    text = str(version or '')
    compatible = re.fullmatch(r'1\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)'
                              r'(?:(?:-(?:alpha|beta|rc)\.(?:0|[1-9]\d*))'
                              r'|(?:(?:a|b|rc)\d+)?(?:\.post\d+)?(?:\.dev\d+)?)', text)
    inherited = '7.0.0-alpha.155' if compatible else text
    return re.fullmatch(r'7\.0\.0-alpha\.(\d+)', inherited)
