"""Check built packages before anyone else sees them.

    python tools/check_dist.py                 # checks every wheel and source archive in dist/
    python tools/check_dist.py <file> ...      # checks the given files

What is checked:

* the wheel carries exactly the engine files the manifest calls "installed", each with the recorded
  SHA-256, and none of the repository-only ones (the engine's tests, release notes, test configuration);
* the wheel has the guide, the manifest, the type marker, the console command, and no runtime dependencies
  (the optional "dev" and "release" extras are allowed);
* the source archive holds the sources, tests and tools, and no caches or run data;
* **privacy** (the rules in tools/privacy_rules.py): no credential, no home-folder path, no e-mail address outside
  a short allow-list, in any file; no user or group name in the archive headers. Extra words to look for (a user name, a machine name) are given at run time
  through the environment variable SOULRUN_PRIVACY_WORDS (comma separated) - they are never written
  into this repository.

Exit code 0 when everything holds, 1 otherwise.
"""
from __future__ import annotations

import hashlib
import json
import re
import stat
import sys
import tarfile
import tomllib
import zipfile
from email import policy
from email.parser import Parser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import privacy_rules  # noqa: E402  - the rules every privacy check shares
from privacy_rules import private_directory as _private_directory  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "src" / "soulrun" / "engine_manifest.json"
ENGINE = "soulrun/soulrun_aiap/"
NOT_INSTALLED = ("tests/", "RELEASE", "pytest.ini")
RELATIVE_LINK = re.compile(r"\]\((?!https?://|mailto:)([^)\s]+)\)")
JUNIT_ROOT = re.compile(r"<testsuites?(?=[\s/>])")
XML_SPACE = re.compile(r"\s*")


def _member_paths(members: list[tuple[str, bool]], label: str) -> list[str]:
    """Reject ambiguous archive names before any member can be selected by its name."""
    problems, seen = [], set()
    for number, (name, directory) in enumerate(members, 1):
        normalized = name[:-1] if directory and name.endswith("/") else name
        parts = normalized.split("/")
        if not normalized or "\\" in normalized or ":" in normalized or \
                any(not part or part.endswith((".", " ")) for part in parts) or any(ord(c) < 32 or ord(c) == 127 for c in name):
            problems.append(f"the {label} contains an unsafe member path at entry {number}")
        if normalized.casefold() in seen:
            problems.append(f"the {label} contains a duplicate member path at entry {number}")
        if privacy_rules.sensitive_label(normalized):
            problems.append(f"the {label} contains a private member name at entry {number}")
        seen.add(normalized.casefold())
    return problems


def _local_material(names: list[str], label: str) -> list[str]:
    """Apply the same exclusions to source inputs and to both archive formats."""
    problems = []
    if any(privacy_rules.cache_path(name) for name in names):
        problems.append(f"the {label} contains a cache or run-data folder")
    problems += [f"the {label} contains a secrets file: {privacy_rules.safe_label(name)}"
                 for name in names if privacy_rules.private_file(name)]
    if _private_directory(names):
        problems.append(f"the {label} contains a private or local-configuration folder")
    return problems


def _junit_report(text: str) -> bool:
    pos = int(text.startswith("\ufeff"))
    while True:
        pos = XML_SPACE.match(text, pos).end()
        for opening, closing in (("<?", "?>"), ("<!--", "-->")):
            if text.startswith(opening, pos):
                end = text.find(closing, pos + len(opening))
                if end == -1:
                    return False
                pos = end + len(closing)
                break
        else:
            return JUNIT_ROOT.match(text, pos) is not None


def _privacy(name: str, data: bytes, problems: list[str]) -> None:
    name = privacy_rules.safe_label(name)
    if data.startswith(b"SQLite format 3\0"):
        problems.append(f"raw SQLite database in {name}")
        return
    text = privacy_rules.text_of(data)                 # UTF-16 too: a path written by a Windows tool
    if _junit_report(text):
        problems.append(f"raw JUnit report in {name}")
    findings = []
    for view in privacy_rules.scan_views(text):
        for label, _ in privacy_rules.credentials(view)[:1]:
            findings.append(f"credential ({label}) in {name}")
        if privacy_rules.home_paths(view):
            findings.append(f"home-folder path in {name}")
        if privacy_rules.emails(view):
            findings.append(f"unapproved e-mail address in {name}")
        if privacy_rules.URL_USERINFO.search(view):
            findings.append(f"URL user information in {name}")
        if privacy_rules.PERSONAL_SID.search(view):
            findings.append(f"personal SID in {name}")
        if privacy_rules.contains_private_word(view):
            findings.append(f"a word from SOULRUN_PRIVACY_WORDS appears in {name}")
    problems.extend(dict.fromkeys(findings))


def _own_files() -> set[str]:
    """SoulRun's own files a wheel installs: what src/soulrun holds, its engine aside (the manifest lists those)."""
    package = ROOT / "src" / "soulrun"
    return {"soulrun/" + p.relative_to(package).as_posix() for p in package.rglob("*")
            if p.is_file() and p.relative_to(package).parts[0] != "soulrun_aiap" and "__pycache__" not in p.parts
            and p.suffix != ".pyc"}


# The records a wheel carries about itself (the build backend writes them), and the license files it copies there.
DIST_INFO = {"METADATA", "WHEEL", "RECORD", "entry_points.txt", "licenses/LICENSE", "licenses/NOTICE"}


def _dist_info(name: str) -> bool:
    top, _, rest = name.partition("/")
    return top.startswith("soulrun-") and top.endswith(".dist-info") and rest in DIST_INFO


def _sdist_tops() -> set[str]:
    """What may sit at the top of a source archive: pyproject.toml's sdist include list, and the three files the
    build backend adds itself."""
    include = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["hatch"]["build"]["targets"]["sdist"]["include"]
    return {entry.strip("/") for entry in include} | {"PKG-INFO", "pyproject.toml", ".gitignore"}


def check_wheel(path: Path) -> list[str]:
    problems: list[str] = []
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    expected = {name: sha for name, sha in manifest["files"].items() if not name.startswith(NOT_INSTALLED)}
    with zipfile.ZipFile(path) as wheel:
        members = wheel.infolist()
        if wheel.comment or any(m.comment or m.extra for m in members):
            problems.append("the wheel contains unexpected comments or extra header fields")
        problems += _member_paths([(m.orig_filename, m.is_dir()) for m in members], "wheel")
        if any(stat.S_IFMT(m.external_attr >> 16) not in (0, stat.S_IFDIR if m.is_dir() else stat.S_IFREG) for m in members):
            problems.append("the wheel contains a link or special member")
        if problems:
            return problems
        by_name = {m.filename: m for m in members}
        names = list(by_name)
        metadata_roots = {name.split("/", 1)[0] for name in names if name.split("/", 1)[0].casefold().endswith(".dist-info")}
        if len(metadata_roots) != 1:
            problems.append("the wheel must contain exactly one .dist-info directory")
        engine = {name[len(ENGINE):]: hashlib.sha256(wheel.read(info)).hexdigest()
                  for name, info in by_name.items() if name.startswith(ENGINE) and not info.is_dir()}
        for name in sorted(set(expected) - set(engine)):
            problems.append(f"engine file missing from the wheel: {name}")
        for name in sorted(set(engine) - set(expected)):
            problems.append(f"file in the wheel's engine folder that the manifest does not install: {name}")
        for name in sorted(set(engine) & set(expected)):
            if engine[name] != expected[name]:
                problems.append(f"engine file differs from the manifest: {name}")
        for required in ("soulrun/__init__.py", "soulrun/guide.txt", "soulrun/engine_manifest.json", "soulrun/py.typed",
                         "soulrun/_agent_text.py", "soulrun/cli.py", "soulrun/host.py", "soulrun/engine_node.aisop.json"):
            if required not in names:
                problems.append(f"missing from the wheel: {required}")
        problems += _local_material(names, "wheel")
        own = _own_files()                             # a list of what is shipped, not of what is kept out
        problems += [f"file in the wheel that SoulRun does not ship: {name}" for name in names
                     if not name.startswith(ENGINE) and name not in own and not _dist_info(name)]
        info = next((n for n in names if _dist_info(n) and n.endswith("/METADATA")), None)
        entry = next((n for n in names if _dist_info(n) and n.endswith("/entry_points.txt")), None)
        metadata = wheel.read(by_name[info]).decode("utf-8") if info else ""
        headers = Parser(policy=policy.default).parsestr(metadata, headersonly=True)
        # Accept only the two simple extra markers emitted by this project's build.
        optional = re.compile(r"""[^;]+;\s*extra\s*==\s*(['"])(?:dev|release)\1\s*""")
        if headers.defects or any(not optional.fullmatch(req) for req in headers.get_all("Requires-Dist", [])):
            problems.append("the wheel declares a runtime dependency; SoulRun must have none")
        if not entry or "soulrun = soulrun.cli:main" not in wheel.read(by_name[entry]).decode("utf-8"):
            problems.append("the wheel does not install the soulrun command")
        description = headers.get_payload()
        if not description.strip():
            problems.append("the wheel carries no long description (README.md)")
        relative = RELATIVE_LINK.findall(description)
        if relative:                                 # on a package index the README stands alone (tools/pypi_readme.py)
            problems.append("the long description links relatively, which leads nowhere on a package index: "
                            + privacy_rules.safe_label(relative[0]))
        for member in members:
            if not member.is_dir():
                _privacy(f"{path.name}:{member.filename}", wheel.read(member), problems)
        print(f"{privacy_rules.safe_label(path.name)}: {len(names)} files, "
              f"{len(engine)} engine files (manifest installs {len(expected)})")
    return problems


def _unexpected_gzip_metadata(path: Path) -> bool:
    # Hatch emits no optional fields. tarfile may store the archive's own basename.
    with path.open("rb") as stream:
        header = stream.read(10)
        if len(header) != 10 or header[:3] != b"\x1f\x8b\x08" or header[3] & (4 | 16):
            return True
        if header[3] & 8:
            expected = path.stem.encode("latin-1") + b"\0"
            return privacy_rules.sensitive_label(path.stem) or stream.read(len(expected)) != expected
    return False


def check_sdist(path: Path) -> list[str]:
    problems: list[str] = []
    if _unexpected_gzip_metadata(path):
        problems.append("the source archive contains unexpected gzip header metadata")
    with tarfile.open(path) as archive:
        members = archive.getmembers()
        problems += _member_paths([(m.name, m.isdir()) for m in members], "source archive")
        if any(not (m.isfile() or m.isdir()) for m in members):
            problems.append("the source archive contains a link or special member")
        roots = {m.name.split("/", 1)[0] for m in members}
        if len(roots) != 1 or not next(iter(roots), "").startswith("soulrun-") or \
                any("/" not in m.name.rstrip("/") for m in members if not m.isdir()):
            problems.append("the source archive must have one source root containing every file")
        if problems:
            return problems
        names = [m.name.split("/", 1)[1] if "/" in m.name else m.name for m in members if m.isfile()]
        for required in ("pyproject.toml", "README.md", "LICENSE", "NOTICE", "src/soulrun/__init__.py",
                         "src/soulrun/soulrun_aiap/main.aisop.json", "tests/conftest.py", "tools/sync_engine.py",
                         "tools/check_docs.py", "GUIDE.md", "INSTALL.md", "docs/README.md", ".github/workflows/ci.yml"):
            if required not in names:
                problems.append(f"missing from the source archive: {required}")
        all_names = [m.name.split("/", 1)[1] for m in members if "/" in m.name]
        problems += _local_material(all_names, "source archive")
        tops, allowed = sorted({name.split("/", 1)[0] for name in names}), _sdist_tops()
        problems += [f"in the source archive but not in pyproject.toml's sdist include list: {top}" for top in tops if top not in allowed]
        owners = sorted({(m.uname, m.gname) for m in members if m.uname or m.gname})
        if owners:
            problems.append(f"the source archive records {len(owners)} user/group name(s) in its headers")
        if archive.pax_headers or any(m.uid or m.gid or m.pax_headers.keys() - {"path", "mtime"} for m in members):
            problems.append("the source archive headers contain numeric owners or unexpected extended metadata")
        for member in members:
            if member.isfile():
                _privacy(f"{path.name}:{member.name}", archive.extractfile(member).read(), problems)
        print(f"{privacy_rules.safe_label(path.name)}: {len(names)} files")
    return problems


def main(argv: list[str]) -> int:
    targets = [Path(a) for a in argv] or sorted((ROOT / "dist").glob("soulrun-*"))
    if not targets:
        print("nothing to check: build first (python -m build)")
        return 1
    problems: list[str] = []
    checked = 0
    for target in targets:
        if not target.is_file():
            problems.append(f"no such file: {privacy_rules.safe_label(target.name)}")
        elif target.suffix == ".whl" or target.name.endswith(".tar.gz"):
            try:
                problems += check_wheel(target) if target.suffix == ".whl" else check_sdist(target)
            except (OSError, EOFError, ValueError, RuntimeError, tarfile.TarError, zipfile.BadZipFile) as exc:
                # Archive errors can include full local paths and untrusted member names.
                problems.append(f"package could not be verified ({type(exc).__name__})")
            checked += 1
        else:
            problems.append(f"not a package (a .whl or a .tar.gz): {privacy_rules.safe_label(target.name)}")
    if not checked:
        problems.append("no package was checked")
    for line in problems:
        print("PROBLEM:", line)
    print("OK" if not problems else f"{len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
