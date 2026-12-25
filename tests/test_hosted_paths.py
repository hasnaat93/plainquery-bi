"""The hosted function reads only the files Vercel ships (AC19).

`vercel.json` leaves tests/, evals/ and docs/ out of the function bundle. If any route opened a file
there, the deployed site would fail while every local test passed. A fresh interpreter (so no cache
is warm) installs an audit hook before importing the app, serves every route, and prints every file
Python opened. The audit hook sees `open`, `io.open`, `os.open`, `pathlib` reads and imports, which is
everything a patched `builtins.open` would see and more. DuckDB reads its database file in native
code, so that one file is checked by name: it must lie under data/.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from plainquery import config

PROBE = r"""
import json, sys

opened = []


def hook(event, args):
    if event == "open":
        path, mode = args[0], args[1]
        if isinstance(path, (str, bytes, os.PathLike)):
            opened.append([os.fsdecode(path), mode if isinstance(mode, str) else ""])


import os

sys.addaudithook(hook)

from fastapi.testclient import TestClient
from plainquery.api import app

c = TestClient(app)
status = {}


def hit(name, response):
    status[name] = response.status_code


catalog = c.get("/api/catalog").json()
hit("health", c.get("/api/health"))
hit("catalog", c.get("/api/catalog"))
for sample in catalog["guard_samples"]:
    hit("guard:" + sample["id"], c.post("/api/guard", json={"sql": sample["sql"]}))
for example in catalog["examples"]:
    hit("compile:" + example["id"], c.post("/api/compile", json=example["metric_query"]))
    hit("run:" + example["id"], c.post("/api/run", json={"metric_query": example["metric_query"]}))
hit("run_sql", c.post("/api/run", json={"sql": "SELECT carrier_name FROM carriers"}))
hit("run_rejected", c.post("/api/run", json={"sql": "SELECT * FROM parcels"}))
runs = c.get("/api/runs").json()
hit("runs", c.get("/api/runs"))
for item in runs:
    hit("get:" + item["id"], c.get("/api/runs/" + item["id"]))
    hit("replay:" + item["id"], c.post("/api/runs/" + item["id"] + "/replay"))
hit("unknown_run", c.get("/api/runs/nope"))
hit("evals", c.get("/api/evals"))
hit("not_found", c.get("/api/nothing"))
from plainquery import config

print(json.dumps({"status": status, "opened": opened, "db": str(config.HOSTED_DB)}))
"""


def run_probe() -> dict[str, object]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("PLAINQUERY_")}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.pop("PYTHONPATH", None)
    done = subprocess.run(
        [sys.executable, "-c", PROBE],
        cwd=config.ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    result: dict[str, object] = json.loads(done.stdout.strip().splitlines()[-1])
    return result


@pytest.fixture(scope="module")
def probe() -> dict[str, object]:
    return run_probe()


def repo_files(probe: dict[str, object]) -> list[tuple[str, str]]:
    """(path relative to the repo root, mode) for every opened file that lies in the repo itself.

    The virtual environment sits inside the repo folder on a developer machine and is not part of
    the bundle, so it is left out here; third-party packages are installed separately by Vercel.
    """
    root = config.ROOT.resolve()
    found: list[tuple[str, str]] = []
    opened = probe["opened"]
    assert isinstance(opened, list)
    for raw, mode in opened:
        path = Path(raw)
        if not path.is_absolute():
            path = Path.cwd() / path
        try:
            rel = path.resolve().relative_to(root)
        except (ValueError, OSError):
            continue
        if rel.parts and rel.parts[0] in {".venv", ".git"}:
            continue
        found.append((rel.as_posix(), mode))
    return found


def test_the_probe_served_every_route(probe: dict[str, object]) -> None:
    status = probe["status"]
    assert isinstance(status, dict)
    assert status["health"] == 200 and status["catalog"] == 200 and status["evals"] == 200
    assert status["run_sql"] == 200 and status["run_rejected"] == 422
    assert status["unknown_run"] == 404 and status["not_found"] == 404
    assert [k for k in status if k.startswith("replay:")], "no recording was replayed"
    assert all(v == 200 for k, v in status.items() if k.startswith(("replay:", "get:", "run:")))
    assert len([k for k in status if k.startswith("guard:")]) >= 9


def test_ac19_the_hosted_app_opens_nothing_from_excluded_folders(
    probe: dict[str, object],
) -> None:
    files = repo_files(probe)
    assert files, "the probe recorded no repo files; the audit hook is not working"
    excluded = [p for p, _ in files if p.split("/")[0] in {"tests", "evals", "docs"}]
    assert excluded == []


def test_ac19_every_opened_repo_file_is_in_a_shipped_folder(probe: dict[str, object]) -> None:
    files = repo_files(probe)
    shipped = {"data", "semantic", "recordings", "plainquery"}
    stray = sorted({p for p, _ in files if p.split("/")[0] not in shipped})
    assert stray == []
    top = {p.split("/")[0] for p, _ in files}
    assert {"semantic", "recordings", "plainquery"} <= top, top


def test_ac19_the_hosted_app_writes_nothing_into_the_repo(probe: dict[str, object]) -> None:
    writes = [p for p, mode in repo_files(probe) if set(mode) & set("wax+")]
    assert writes == []


def test_ac19_the_database_file_lies_in_data(probe: dict[str, object]) -> None:
    db = Path(str(probe["db"])).resolve()
    assert db.is_relative_to((config.ROOT / "data").resolve())
    assert db.name == "larkbox.duckdb" and db.is_file()
