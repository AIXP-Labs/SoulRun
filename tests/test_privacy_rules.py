"""tools/privacy_rules.py: the credentials, home-folder paths and e-mail addresses every privacy check looks for - each
kind found, the neutral examples SoulRun writes left alone - and no file that would be committed holds any of them.
Every sample here is put together at run time, so this file itself holds none."""
from __future__ import annotations

import sys

import pytest

from conftest import ROOT
from helpers import committed_files

sys.path.insert(0, str(ROOT / "tools"))
import check_dist  # noqa: E402
import privacy_rules as RULES  # noqa: E402
BS = "\\"

CREDENTIAL_SAMPLES = {
    "PyPI or TestPyPI token": ["pypi-" + "AgEIcHlwaS5vcmc" + "x" * 30, "pypi-" + "AgENdGVzdC5weXBp" + "y" * 30],
    "API key": ["sk-" + "ant-api03-" + "z" * 40, "sk-" + "proj-" + "q" * 40],
    "GitHub token": ["gh" + "p_" + "a" * 36, "github" + "_pat_" + "11ABC" + "b" * 40],
    "npm token": ["np" + "m_" + "c" * 36],
    "AWS access key": ["AK" + "IA" + "ABCDEFGHIJKLMNOP"],
    "Slack token": ["xo" + "xb-" + "1234567890-abcdefghij"],
    "Hugging Face token": ["h" + "f_" + "d" * 34],
    "Google API key": ["AI" + "za" + "S" * 35],
    "Telegram bot token": ["1234567890" + ":AA" + "e" * 33],
    "private key": ["-----" + "BEGIN " + kind + " PRIVATE KEY-----" for kind in ("ENCRYPTED", "OPENSSH")],
    "HTTP authorization": ["Authorization: " + "Bearer " + "A" * 24, "authorization: " + "Basic " + "B" * 16],
}
HOME_SAMPLES = [
    "C:" + BS + "Users" + BS + "someone" + BS + "x", "c:" + BS + "users" + BS + "someone",
    "C:" + BS * 2 + "Users" + BS * 2 + "someone",                                   # JSON-escaped
    "C:" + "/Us" + "ers/someone/x", "/ho" + "me/someone", "/ho" + "me/Someone/", "HOME=/ho" + "me/x",
    "/Us" + "ers/someone", 'cwd="/Us' + 'ers/x"', "/ro" + "ot/.config", "/c/Us" + "ers/someone", "/mnt/c/Us" + "ers/someone",
    BS * 2 + "wsl$" + BS + "Ubuntu" + BS + "home",
    "/ho" + "me/user.smith/test", "/Us" + "ers/1234/test", "/ho" + "me/测试/test",
]
NEUTRAL = ["D:/dir/file", "/home/user/file", "/home/user", "C:" + BS + "Users" + BS + "Public", "/Us" + "ers/Shared/x",
           "https://example.org/root/x", "the root/ folder", "/rooted", "noreply@soulrun.dev", "user@example.com"]


@pytest.mark.parametrize(("label", "sample"), [(label, s) for label, samples in CREDENTIAL_SAMPLES.items() for s in samples])
def test_every_kind_of_credential_is_found(label, sample):
    assert [found for found, _ in RULES.credentials(f"token = '{sample}'")] == [label]


@pytest.mark.parametrize("sample", HOME_SAMPLES)
def test_every_way_of_writing_a_home_folder_is_found(sample):
    assert RULES.home_paths(f"saved to {sample} today"), sample


@pytest.mark.parametrize("sample", NEUTRAL)
def test_the_neutral_examples_and_soulruns_addresses_are_not_traces(sample):
    text = f"see {sample} here"
    assert not RULES.credentials(text) and not RULES.home_paths(text) and not RULES.emails(text), sample


def test_a_utf16_file_is_read_as_text():
    data = ("saved to C:" + BS + "Users" + BS + "someone").encode("utf-16")
    assert RULES.home_paths(RULES.text_of(data))


@pytest.mark.parametrize('kind', ['path', 'email', 'token', 'url', 'local'])
def test_encoded_traces_cannot_hide_in_content_or_diagnostics(monkeypatch, kind):
    monkeypatch.setenv('SOULRUN_PRIVACY_WORDS', 'synthetic-host')
    sample = {
        'path': 'C%3A%5C' + 'Users%5C' + 'synthetic',
        'email': 'somebody' + '\uff20' + 'example.org',
        'token': 'sk%2D' + 'x' * 32,
        'url': 'https%3A%2F%2F' + 'local:synthetic%40localhost',
        'local': 'synthetic%2D' + 'host',
    }[kind]
    problems = []
    check_dist._privacy(sample, sample.encode('utf-16'), problems)
    assert len(problems) == 1 and '<redacted>' in problems[0]
    assert sample not in problems[0] and 'synthetic' not in problems[0]


def test_decoding_never_replaces_the_raw_check():
    # Decoding the slash would hide the raw e-mail address.
    mixed = 'synthetic%2F' + '@' + 'example.org'
    assert RULES.safe_label(mixed) == '<redacted>'
    assert RULES.safe_label('left\u202eright') == '<redacted>'
    assert RULES.safe_label('user%40example.com') == 'user%40example.com'


def test_url_userinfo_is_distinct_from_public_paths_and_queries():
    for authority in ("synthetic", "synthetic:secret", ":synthetic"):
        value = "https://" + authority + "@localhost/resource"
        assert RULES.URL_USERINFO.search(value)
        assert RULES.safe_label(value) == "<redacted>"
    for suffix in ("/@handle", "?tag=one:two@three", "#one:two@three"):
        assert not RULES.URL_USERINFO.search("https://example.org:8443" + suffix)


@pytest.mark.parametrize('suffix', ['py', 'json', 'png'])
def test_email_shaped_suffixes_are_not_a_bypass(suffix):
    sample = 'fixture' + '@' + 'example.' + suffix
    assert RULES.emails(sample) == [(sample, 0)]


def test_no_file_that_would_be_committed_holds_a_credential_a_home_folder_or_an_address():
    paths = committed_files(ROOT)
    names = [p.relative_to(ROOT).as_posix() for p in paths]
    found = check_dist._member_paths([(name, False) for name in names], "source tree")
    found += check_dist._local_material(names, "source tree")
    assert found == []  # Do not open files already identified as private.
    for path, relative in zip(paths, names, strict=True):
        if path.is_symlink() or not path.resolve().is_relative_to(ROOT.resolve()):
            found.append("source link or external path")
        else:
            check_dist._privacy(relative, path.read_bytes(), found)
    assert found == []
