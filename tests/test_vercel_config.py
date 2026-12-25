"""The hosted function must work with only the files vercel.json ships (AC19).

`excludeFiles` removes files from the function bundle. If the hosted app read one of them, the
deployed site would fail while every local test passed. This test copies the repo without the
excluded files into a temp folder, imports the app from the copy in a fresh interpreter, and serves
every route, including a replay of a recording. The copy also proves the app reads nothing from
evals/, tests/ or docs/, and nothing from outside the copied folder.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from plainquery import config

REQUIRED = ["app", "plainquery", "semantic", "data", "recordings", "public"]
SKIP_DIRS = {".git", ".venv", "node_modules", "__pycache__", ".mypy_cache", ".ruff_cache"}
SKIP_DIRS |= {".pytest_cache"}

PROBE = """
import json, sys
from pathlib import Path
from fastapi.testclient import TestClient
import plainquery
from plainquery.api import app

root = Path(sys.argv[1]).resolve()
assert Path(plainquery.__file__).resolve().is_relative_to(root), plainquery.__file__
c = TestClient(app)
r = {}
r["health"] = c.get("/api/health").json()["ok"]
r["catalog"] = len(c.get("/api/catalog").json()["metrics"])
r["guard"] = c.post("/api/guard", json={"sql": "SELECT * FROM parcels"}).json()["ok"]
r["runs"] = [x["id"] for x in c.get("/api/runs").json()]
ex = c.get("/api/catalog").json()["examples"][0]["metric_query"]
res = c.post("/api/run", json={"metric_query": ex})
r["run"] = [res.status_code, res.json()["row_count"]]
rep = c.post("/api/runs/r1/replay")
r["replay"] = [rep.status_code, rep.json().get("diverged")]
r["evals"] = c.get("/api/evals").status_code
print(json.dumps(r))
"""


def excluded_patterns() -> list[str]:
    cfg = json.loads((config.ROOT / "vercel.json").read_text(encoding="utf-8"))
    raw = cfg["functions"]["app/main.py"]["excludeFiles"]
    assert raw.startswith("{") and raw.endswith("}"), "keep excludeFiles in {a/**,b/**} form"
    return [p.strip() for p in raw[1:-1].split(",") if p.strip()]


def is_excluded(rel: str, patterns: list[str]) -> bool:
    for pattern in patterns:
        assert pattern.endswith("/**"), "this test understands only 'folder/**' patterns"
        if rel == pattern[:-3] or rel.startswith(pattern[:-2]):
            return True
    return False


def test_vercel_json_never_excludes_what_the_hosted_app_reads() -> None:
    patterns = excluded_patterns()
    for needed in REQUIRED:
        assert not is_excluded(f"{needed}/x", patterns), f"{needed}/ must stay in the bundle"
    cfg = json.loads((config.ROOT / "vercel.json").read_text(encoding="utf-8"))
    assert cfg["framework"] == "fastapi", "without it every /api route is a 404 on Vercel"
    assert cfg["functions"]["app/main.py"]["maxDuration"] == 15
    ignore = (config.ROOT / ".gitignore").read_text(encoding="utf-8")
    assert "larkbox.duckdb\n" not in ignore.replace("*.duckdb.", "")


def test_the_excluded_folders_are_exactly_the_ones_the_hosted_app_never_reads() -> None:
    patterns = excluded_patterns()
    for folder in ("tests", "evals", "docs"):
        assert f"{folder}/**" in patterns
    raw = (config.ROOT / "vercel.json").read_text(encoding="utf-8")
    cfg = json.loads(raw)
    exclude = cfg["functions"]["app/main.py"]["excludeFiles"]
    for kept in ("data", "semantic", "recordings", "plainquery", "app"):
        assert kept not in exclude, f"{kept} must never be named in excludeFiles"
    assert "includeFiles" not in cfg["functions"]["app/main.py"]
    assert (config.ROOT / "app" / "main.py").is_file()


def test_the_database_is_committed_and_not_ignored() -> None:
    done = subprocess.run(
        ["git", "check-ignore", "data/larkbox.duckdb"],
        cwd=config.ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 1, f"data/larkbox.duckdb is ignored: {done.stdout}"
    tracked = subprocess.run(
        ["git", "ls-files", "--error-unmatch", "data/larkbox.duckdb"],
        cwd=config.ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert tracked.returncode == 0, "data/larkbox.duckdb must be committed: Vercel builds from git"


def test_no_dockerfile_ships() -> None:
    listing = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=config.ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    names = {"dockerfile", "docker-compose.yml", "docker-compose.yaml", ".dockerignore"}
    found = [p for p in listing if Path(p).name.lower() in names]
    assert found == [], "Docker is not installed here, so nothing Docker-related can be tested"


def test_the_example_env_file_holds_no_key() -> None:
    text = (config.ROOT / ".env.example").read_text(encoding="utf-8")
    values = {}
    for line in text.splitlines():
        if line.strip() and not line.lstrip().startswith("#") and "=" in line:
            name, _, value = line.partition("=")
            values[name.strip()] = value.strip()
    assert values["ANTHROPIC_API_KEY"] == ""
    assert not re.search(r"sk-[A-Za-z0-9_-]{8,}", text)
    assert not re.search(r"(?i)(secret|token|password)\s*=\s*\S", text)


@pytest.mark.heavy
def test_ac19_the_app_runs_from_a_copy_without_the_excluded_files(tmp_path: Path) -> None:
    patterns = excluded_patterns()
    dest = tmp_path / "bundle"
    for current, dirs, files in os.walk(config.ROOT):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        base = Path(current)
        for name in files:
            source = base / name
            rel = source.relative_to(config.ROOT).as_posix()
            if is_excluded(rel, patterns) or name.endswith((".tmp", ".wal", ".pyc")):
                continue
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
    assert not (dest / "evals").exists() and not (dest / "tests").exists()
    assert not (dest / "docs").exists()
    env = {k: v for k, v in os.environ.items() if not k.startswith("PLAINQUERY_")}
    env["PYTHONPATH"] = str(dest)
    done = subprocess.run(
        [sys.executable, "-c", PROBE, str(dest)],
        cwd=dest,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-1500:]
    out = json.loads(done.stdout.strip().splitlines()[-1])
    assert out["health"] is True
    assert out["catalog"] == 8
    assert out["guard"] is False
    assert out["runs"] == ["r1", "r2", "r3"]
    assert out["run"][0] == 200 and out["run"][1] > 0
    assert out["replay"] == [200, False]
    assert out["evals"] == 200


def test_the_hosted_site_sends_the_security_headers_the_browser_test_runs_under() -> None:
    cfg = json.loads((config.ROOT / "vercel.json").read_text(encoding="utf-8"))
    rules = [r for r in cfg["headers"] if r["source"] == "/(.*)"]
    assert len(rules) == 1, "one rule for every path"
    sent = {h["key"]: h["value"] for h in rules[0]["headers"]}
    assert sent["X-Content-Type-Options"] == "nosniff"
    assert sent["X-Frame-Options"] == "DENY"
    assert sent["Referrer-Policy"] == "no-referrer"
    smoke = (config.ROOT / "tests" / "browser" / "smoke.mjs").read_text(encoding="utf-8")
    found = re.search(r'^export const CSP = "([^"]+)";$', smoke, re.MULTILINE)
    assert found, 'tests/browser/smoke.mjs must export the policy as `export const CSP = "...";`'
    assert sent["Content-Security-Policy"] == found.group(1), "the site and the browser test differ"
    policy = sent["Content-Security-Policy"]
    for directive in ("default-src 'none'", "script-src 'self'", "frame-ancestors 'none'"):
        assert directive in policy
    assert "unsafe-inline" not in policy and "unsafe-eval" not in policy
