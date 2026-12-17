"""Release-only archive boundaries; every payload here is synthetic, never extracted."""
from __future__ import annotations

import copy
import io
import stat
import tarfile
import zipfile

import pytest

from test_dist import checker as checker, make_wheel


REQUIRED = (
    'pyproject.toml', 'README.md', 'LICENSE', 'NOTICE', 'src/soulrun/__init__.py',
    'src/soulrun/soulrun_aiap/main.aisop.json', 'tests/conftest.py', 'tools/sync_engine.py',
    'tools/check_docs.py', 'GUIDE.md', 'INSTALL.md', 'docs/README.md', '.github/workflows/ci.yml',
)
PRIVATE = (
    'local/pip.ini.backup', 'nested/.pip/pip.conf.backup.2', '.config/pip/pip.conf.backup',
    'local/application_default_credentials.json.backup', 'docs/service-account.json.backup.1',
    'keys/id_ed25519_sk.backup.3', 'keys/key.pem.backup', 'keys/key.key.backup.1',
    'local/.envrc.backup', 'local/.envrc.local.bak',
    'nested/.env.example/values.txt', '.pip/pip.conf', 'nested/.config/pip/pip.conf', 'local/pip.ini',
    'nested/.config/git/credentials.bak', '.config/git/credentials~', '.git-credentials.old',
    '.pypirc.old', '.npmrc.backup.1', '_netrc.bak', '_netrc~', '.netrc.backup', '.claude.json.bak',
    'keys/id_ecdsa~', 'keys/id_ed25519_sk.bak', 'keys/client.key.old', 'keys/cert.pem.bak', 'client.pfx~',
    'logs/session.log.gz', 'logs/session.log-20261216', 'logs/session.log.old',
    'local/.python_history', 'local/.bash_history', 'local/.zsh_history', 'local/ConsoleHost_history.txt',
    'soulrun-preflight-synthetic/engine_node.aisop.json', 'soulrun-smoke-synthetic/aiap/program.json',
    '.env~', '.pypirc.bak', '.npmrc~', '.netrc.old', '.git-credentials.bak', 'auth.json.old',
    'credentials.json.backup.1', 'id_ed25519.bak', 'id_rsa~', '.config/opencode/settings.json',
    '.local/share/opencode/storage/state.json',
    '.env', '.env.local', 'auth.json', 'credentials.json', '.pypirc', '.netrc', '_netrc',
    '.claude/settings.json', '.codex/session.json', '.gemini/settings.json', '.opencode/session.json',
    'keys/private.pem', 'keys/private.key', 'keys/id_ed25519', 'debug.log', 'trace.private.json',
    '.cursor/local.json', '.vscode/settings.json', '.idea/local.xml', '.venv/lib/site.py',
    '.venv-tools/local.py', 'venv-tools/local.py', '.tox/local.py', '.nox/local.py',
    'release-dist/pkg.whl', 'release-dist-review/pkg.tar.gz', 'dist/pkg.whl', 'build/local.py',
    '.coverage.123', 'coverage.xml', 'AUTH.JSON', 'auth.json/nested.txt',
    '.git-credentials', '.config/git/credentials', '.azure/profile.json', '.kube/config',
    '.envrc', '.envrc.local', '.claude.json', '.claude.json.backup', 'keys/id_ed25519_sk',
    'auth.json.bak', 'credentials.json.bak', 'debug.log.1.gz', 'junit_linux.xml', 'pytest-report.win.xml',
    'soulrun-answer-abc.txt', 'soulrun-message-abc/input.txt', 'data.sqlite3-wal', 'data.db-shm',
    'data.sqlite-journal', 'nested.whl', 'soulrun-0.tar.gz',
)


@pytest.mark.parametrize('header', [
    'requires-dist: example',
    'Requires-Dist: example; extra == "dev" or python_version >= "3.11"',
    'Requires-Dist: example; extra == "other"',
])
def test_only_declared_optional_groups_are_exempt(checker, tmp_path, header):
    wheel = make_wheel(tmp_path, metadata=header + '\n')
    assert checker.check_wheel(wheel) == ['the wheel declares a runtime dependency; SoulRun must have none']


def test_second_metadata_tree_cannot_hide_additional_dependencies(checker, tmp_path):
    wheel = make_wheel(tmp_path, extra={'soulrun-1.dist-info/METADATA': 'Requires-Dist: example\n\nExample\n'})
    assert any('one .dist-info' in problem for problem in checker.check_wheel(wheel))


def test_dependency_header_is_not_read_from_the_description(checker, tmp_path):
    wheel = make_wheel(tmp_path, metadata='Requires-Dist: example;\n extra == "release"\n',
                       description='Example:\nRequires-Dist: example\n')
    assert checker.check_wheel(wheel) == []


@pytest.mark.parametrize('scheme', ['postgresql', 'mysql', 'redis', 'mongodb+srv', 'wss'])
def test_connection_strings_are_rejected_without_echoing_values(checker, scheme):
    data = (scheme + '://person:synthetic@localhost/db').encode()
    problems = []
    checker._privacy('example', data, problems)
    assert problems == ['URL user information in example']
    assert checker.privacy_rules.safe_label(data.decode()) == '<redacted>'
    assert not checker.privacy_rules.URL_USERINFO.search(scheme + '://host/example@field')


@pytest.mark.parametrize('name', ['readme.md', 'README.md.', 'folder /a.txt'])
def test_windows_aliases_are_rejected_in_both_formats(checker, tmp_path, name):
    source = source_archive(tmp_path, [regular('soulrun-0/' + name)])
    wheel = make_wheel(tmp_path, extra={'README.md': 'first', name: 'second'})
    for issues in (checker.check_sdist(source), checker.check_wheel(wheel)):
        assert any('member path' in issue for issue in issues)


def source_archive(folder, extra=(), directories=()):
    path = folder / 'source.tar.gz'
    with tarfile.open(path, 'w:gz') as archive:
        for name in REQUIRED:
            member = tarfile.TarInfo('soulrun-0/' + name)
            data = b'synthetic-only\n'
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
        for name in directories:
            member = tarfile.TarInfo(name)
            member.type = tarfile.DIRTYPE
            archive.addfile(member)
        for member, data in extra:
            archive.addfile(member, io.BytesIO(data) if data is not None else None)
    return path


def regular(name, data=b'synthetic-only\n'):
    member = tarfile.TarInfo(name)
    member.size = len(data)
    return member, data


def rewrite_wheel(path, output, transform):
    with zipfile.ZipFile(path) as archive, zipfile.ZipFile(output, 'w') as target:
        for original in archive.infolist():
            for info, data in transform(copy.copy(original), archive.read(original)):
                target.writestr(info, data)
    return output


@pytest.mark.parametrize('field', ['archive_comment', 'member_comment', 'member_extra'])
def test_wheel_metadata_is_not_an_unchecked_storage_channel(checker, tmp_path, field, capsys):
    marker = b'synthetic-owner'
    path = make_wheel(tmp_path)

    def change(info, data):
        if info.filename == 'soulrun/__init__.py':
            if field == 'member_comment':
                info.comment = marker
            elif field == 'member_extra':
                info.extra = b'\xfe\xca' + len(marker).to_bytes(2, 'little') + marker
        return [(info, data)]

    result = rewrite_wheel(path, tmp_path / 'header.whl', change)
    if field == 'archive_comment':
        with zipfile.ZipFile(result, 'a') as archive:
            archive.comment = marker
    problems = checker.check_wheel(result)
    assert any('header' in issue for issue in problems)
    assert marker.decode() not in repr(problems) + capsys.readouterr().out


@pytest.mark.parametrize('field', ['uid', 'gid', 'pax'])
def test_source_header_does_not_carry_local_identity(checker, tmp_path, field):
    item, data = regular('soulrun-0/docs/note.txt')
    if field == 'pax':
        item.pax_headers = {'comment': 'synthetic-owner'}
    else:
        setattr(item, field, 12345)
    problems = checker.check_sdist(source_archive(tmp_path, [(item, data)]))
    assert any('header' in issue for issue in problems)
    assert '12345' not in repr(problems) and 'synthetic-owner' not in repr(problems)


def test_unreadable_archives_do_not_print_library_exceptions(checker, tmp_path, capsys):
    broken = tmp_path / 'broken.whl'
    broken.write_bytes(b'not a package')
    assert checker.main([str(broken), str(make_wheel(tmp_path))]) == 1
    output = capsys.readouterr()
    assert 'PROBLEM:' in output.out and 'engine files' in output.out
    assert not output.err and str(tmp_path) not in output.out


@pytest.mark.parametrize('field', ['comment', 'filename', 'extra'])
def test_unexpected_gzip_headers_are_not_reported_by_value(checker, tmp_path, field):
    import gzip

    path = source_archive(tmp_path)
    plain = gzip.compress(gzip.decompress(path.read_bytes()), mtime=0)
    marker = b'synthetic-owner'
    flag, addition = {'comment': (16, marker + b'\0'), 'filename': (8, marker + b'\0'),
                      'extra': (4, len(marker).to_bytes(2, 'little') + marker)}[field]
    path.write_bytes(plain[:3] + bytes([flag]) + plain[4:10] + addition + plain[10:])
    problems = checker.check_sdist(path)
    assert any('gzip header' in item for item in problems)
    assert marker.decode() not in repr(problems)


@pytest.mark.parametrize('variant', ['identical', 'first_sensitive', 'last_sensitive', 'engine'])
def test_duplicate_zip_members_are_rejected_before_the_name_can_hide_bytes(checker, tmp_path, variant):
    original = make_wheel(tmp_path)
    chosen = 'soulrun/soulrun_aiap/AIAP.md' if variant == 'engine' else 'soulrun/__init__.py'
    marker = ('\n# synthetic-only: ' + 'sk-' + 'A' * 40 + '\n').encode()
    assert checker.privacy_rules.credentials(marker.decode())

    def transform(info, data):
        if info.filename != chosen:
            return [(info, data)]
        first = data + marker if variant in {'first_sensitive', 'engine'} else data
        last = data + marker if variant == 'last_sensitive' else data
        return [(info, first), (copy.copy(info), last)]

    with pytest.warns(UserWarning, match='Duplicate name'):
        path = rewrite_wheel(original, tmp_path / 'duplicate.whl', transform)
    problems = checker.check_wheel(path)
    assert any('duplicate member' in line for line in problems)


@pytest.mark.parametrize('relative', PRIVATE)
@pytest.mark.parametrize('kind', ['wheel', 'source'])
def test_private_material_is_refused_by_path_even_without_a_known_token(checker, tmp_path, relative, kind):
    if kind == 'wheel':
        path = make_wheel(tmp_path, extra={'soulrun/' + relative: 'synthetic-only\n'})
        problems = checker.check_wheel(path)
    else:
        path = source_archive(tmp_path, [regular('soulrun-0/docs/' + relative)])
        problems = checker.check_sdist(path)
    assert any('secrets file' in line or 'private or local-configuration' in line for line in problems)


@pytest.mark.parametrize('relative', [
    'docs/pip.conf.example', 'examples/pip.ini.example', 'tests/fixtures/client.key.example',
    'examples/id_ecdsa.pub', 'docs/example.log.md', 'tests/fixtures/message.txt', 'examples/msg.txt',
    'tests/fixtures/soulrun_aiap.old/README.md', 'src/soulrun/soulrun_aiap/AIAP.md',
    '.env.example', 'settings.json', 'data/neutral.jsonl', 'public.pem.example',
    '.config/git/config', '.config/git/credentials.example', 'credentials.json.example', '.claude.json.example',
])
def test_safe_source_templates_and_neutral_data_still_pass(checker, tmp_path, relative):
    path = source_archive(tmp_path, [regular('soulrun-0/examples/' + relative)])
    assert checker.check_sdist(path) == []


@pytest.mark.parametrize('suffix', ['new', 'old'])
def test_interrupted_engine_swap_is_not_distributable(checker, tmp_path, suffix):
    relative = f'soulrun/soulrun_aiap.{suffix}/partial.py'
    sdist = source_archive(tmp_path, [regular('soulrun-0/src/' + relative)])
    wheel = make_wheel(tmp_path, extra={relative: 'synthetic-only\n'})
    for problems in (checker.check_sdist(sdist), checker.check_wheel(wheel)):
        assert any('private or local-configuration' in p for p in problems)


def test_a_template_name_does_not_exempt_a_sensitive_body(checker, tmp_path):
    marker = ('sk-' + 'A' * 40).encode()
    path = source_archive(tmp_path, [regular('soulrun-0/examples/.env.example', marker)])
    assert any('credential' in line for line in checker.check_sdist(path))


def test_rules_filename_is_not_a_content_exemption(checker, tmp_path):
    marker = ('sk-' + 'A' * 40).encode()
    path = source_archive(tmp_path, [regular('soulrun-0/tools/privacy_rules.py', marker)])
    problems = checker.check_sdist(path)
    assert any('credential' in line for line in problems)
    assert marker.decode() not in repr(problems)


def test_extra_privacy_words_in_member_names_are_not_echoed(checker, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv('SOULRUN_PRIVACY_WORDS', 'synthetic-host')
    path = source_archive(tmp_path, [regular('soulrun-0/docs/SYNTHETIC-HOST.txt')])
    problems = checker.check_sdist(path)
    assert any('private member name' in line for line in problems)
    assert 'synthetic-host' not in (repr(problems) + capsys.readouterr().out).lower()


@pytest.mark.parametrize('name', [
    'soulrun-0/docs/../../outside.txt', '/absolute.txt', 'soulrun-0/docs/./alias.txt',
    'soulrun-0/docs//alias.txt', 'soulrun-0/docs\\alias.txt', 'soulrun-0/C:' + '/alias.txt',
    'soulrun-0/docs/trailing.txt/',
])
def test_noncanonical_source_member_paths_are_rejected(checker, tmp_path, name):
    problems = checker.check_sdist(source_archive(tmp_path, [regular(name)]))
    assert any('unsafe member path' in line for line in problems)


@pytest.mark.parametrize('name', ['other-root/docs/note.txt', 'README.md'])
def test_source_members_cannot_change_or_omit_the_single_archive_root(checker, tmp_path, name):
    problems = checker.check_sdist(source_archive(tmp_path, [regular(name)]))
    assert any('source root' in line for line in problems)


@pytest.mark.parametrize('kind', [tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.FIFOTYPE, tarfile.CHRTYPE, tarfile.BLKTYPE])
def test_source_links_and_special_members_are_not_silently_skipped(checker, tmp_path, kind):
    member = tarfile.TarInfo('soulrun-0/docs/link-or-special')
    member.type, member.linkname = kind, '../../outside.txt'
    problems = checker.check_sdist(source_archive(tmp_path, [(member, None)]))
    assert any('link or special member' in line for line in problems)


def test_duplicate_source_members_are_rejected_even_when_the_bytes_match(checker, tmp_path):
    problems = checker.check_sdist(source_archive(tmp_path, [regular('soulrun-0/README.md')]))
    assert any('duplicate member' in line for line in problems)


def test_file_directory_alias_is_not_a_valid_source_archive(checker, tmp_path):
    problems = checker.check_sdist(source_archive(tmp_path, directories=['soulrun-0/README.md/']))
    assert any('duplicate member' in line for line in problems)


def test_normal_explicit_source_directories_still_pass(checker, tmp_path):
    path = source_archive(tmp_path, directories=['soulrun-0/', 'soulrun-0/docs/', 'soulrun-0/src/'])
    assert checker.check_sdist(path) == []


@pytest.mark.parametrize('directory', ['docs/.env.local/', 'tests/.codex/', 'examples/.venv-tools/'])
def test_empty_private_source_directories_are_also_refused(checker, tmp_path, directory):
    problems = checker.check_sdist(source_archive(tmp_path, directories=['soulrun-0/' + directory]))
    assert any('secrets file' in line or 'private or local-configuration' in line for line in problems)


@pytest.mark.parametrize('mode', [stat.S_IFLNK, stat.S_IFIFO])
def test_zip_type_flags_cannot_turn_a_package_file_into_a_link_or_special(checker, tmp_path, mode):
    original = make_wheel(tmp_path)

    def transform(info, data):
        if info.filename == 'soulrun/__init__.py':
            info.create_system = 3
            info.external_attr = (mode | 0o600) << 16
        return [(info, data)]

    path = rewrite_wheel(original, tmp_path / 'special.whl', transform)
    assert any('link or special member' in line for line in checker.check_wheel(path))


@pytest.mark.parametrize('name', ['soulrun/../escape.txt', '/absolute.txt', 'soulrun\\alias.txt', 'C:' + '/alias.txt'])
def test_noncanonical_zip_paths_are_rejected_as_structure_not_just_an_extra_file(checker, tmp_path, name):
    path = make_wheel(tmp_path)
    member = zipfile.ZipInfo(name)
    # ZipInfo's Windows constructor normalizes backslashes; the fixture must retain the raw name.
    member.filename = member.orig_filename = name
    with zipfile.ZipFile(path, 'a') as archive:
        archive.writestr(member, 'synthetic-only\n')
    problems = checker.check_wheel(path)
    assert any('unsafe member path' in line for line in problems)
