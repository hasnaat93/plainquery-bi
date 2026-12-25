"""The Claude Code configuration files and the PostToolUse lint hook (plan 3.7, section 8 row 5).

The hook is run as a real subprocess with PostToolUse-shaped JSON on stdin. A temporary project root
holds a copy of the package, `semantic/` and the gold file, so a deliberately broken copy of
metrics.yaml can be linted without touching the real one.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

from plainquery import config

HOOK = config.ROOT / ".claude" / "hooks" / "lint_semantic.py"
SETTINGS = config.ROOT / ".claude" / "settings.json"


def load_hook() -> ModuleType:
    spec = importlib.util.spec_from_file_location("lint_semantic_hook", HOOK)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def clean_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A project root that lints clean: package, semantic files and the gold cases, no data."""
    root = tmp_path_factory.mktemp("project")
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc")
    shutil.copytree(config.ROOT / "plainquery", root / "plainquery", ignore=ignore)
    shutil.copytree(config.SEMANTIC_DIR, root / "semantic", ignore=ignore)
    (root / "evals").mkdir()
    shutil.copy(config.GOLD_YAML, root / "evals" / "gold.yaml")
    return root


@pytest.fixture
def project(clean_root: Path, tmp_path: Path) -> Path:
    """A fresh copy of the clean root that a test may break."""
    root = tmp_path / "project"
    shutil.copytree(clean_root, root)
    return root


def run_hook(
    root: Path, stdin: str, *, env_root: Path | None = None
) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"}
    env["CLAUDE_PROJECT_DIR"] = str(env_root if env_root is not None else root)
    return subprocess.run(
        [sys.executable, str(HOOK)],
        input=stdin,
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=root,
        env=env,
        timeout=120,
        check=False,
    )


def event(path: Path | str, tool: str = "Edit") -> str:
    return json.dumps(
        {
            "hook_event_name": "PostToolUse",
            "tool_name": tool,
            "tool_input": {"file_path": str(path)},
            "tool_response": {"success": True},
        }
    )


# ---- the hook ------------------------------------------------------------------------------------
def test_hook_ignores_unrelated_files_without_linting(project: Path) -> None:
    """Even with a broken metrics.yaml, an edit elsewhere exits 0 and prints nothing."""
    (project / "semantic" / "metrics.yaml").write_text("not: [valid", encoding="utf-8")
    elsewhere = [
        project / "README.md",
        project / "plainquery" / "config.py",
        project / "evals" / "gold.yaml",  # a yaml file, but not under semantic/
        project / "semantic" / "notes.md",  # under semantic/, not yaml
        project / "semantic" / ".." / "evals" / "gold.yaml",
    ]
    for path in elsewhere:
        for tool in ("Edit", "Write"):
            done = run_hook(project, event(path, tool))
            assert done.returncode == 0, (path, done.stderr)
            assert done.stdout == "" and done.stderr == "", path


def test_hook_ignores_input_that_is_not_an_edit_event(project: Path) -> None:
    (project / "semantic" / "metrics.yaml").write_text("not: [valid", encoding="utf-8")
    for stdin in (
        "",
        "not json",
        "[]",
        json.dumps({"tool_name": "Bash", "tool_input": {"command": "ls"}}),
        json.dumps({"tool_name": "Edit", "tool_input": {}}),
        json.dumps({"tool_name": "Edit", "tool_input": {"file_path": 7}}),
    ):
        done = run_hook(project, stdin)
        assert done.returncode == 0, (stdin, done.stderr)
        assert done.stdout == "" and done.stderr == ""


def test_hook_passes_a_clean_semantic_file_quietly(project: Path) -> None:
    for name in ("metrics.yaml", "schema.yaml"):
        done = run_hook(project, event(project / "semantic" / name))
        assert done.returncode == 0, done.stderr
        assert done.stdout == "" and done.stderr == ""


def test_hook_exits_2_with_the_lint_message_when_the_yaml_does_not_parse(project: Path) -> None:
    target = project / "semantic" / "metrics.yaml"
    target.write_text("version: 1\nmetrics: [unclosed\n", encoding="utf-8")
    done = run_hook(project, event(target, "Write"))
    assert done.returncode == 2
    assert done.stdout == ""
    assert "plainquery lint failed" in done.stderr
    assert "semantic/metrics.yaml" in done.stderr
    assert "ERROR" in done.stderr
    assert "lint: 1 error(s)" in done.stderr
    assert "Traceback" not in done.stderr


def test_hook_exits_2_when_a_metric_names_a_dimension_that_does_not_exist(project: Path) -> None:
    target = project / "semantic" / "metrics.yaml"
    text = target.read_text(encoding="utf-8")
    broken = text.replace(
        "dimensions: [site_type, region, carrier, parcel_size, compartment_size]",
        "dimensions: [site_type, no_such_dimension]",
        1,
    )
    assert broken != text
    target.write_text(broken, encoding="utf-8")
    done = run_hook(project, event(target))
    assert done.returncode == 2
    assert "no_such_dimension" in done.stderr
    assert "ERROR" in done.stderr


def test_hook_reports_no_gold_case_for_a_metric_that_has_no_gold_case_yet(project: Path) -> None:
    """The add-metric skill tells the user to expect this one error between steps 1 and 3."""
    target = project / "semantic" / "metrics.yaml"
    text = target.read_text(encoding="utf-8")
    start = text.index("  - id: lockers_with_deposits\n")
    end = text.index("\n# Words that mean more than one metric")
    block = text[start:end].rstrip("\n")
    copy = block.replace("id: lockers_with_deposits", "id: lockers_with_deposits_copy", 1)
    copy = re.sub(r"synonyms: \[.*\]", "synonyms: [zzq unique alpha]", copy, count=1)
    copy = copy.replace("name: Lockers with deposits", "name: Zzq unique alpha", 1)
    target.write_text(text[:end] + "\n" + copy + "\n" + text[end:], encoding="utf-8")
    done = run_hook(project, event(target))
    assert done.returncode == 2
    assert "no_gold_case" in done.stderr
    assert "lockers_with_deposits_copy" in done.stderr
    assert "lint: 1 error(s)" in done.stderr  # that is the only error


def test_hook_takes_the_project_root_from_its_own_location_without_the_env_variable() -> None:
    """With CLAUDE_PROJECT_DIR unset the root is the folder above .claude (this repo), and a path
    outside its semantic/ folder is ignored."""
    env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"}
    done = subprocess.run(
        [sys.executable, str(HOOK)],
        input=event(config.ROOT / "README.md"),
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0 and done.stdout == "" and done.stderr == ""
    assert load_hook().project_root() == config.ROOT


# ---- the hook's helpers --------------------------------------------------------------------------
def test_edited_semantic_file_only_accepts_yaml_directly_under_semantic(tmp_path: Path) -> None:
    hook = load_hook()
    root = tmp_path

    def accepts(path: Path) -> Path | None:
        found: Path | None = hook.edited_semantic_file(
            {"tool_input": {"file_path": str(path)}}, root
        )
        return found

    assert accepts(root / "semantic" / "metrics.yaml") is not None
    assert accepts(root / "semantic" / "deep" / "x.yaml") is not None
    assert accepts(root / "semantic" / "metrics.yml") is None
    assert accepts(root / "semantic" / "metrics.yaml.bak") is None
    assert accepts(root / "semantic.yaml") is None
    assert accepts(root / "evals" / "semantic" / "x.yaml") is None
    assert accepts(root / "semantic" / ".." / "data" / "x.yaml") is None
    assert accepts(root / "other" / "metrics.yaml") is None
    # a relative path is read against the cwd the event reports, else against the root
    relative = {"cwd": str(root), "tool_input": {"file_path": "semantic/metrics.yaml"}}
    assert hook.edited_semantic_file(relative, root) is not None
    assert hook.edited_semantic_file({"tool_input": {"file_path": "metrics.yaml"}}, root) is None


def test_repo_python_prefers_the_project_venv_and_falls_back_to_the_running_python(
    tmp_path: Path,
) -> None:
    hook = load_hook()
    assert hook.repo_python(tmp_path) == sys.executable
    unix = tmp_path / ".venv" / "bin" / "python"
    unix.parent.mkdir(parents=True)
    unix.write_text("", encoding="utf-8")
    assert hook.repo_python(tmp_path) == str(unix)
    windows = tmp_path / ".venv" / "Scripts" / "python.exe"
    windows.parent.mkdir(parents=True)
    windows.write_text("", encoding="utf-8")
    assert hook.repo_python(tmp_path) == str(windows)


# ---- the configuration files ---------------------------------------------------------------------
def test_settings_json_parses_and_wires_the_hook_and_permissions() -> None:
    settings = json.loads(SETTINGS.read_text(encoding="utf-8"))
    allow = settings["permissions"]["allow"]
    for prefix in (
        "uv run pytest",
        "plainquery lint",
        "python -m plainquery.cli lint",
        "python -m pytest",
        "python -m evals.run_deterministic",
    ):
        assert f"Bash({prefix})" in allow
        assert f"Bash({prefix} *)" in allow
    deny = settings["permissions"]["deny"]
    assert "Read(./.env*)" in deny
    assert any(rule.startswith("Bash(cat") and ".env" in rule for rule in deny)
    assert not any(rule.startswith("Read(") for rule in allow)
    groups = settings["hooks"]["PostToolUse"]
    assert len(groups) == 1
    assert set(groups[0]["matcher"].split("|")) == {"Edit", "Write"}
    commands = [h["command"] for h in groups[0]["hooks"] if h["type"] == "command"]
    assert len(commands) == 1
    assert ".claude/hooks/lint_semantic.py" in commands[0]
    assert "$CLAUDE_PROJECT_DIR" in commands[0]
    assert HOOK.is_file()


def test_mcp_json_parses() -> None:
    parsed = json.loads((config.ROOT / ".mcp.json").read_text(encoding="utf-8"))
    assert list(parsed["mcpServers"]) == ["plainquery"]


def test_skill_file_has_the_frontmatter_the_brief_requires() -> None:
    text = (config.ROOT / ".claude" / "skills" / "add-metric" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    assert text.startswith("---\n")
    front = text.split("---\n")[1]
    assert "name: add-metric" in front
    assert "description:" in front
    assert "Add or change a governed metric in semantic/metrics.yaml" in front
