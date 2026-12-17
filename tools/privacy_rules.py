"""What must never be published: credentials, and paths or addresses that name a person or a machine.

One set of rules for every check that reads SoulRun's files before they leave this machine: tools/check_dist.py (each
file of a built package), tools/check_docs.py (the documents) and the tests (the source tree, including this file).
"""
from __future__ import annotations

import fnmatch
import os
import re
import unicodedata
from collections.abc import Iterator
from urllib.parse import unquote

# Folders a package must never carry: caches, run data (the users' own words), kept engines, a repository.
CACHES = ("__pycache__", ".pytest_cache", ".execution_cache", ".ruff_cache", ".mypy_cache", ".soulrun", ".soulrun_cache",
          ".engine_backups", ".git")
PRIVATE_DIRS = frozenset({".claude", ".codex", ".gemini", ".opencode", ".cursor", ".vscode", ".idea",
                          ".ssh", ".aws", ".azure", ".kube", ".docker", ".private-evidence"})
PRIVATE_CONFIG = {(".config", "gcloud"), (".config", "gh"), (".config", "opencode"),
                  (".local", "share", "opencode")}
LOCAL_PATTERNS = (".venv*", "venv", "venv-*", "env", ".wheel-smoke", ".tox", ".nox",
                  "dist", "build", "release-dist", "release-dist-*", "htmlcov", "*.egg-info", "*.egg",
                  "soulrun-message-*", "soulrun-smoke-*", "soulrun-preflight-*")
LOGIN_FILES = frozenset({".pypirc", ".npmrc", ".netrc", "_netrc", ".git-credentials", ".claude.json",
                         "auth.json", "credentials.json"})
SSH_KEYS = frozenset({"id_dsa", "id_ecdsa_sk", "id_ed25519_sk", "id_rsa", "id_ed25519", "id_ecdsa"})
LOCAL_CREDENTIALS = LOGIN_FILES | SSH_KEYS | {".envrc", ".envrc.local", "pip.ini", "application_default_credentials.json",
                                              "service-account.json"}
BACKUP_SUFFIXES = ("", "~", ".bak", ".old")
PRIVATE_FILES = {base + suffix for base in LOCAL_CREDENTIALS for suffix in BACKUP_SUFFIXES} | {
    ".env~", ".python_history", ".bash_history", ".zsh_history", "consolehost_history.txt",
    ".coverage", "coverage.xml", "coverage.json", "junit.xml", "pytest-report.xml", ".ds_store", "thumbs.db", "desktop.ini",
}
GIT_CREDENTIALS = {"credentials" + suffix for suffix in BACKUP_SUFFIXES}
PIP_CONFIGS = {"pip.conf" + suffix for suffix in BACKUP_SUFFIXES}
LOGIN_BACKUPS = tuple(base + ".backup" for base in LOCAL_CREDENTIALS)
KEY_TYPES = (".pem", ".key", ".p12", ".pfx")
KEY_SUFFIXES = tuple(ext + suffix for ext in KEY_TYPES for suffix in BACKUP_SUFFIXES)
LOG_SUFFIXES = (".log", ".log.old", ".log.gz", ".log.xz", ".log.bz2")
PRIVATE_PATTERNS = ("junit[-_.]*.xml", "pytest-report[-_.]*.xml", "*.log.[0-9]*", "*.log-[0-9]*",
                    "soulrun-answer-*.txt", "soulrun-*.tar.gz", "*.whl", "*.swp", "*.swo", "*.py[cod]",
                    *(f"*{ext}.backup*" for ext in KEY_TYPES))
SQLITE_SIDECARS = tuple(f".{ext}-{kind}" for ext in ("db", "sqlite", "sqlite3") for kind in ("wal", "shm", "journal"))


def cache_path(name: str) -> bool:
    return any(part in CACHES for part in name.casefold().split("/"))


def _local_config(parts: list[str], i: int) -> bool:
    """Match credentials and pip.conf only in their local configuration directories."""
    base = parts[i]
    parent = parts[max(0, i - 2):i]
    if parent == [".config", "git"]:
        return base.startswith("credentials.backup") or base in GIT_CREDENTIALS
    return (base in PIP_CONFIGS or base.startswith("pip.conf.backup")) and (
        parent == [".config", "pip"] or parent[-1:] == [".pip"])


def private_file(name: str) -> bool:
    """Refuse local files by name, including files disguised as directories."""
    parts = name.casefold().split("/")
    for i, base in enumerate(parts):
        if base == ".env.example" and i == len(parts) - 1:
            continue
        if (base == ".env" or base.startswith(".env.") or _local_config(parts, i)
                or base.startswith(LOGIN_BACKUPS) or base.endswith(KEY_SUFFIXES)
                or base in PRIVATE_FILES or base.startswith(".coverage.") or base.endswith(SQLITE_SIDECARS)
                or base.endswith(LOG_SUFFIXES) or ".private." in base
                or any(fnmatch.fnmatchcase(base, pat) for pat in PRIVATE_PATTERNS)):
            return True
    return False


def private_directory(names: list[str]) -> bool:
    for name in names:
        parts = name.casefold().split("/")
        # Interrupted engine replacement: source checkout/sdist versus installed wheel.
        package = parts[1:3] if parts[0] == "src" else parts[:2]
        if package in (["soulrun", "soulrun_aiap.new"], ["soulrun", "soulrun_aiap.old"]):
            return True
        if any(part in PRIVATE_DIRS or any(fnmatch.fnmatchcase(part, p) for p in LOCAL_PATTERNS) for part in parts):
            return True
        if any(tuple(parts[i:i + size]) in PRIVATE_CONFIG for i in range(len(parts)) for size in (2, 3)):
            return True
    return False


# Credentials, by the shape their issuers give them.
CREDENTIALS = {
    "PyPI or TestPyPI token": re.compile(r"(?<![A-Za-z0-9_-])pypi-AgE[A-Za-z0-9_-]{20,}"),
    "API key": re.compile(r"(?<![A-Za-z0-9_-])sk-(?:proj-|svcacct-|ant-(?:api\d\d-)?)?[A-Za-z0-9_-]{20,}"),
    "GitHub token": re.compile(r"(?<![A-Za-z0-9_])(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{20,})"),
    "npm token": re.compile(r"(?<![A-Za-z0-9_])npm_[A-Za-z0-9]{30,}"),
    "AWS access key": re.compile(r"(?<![A-Z0-9])(?:AKIA|ASIA)[0-9A-Z]{16}(?![A-Z0-9])"),
    "Slack token": re.compile(r"(?<![A-Za-z0-9])xox[abprs]-[A-Za-z0-9-]{10,}"),
    "Hugging Face token": re.compile(r"(?<![A-Za-z0-9_])hf_[A-Za-z0-9]{30,}"),
    "Google API key": re.compile(r"(?<![A-Za-z0-9_-])AIza[0-9A-Za-z_-]{35}"),
    "Telegram bot token": re.compile(r"(?<![0-9])[0-9]{8,10}:AA[A-Za-z0-9_-]{33}(?![A-Za-z0-9_-])"),
    "private key": re.compile(r"-----BE" r"GIN (?:[A-Z0-9]+ )*PRIVATE KEY-----"),
    "HTTP authorization": re.compile(r"""\bauthorization["']?\s*:\s*["']?(?:bearer|basic)[ \t]+[\w.+~/=-]{12,}""", re.I),
}

# A person's home folder, written any of the ways tools write one. The neutral examples SoulRun's files use -
# D:/dir/... and /home/user/... (tools/clean_engine.py writes them in place of real ones) - are not traces.
HOME_PATHS = (
    re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:(?:\\\\|\\|/)+users(?:\\\\|\\|/)+(?!(?:public|default|all users)\b)[^\\/\s\"'*<>|]+", re.I),
    re.compile(r"(?<![\w.])/home/(?!user(?![\w.-]))[\w.-]+"),
    re.compile(r"(?<![\w.])/Users/(?!Shared(?![\w.-]))[\w.-][^/\s\"']*"),
    re.compile(r"(?<![\w.])/ro" r"ot(?:/|\b)(?![-.])"),
    re.compile(r"(?<![\w.])/(?:mnt/)?[a-z]/users/[^/\s\"']+", re.I),             # a Windows home seen from Git Bash or WSL
    re.compile(r"\\\\wsl(?:\$|\.localhost)\\", re.I),                              # a WSL file share
)

EMAIL = re.compile(r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
ALLOWED_EMAILS = {"noreply@soulrun.dev", "user@example.com"}
URL_USERINFO = re.compile(r"""\b(?:https?|ftp|wss?|postgres(?:ql)?|mysql|rediss?|mongodb(?:\+srv)?)://[^\s/@?#<>"']+@""", re.I)
PERSONAL_SID = re.compile(r"\bS-1-5-21(?:-\d+){4}\b", re.I)


def text_of(data: bytes) -> str:
    """A file's text for these checks: UTF-16 when it starts with its byte-order mark, else UTF-8 (bad bytes replaced)."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return data.decode("utf-16")
        except UnicodeDecodeError:
            pass
    return data.decode("utf-8", "replace")


def credentials(text: str) -> list[tuple[str, int]]:
    """(label, offset) of every credential in the text."""
    return sorted((label, m.start()) for label, pattern in CREDENTIALS.items() for m in pattern.finditer(text))


def home_paths(text: str) -> list[tuple[str, int]]:
    """(the path as written, shortened; offset) of every home-folder path in the text."""
    return sorted((m.group(0)[:60], m.start()) for pattern in HOME_PATHS for m in pattern.finditer(text))


def emails(text: str) -> list[tuple[str, int]]:
    """(address, offset) of every e-mail address that is not one of SoulRun's own."""
    if "@" not in text:
        return []
    return [(m.group(0), m.start()) for m in EMAIL.finditer(text)
            if m.group(0).lower() not in ALLOWED_EMAILS]


def contains_private_word(text: str) -> bool:
    """Optional local markers are supplied at check time and never included in findings."""
    markers = os.environ.get("SOULRUN_PRIVACY_WORDS", "")
    if not markers:
        return False
    lowered = text.casefold()
    return any(word.strip().casefold() in lowered for word in markers.split(",") if word.strip())


def scan_views(text: str) -> Iterator[str]:
    """Always keep the original boundaries. Decode once; never rewrite source or link targets."""
    yield text
    folded = unicodedata.normalize("NFKC", text)
    if folded != text:
        yield folded
    if "%" in folded:
        decoded = unicodedata.normalize("NFKC", unquote(folded))
        if decoded != folded and decoded != text:
            yield decoded


def sensitive_label(value: str) -> bool:
    """Do not echo private values, control characters or directional overrides."""
    return any(credentials(text) or home_paths(text) or emails(text) or URL_USERINFO.search(text)
               or PERSONAL_SID.search(text) or contains_private_word(text)
               or re.search(r"[\x00-\x1f\x7f-\x9f\u2028-\u202e\u2066-\u2069]", text)
               for text in scan_views(value))


def safe_label(value: str) -> str:
    return "<redacted>" if sensitive_label(value) else value
