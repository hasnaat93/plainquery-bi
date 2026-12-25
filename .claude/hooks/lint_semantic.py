"""PostToolUse hook: after Claude edits a YAML file under semantic/, run `plainquery lint`.

Claude Code sends the hook input as JSON on stdin. This script acts only when tool_input.file_path
is a .yaml file under <project>/semantic/. Then it runs `python -m plainquery.cli lint` from the
project root with the repo's own Python. A failing lint prints its output to stderr and exits 2,
which makes Claude Code hand that text back to the model. Any other case exits 0 and prints nothing.

The project root is $CLAUDE_PROJECT_DIR when set, else the folder two levels above this file.
Only the standard library is used, so any Python can start it.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

LINT_TIMEOUT_S = 120


def project_root() -> Path:
    given = os.environ.get("CLAUDE_PROJECT_DIR", "").strip()
    return Path(given) if given else Path(__file__).resolve().parents[2]


def edited_semantic_file(payload: object, root: Path) -> Path | None:
    """The edited path when it is a .yaml file under <root>/semantic/, else None."""
    if not isinstance(payload, dict):
        return None
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return None
    raw = tool_input.get("file_path")
    if not isinstance(raw, str) or not raw:
        return None
    path = Path(raw)
    if not path.is_absolute():
        cwd = payload.get("cwd")
        path = (Path(cwd) if isinstance(cwd, str) and cwd else root) / path
    resolved = Path(os.path.normcase(os.path.abspath(path)))
    semantic_dir = Path(os.path.normcase(os.path.abspath(root / "semantic")))
    if resolved.suffix != ".yaml" or semantic_dir not in resolved.parents:
        return None
    return path


def repo_python(root: Path) -> str:
    """The project's virtual environment Python when it exists, else the running interpreter."""
    for candidate in (root / ".venv" / "Scripts" / "python.exe", root / ".venv" / "bin" / "python"):
        if candidate.is_file():
            return str(candidate)
    return sys.executable


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except (json.JSONDecodeError, UnicodeDecodeError, OSError):
        return 0  # not input for this hook
    root = project_root()
    edited = edited_semantic_file(payload, root)
    if edited is None:
        return 0
    command = [repo_python(root), "-m", "plainquery.cli", "lint"]
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    try:
        done = subprocess.run(
            command,
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=LINT_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        # The lint did not run, so this is not a lint verdict: show it to the user (exit 1).
        print(f"semantic lint hook could not run lint: {type(exc).__name__}", file=sys.stderr)
        return 1
    if done.returncode == 0:
        return 0
    name = edited.name
    output = (done.stdout + done.stderr).strip()
    print(
        f"plainquery lint failed after the edit to semantic/{name}. Fix these before going on:\n"
        f"{output}",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    sys.exit(main())
