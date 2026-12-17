"""Mechanical bilingual facts; prose equivalence still requires human review."""
from __future__ import annotations

import ast
import json
import re
import tomllib
from collections import Counter
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from conftest import ROOT


def _section(text: str, heading: str) -> str:
    marker = f"### {heading}\n"
    assert text.count(marker) == 1
    return re.split(r"\n#{1,3} ", text.split(marker, 1)[1], maxsplit=1)[0]


def _argument_rows(text: str, heading: str) -> list[tuple[str, ...]]:
    rows = []
    for line in _section(text, heading).splitlines():
        if line.startswith("| `"):
            rows.append(tuple(re.findall(r"`([^`]+)`", line.split("|")[1])))
    assert rows and len(rows) == len(set(rows))
    return rows


def _assert_readme_facts(en: str, cn: str) -> None:
    assert _argument_rows(en, "Arguments") == _argument_rows(cn, "\u53c2\u6570")
    for pattern in (r"--[a-z][a-z-]*", r"ctx\.[a-z_]+", r"host\.[a-z_]+"):
        assert set(re.findall(pattern, en)) == set(re.findall(pattern, cn)), pattern
    manifest = json.loads((ROOT / "src/soulrun/engine_manifest.json").read_text(encoding="utf-8"))
    for text in (en, cn):
        assert manifest["digest"] in text
        assert "docs/verification-1.0.0.md" in text
        for option in ("execute", "cancel", "terminate"):
            assert f"`{option}`" in text


def _python_examples(text: str) -> list[str]:
    examples = []
    blocks = re.findall(r"```python\n(.*?)\n```", text, re.DOTALL)
    for index, block in enumerate(blocks):
        tree = ast.parse(block)
        if index == 0:
            # Only the introductory human request is translated; API literals stay exact.
            assignment = tree.body[1]
            assert isinstance(assignment, ast.Assign) and len(assignment.targets) == 1
            assert isinstance(assignment.targets[0], ast.Name) and assignment.targets[0].id == "message"
            assert isinstance(assignment.value, ast.Constant) and isinstance(assignment.value.value, str)
            assert assignment.value.value.strip()
            assignment.value = ast.Constant(value="localized-example-request")
        examples.append(ast.dump(tree, include_attributes=False))
    return examples


def test_readme_pairs_keep_mechanical_api_facts_aligned():
    en = (ROOT / "README.md").read_text(encoding="utf-8")
    cn = (ROOT / "README_CN.md").read_text(encoding="utf-8")
    _assert_readme_facts(en, cn)
    assert _python_examples(en) == _python_examples(cn)


def test_translated_request_does_not_hide_a_changed_command_literal():
    en = (ROOT / "README.md").read_text(encoding="utf-8")
    cn = (ROOT / "README_CN.md").read_text(encoding="utf-8")
    assert 'cmd="next-node"' in cn
    changed = cn.replace('cmd="next-node"', 'cmd="wrong-command"', 1)
    assert _python_examples(en) != _python_examples(changed)


@pytest.mark.parametrize("mutation", ["missing", "duplicate", "wrong", "cli", "digest"])
def test_bilingual_drift_is_rejected(mutation):
    en = (ROOT / "README.md").read_text(encoding="utf-8")
    cn = (ROOT / "README_CN.md").read_text(encoding="utf-8")
    row = next(line for line in cn.splitlines() if line.startswith("| `session_id` |"))
    if mutation == "missing":
        cn = cn.replace(row, "", 1)
    elif mutation == "duplicate":
        cn = cn.replace(row, row + "\n" + row, 1)
    elif mutation == "wrong":
        cn = cn.replace(row, row.replace("`session_id`", "`session_key`"), 1)
    elif mutation == "cli":
        cn = cn.replace("--machine-turn", "--machine-invalid")
    else:
        manifest = json.loads((ROOT / "src/soulrun/engine_manifest.json").read_text(encoding="utf-8"))
        cn = cn.replace(manifest["digest"], "0" * 64)
    with pytest.raises(AssertionError):
        _assert_readme_facts(en, cn)


def _constraints(text: str) -> Counter:
    return Counter(re.findall(r"`(>=[0-9][^`]*)`", text))


def test_dependency_pairs_match_declared_constraints_and_strict_ci():
    en = (ROOT / "DEPENDENCIES.md").read_text(encoding="utf-8")
    cn = (ROOT / "DEPENDENCIES_CN.md").read_text(encoding="utf-8")
    assert _constraints(en) == _constraints(cn)
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert project["project"]["dependencies"] == []
    for group in project["project"]["optional-dependencies"].values():
        for requirement in group:
            constraint = requirement[requirement.index(">="):]
            assert f"`{constraint}`" in en and f"`{constraint}`" in cn
    for page in ("CONTRIBUTING.md", "CONTRIBUTING_CN.md", "DEPENDENCIES.md", "DEPENDENCIES_CN.md"):
        text = (ROOT / page).read_text(encoding="utf-8")
        assert "python -m twine check --strict dist/*" in text
        assert "python -m twine check dist/*" not in text
    assert "python -m twine check --strict dist/*" in (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")


@pytest.mark.parametrize("page", ["README.md", "README_CN.md"])
def test_intro_doubt_does_not_go_to_the_model(page):
    text = (ROOT / page).read_text(encoding="utf-8")
    block = re.findall(r"```python\n(.*?)\n```", text, re.DOTALL)[0]
    tree = ast.parse(block)
    branch = tree.body[3]
    assert isinstance(branch, ast.If)
    assert ast.dump(branch.test) == ast.dump(ast.parse('ctx.doubt or ctx.kind == "guide"', mode="eval").body)
    def calls(nodes):
        return [n.func.id for statement in nodes for n in ast.walk(statement)
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)]
    assert "show_to_the_human" in calls(branch.body)
    assert "send_to_your_model" not in calls(branch.body)
    assert "send_to_your_model" in calls(branch.orelse)


@pytest.mark.parametrize("page", ["README.md", "README_CN.md"])
@pytest.mark.parametrize("kind", ["guide", "doubt", "program", "text_only", "no-run"])
def test_first_call_respects_turn_kind_and_run_binding(page, kind, soulrun, monkeypatch):
    text = (ROOT / page).read_text(encoding="utf-8")
    block = re.findall(r"```python\n(.*?)\n```", text, re.DOTALL)[1]
    local_only = kind in {"guide", "doubt"}
    model_turn = kind in {"program", "text_only"}
    cache_dir = "synthetic-run" if model_turn else None
    send = Mock(return_value="reply")
    show = Mock()
    expand = Mock(return_value="expanded")
    after = Mock()
    store = Mock()
    order = Mock()
    order.attach_mock(show, "show")
    order.attach_mock(store, "store")
    order.attach_mock(after, "after")
    monkeypatch.setattr(soulrun.host, "expand_refs", expand)
    monkeypatch.setattr(soulrun.host, "after_turn", after)
    message = "" if kind == "guide" else "synthetic request"
    if kind != "guide":  # the guide case exercises the installed/source SDK, not a stand-in context
        module = SimpleNamespace(run=Mock(return_value=SimpleNamespace(
            kind="text_only" if kind in {"doubt", "no-run"} else kind,
            doubt={"code": "synthetic"} if kind == "doubt" else None,
            text="context", system_prompt="instructions", cache_dir=cache_dir)))
        monkeypatch.setattr(type(soulrun), "__call__", lambda self, **kwargs: module.run(**kwargs))
    exec(compile(block, "<readme-first-call>", "exec"),
         {"message": message, "show_to_the_human": show, "send_to_your_model": send, "store_reply": store})
    if local_only:
        show.assert_called_once()
    if model_turn:
        send.assert_called_once_with("instructions", "context\n\n" + message)
        expand.assert_called_once_with("reply", cache_dir=cache_dir)
        assert [call[0] for call in order.mock_calls] == ["show", "store", "after"]
        show.assert_called_once_with("expanded")
        store.assert_called_once_with("reply")
        after.assert_called_once_with(cache_dir, "reply")
    else:
        send.assert_not_called()
        expand.assert_not_called()
        after.assert_not_called()
        store.assert_not_called()
        if not local_only:
            show.assert_not_called()


@pytest.mark.parametrize("page", ["README.md", "README_CN.md"])
def test_first_call_stops_before_recording_an_unresolved_menu(page, soulrun, monkeypatch):
    text = (ROOT / page).read_text(encoding="utf-8")
    block = re.findall(r"```python\n(.*?)\n```", text, re.DOTALL)[1]
    ctx = SimpleNamespace(kind="text_only", doubt=None, cache_dir="synthetic-run",
                          text="context", system_prompt="instructions")
    monkeypatch.setattr(type(soulrun), "__call__", lambda self, **kwargs: ctx)
    show, store, after = Mock(), Mock(), Mock()
    monkeypatch.setattr(soulrun.host, "after_turn", after)
    monkeypatch.setattr(soulrun.host, "expand_refs", lambda text, **kwargs: text)
    with pytest.raises(RuntimeError, match="Unresolved engine reference"):
        exec(compile(block, "<readme-first-call>", "exec"),
             {"message": "request", "show_to_the_human": show, "store_reply": store,
              "send_to_your_model": Mock(return_value="⟦engine:1/menu.missing.txt⟧")})
    show.assert_not_called()
    store.assert_not_called()
    after.assert_not_called()


def test_readme_public_entry_points_stay_aligned():
    expected = {
        "README.md": ("[Current Verification](#soulrun-104-local-qualification)", "session_id` is not authentication",
                      "Raw JUnit reports", "183 passed", "does not establish hosted"),
        "README_CN.md": ("[当前验收](#soulrun-104-本地验收范围)", "session_id` 不是身份认证",
                         "原始 JUnit 报告", "183 项通过", "不证明远端"),
    }
    for name, snippets in expected.items():
        text = " ".join((ROOT / name).read_text(encoding="utf-8").split())
        assert all(snippet in text for snippet in snippets), name
        assert "python -m pip install soulrun" in text
        assert "TestPyPI" in text and "<details>" in text
        assert "unreleased candidate" not in text and "未发布的候选" not in text


def test_shipped_guide_matches_gate_publication_and_privacy():
    text = " ".join((ROOT / "src/soulrun/guide.txt").read_text(encoding="utf-8").split())
    assert "or earlier when the host records that sub-agent's return" not in text
    assert "never committed by" not in text
    assert "does not write its menu" in text
    assert "diagnostic" in text and "Cancel and terminate" in text
    assert "does not encrypt" in text
    assert "neither continues nor ends" in text
    assert "even at the same engine version" in text
    assert 'endable' in text
    assert "one cancel word ends it when" not in text
    assert "if the move fails, the file can remain at its original path" in text
    assert "check the original path" in text


def test_current_installation_and_message_file_guidance():
    for name, expected in {
        "README.md": ("development source", "check the original path if the move fails",
                      "Hosted CI for the exact release commit"),
        "README_CN.md": ("开发源码", "迁移失败时核对原路径", "准确发布提交的远端 CI"),
        "INSTALL.md": ("不接续也不结束", "TestPyPI", "先确认第六、七、八节全部通过。"),
        "SECURITY.md": ("check the original path if the move fails", "迁移失败时核对原路径"),
        "docs/guide/01-design.md": ("neither continues nor ends", "even at the same engine version"),
    }.items():
        text = " ".join((ROOT / name).read_text(encoding="utf-8").split())
        assert all(phrase in text for phrase in expected), name
        assert "a reply of one cancel word" not in text, name
        assert "还可以回复「取消」在这里结束" not in text, name


def test_governance_usage_does_not_require_a_specific_framework():
    text = (ROOT / "src/soulrun/soulrun_aiap/AIAP.md").read_text(encoding="utf-8")
    usage = text.split("## Usage\n", 1)[1].split("\n## ", 1)[0]
    assert "EXECUTE_ENGINE=true" not in usage
    assert "tests/requirements.txt" not in usage
    assert "SoulRun CLI or SDK" in usage
