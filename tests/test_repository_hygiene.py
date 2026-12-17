"""Synthetic exclusions checked both by the source listing helper and by Git."""
import os
from pathlib import Path
import shutil
import subprocess
import tomllib

import pytest

from conftest import ROOT
from helpers import committed_files


PRIVATE_INPUTS = (
    'local/pip.ini.backup', 'nested/.pip/pip.conf.backup.2', '.config/pip/pip.conf.backup',
    'local/application_default_credentials.json.backup', 'docs/service-account.json.backup.1',
    'keys/id_rsa.backup', 'keys/id_ed25519_sk.backup.3', 'keys/id_dsa.backup', 'keys/id_ed25519.backup',
    'keys/id_ecdsa.backup', 'keys/id_ecdsa_sk.backup', 'keys/key.p12.backup', 'keys/key.pfx.backup',
    'keys/key.pem.backup', 'keys/key.key.backup.1', 'local/.envrc.backup', 'local/.envrc.local.bak',
    'msg.txt', 'message.txt', 'src/soulrun/soulrun_aiap.new/part.py', 'src/soulrun/soulrun_aiap.old/part.py',
    'local/.soulrun_cache/.env.example', 'nested/.execution_cache/1/_index.json', 'nested/.soulrun/gates.json',
    'archive/.env.example/secret.dat', 'local/.env.production/.env.example',
    'tests/nested/.env.example/values.txt', '.pip/pip.conf', 'nested/.config/pip/pip.conf', 'local/pip.ini',
    'nested/.config/git/credentials.bak', '.config/git/credentials~', '.git-credentials.old',
    '.pypirc.old', '.npmrc.backup.1', '_netrc.bak', '_netrc~', '.netrc.backup', '.claude.json.bak',
    'keys/id_ecdsa~', 'keys/id_ed25519_sk.bak', 'keys/client.key.old', 'keys/cert.pem.bak', 'client.pfx~',
    'logs/session.log.gz', 'logs/session.log-20261216', 'logs/session.log.old',
    'local/.python_history', 'local/.bash_history', 'local/.zsh_history', 'local/ConsoleHost_history.txt',
    'soulrun-preflight-synthetic/engine_node.aisop.json', 'soulrun-smoke-synthetic/aiap/program.json',
    'local/.env~', '.pypirc.bak', '.npmrc~', '.netrc.old', 'local/.git-credentials.bak',
    'auth.json.old', 'credentials.json.backup.1', 'local/id_ed25519.bak', 'id_rsa~',
    'nested/.config/opencode/settings.json', '.local/share/opencode/storage/state.json',
    '.npmrc', 'nested/.docker/config.json', 'nested/.config/gcloud/credentials.db',
    '.config/gh/hosts.yml', 'docs/application_default_credentials.json', 'docs/service-account.json',
    'tests/junit.xml', 'tests/junit-windows.xml', 'tests/pytest-report.xml', 'pytest-report-ubuntu.xml',
    'docs/.private-evidence/arbitrary.dat', 'examples/.aws/.env.example',
    '.git-credentials', 'nested/.config/git/credentials', 'nested/.envrc', 'nested/.envrc.local',
    '.azure/profile.json', '.kube/config', '.claude.json', '.claude.json.backup',
    'local/id_dsa', 'local/id_ecdsa_sk', 'local/id_ed25519_sk', 'auth.json.bak', 'credentials.json.bak',
    'logs/session.log.1', 'logs/session.log.2.gz', 'nested/soulrun-answer-abc.txt',
    'nested/soulrun-message-abc/input.txt', 'out/junit_linux.xml', 'out/junit.win.xml',
    'out/pytest-report_312.xml', 'out/pytest-report.312.xml', 'data/notes.sqlite3-wal',
    'data/notes.db-shm', 'data/notes.sqlite-journal', 'out/local.whl', 'out/soulrun-0.tar.gz',
)
PUBLIC_INPUTS = (
    'docs/notes.backup', 'keys/id_rsa.pub.backup', 'docs/pip.conf.backup', 'examples/pip.ini.example.backup',
    'docs/pip.conf.example', 'examples/pip.ini.example', 'tests/fixtures/client.key.example',
    'examples/id_ecdsa.pub', 'docs/example.log.md', 'tests/fixtures/message.txt', 'examples/msg.txt',
    'tests/fixtures/soulrun_aiap.old/README.md', 'src/soulrun/soulrun_aiap/AIAP.md',
    'src/soulrun/soulrun_aiap.new.md', 'docs/soulrun_aiap.old.txt', 'docs/message.txt.example',
    'auth.json.example', 'docs/credentials.json.example', 'examples/opencode/settings.json',
    'fixtures/state.json', '.config/opencode.example/README.md', 'docs/id_rsa.pub',
    '.env.example', 'nested/.env.example', 'examples/.docker.example/config.json',
    'examples/docker/config.json', 'examples/.config/gcloud.example/readme.txt',
    'examples/.config/other/.env.example', 'tests/fixtures/public.xml', 'tests/fixtures/public.json',
    'tests/fixtures/test.sqlite3', '.github/workflows/ci.yml',
    'docs/.config/git/config', '.config/git/credentials.example', 'examples/.kube.example/config',
    'examples/credentials.json.example', '.claude.json.example', 'examples/answer.txt',
    'examples/data/session.jsonl', 'tests/fixtures/neutral.zip', 'tests/fixtures/neutral.tar.gz',
)


def visible(tmp_path: Path, relative: str) -> bool:
    shutil.copy2(ROOT / '.gitignore', tmp_path / '.gitignore')
    target = tmp_path / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b'synthetic-only\n')
    return target in committed_files(tmp_path)


@pytest.mark.parametrize('relative', [
    '.env.local', '.env.production', 'nested/.env.test', '.pypirc', '.netrc', '_netrc',
    'auth.json', 'nested/credentials.json', '.codex/session.json', '.gemini/settings.json',
    '.opencode/session.json', 'keys/private.pem', 'keys/private.key', 'keys/id_ed25519',
    'debug.log', 'trace.private.json', '.coverage.123', 'coverage.xml',
    'release-dist/soulrun.whl', 'release-dist-review/soulrun.tar.gz', '.venv-tools/marker', *PRIVATE_INPUTS,
])
def test_local_sensitive_or_generated_material_is_not_a_source_input(tmp_path, relative):
    assert not visible(tmp_path, relative)


@pytest.mark.parametrize('relative', [
    'README.md', 'README_CN.md', 'src/soulrun/host.py', 'tests/test_docs.py',
    'examples/minimal_host.py', 'docs/README.md', 'examples/settings.json', 'examples/data/neutral.jsonl',
    'examples/public.pem.example', *PUBLIC_INPUTS,
])
def test_templates_source_workflows_and_neutral_data_remain_visible(tmp_path, relative):
    assert visible(tmp_path, relative)


def test_template_exception_cannot_reinclude_files_from_private_build_inputs():
    # Hatch walks explicitly selected wheel packages differently from the source tree.
    targets = tomllib.loads((ROOT / 'pyproject.toml').read_text(encoding='utf-8'))['tool']['hatch']['build']['targets']
    assert targets['sdist']['skip-excluded-dirs'] is True
    assert '**/.env.example' in targets['wheel']['exclude']


def _tracked_ignored(git, repo, env):
    # Never include local/global excludes, or expose private filenames in the failure.
    result = subprocess.run([git, '--no-optional-locks', 'ls-files', '--cached', '--ignored',
                             '--exclude-per-directory=.gitignore', '-z'],
                            cwd=repo, env=env, check=True, capture_output=True)
    return result.stdout.count(b'\0')


def test_git_checkout_has_no_tracked_files_hidden_by_ignore_rules():
    if not (ROOT / '.git').exists():
        return  # An unpacked source archive has no index. Its contents are checked separately.
    git = shutil.which('git')
    if git is None:
        pytest.skip('Git not installed')
    assert _tracked_ignored(git, ROOT, {k: v for k, v in os.environ.items() if not k.upper().startswith('GIT_')}) == 0


def test_real_git_agrees_with_the_source_listing(tmp_path):
    git = shutil.which('git')
    if git is None:
        pytest.skip('Git is not installed; only the source listing helper can be checked')
    home = tmp_path / 'isolated-home'
    home.mkdir()
    repo = tmp_path / 'repo'
    repo.mkdir()
    shutil.copy2(ROOT / '.gitignore', repo / '.gitignore')
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith('GIT_')}
    env.update(HOME=str(home), USERPROFILE=str(home), XDG_CONFIG_HOME=str(home),
               GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull, GIT_OPTIONAL_LOCKS='0')
    subprocess.run([git, 'init', '--quiet', '--template='], cwd=repo, env=env, check=True, capture_output=True)
    for name in PRIVATE_INPUTS + PUBLIC_INPUTS:
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'synthetic-only\n')
    arguments = ('\0'.join(PRIVATE_INPUTS + PUBLIC_INPUTS) + '\0').encode()
    result = subprocess.run([git, '-c', 'core.ignoreCase=false', 'check-ignore', '--no-index', '--stdin', '-z'],
                            cwd=repo, env=env, input=arguments, check=True, capture_output=True)
    assert set(result.stdout.decode().split('\0')) - {''} == set(PRIVATE_INPUTS)
    assert {p.relative_to(repo).as_posix() for p in committed_files(repo)} == {'.gitignore', *PUBLIC_INPUTS}
    assert _tracked_ignored(git, repo, env) == 0
    subprocess.run([git, 'add', '--force', '--', '.git-credentials'], cwd=repo, env=env, check=True, capture_output=True)
    assert _tracked_ignored(git, repo, env) == 1
