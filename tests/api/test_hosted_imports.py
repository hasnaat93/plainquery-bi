"""The hosted request path stays light and model-free.

A fresh interpreter imports the hosted app, serves every route (including a replay) and then lists
what got imported. Nothing may pull in anthropic, mcp, uvicorn or a real model driver. A static
check also keeps `import duckdb` out of the API files (versions come from importlib.metadata).
"""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from plainquery import config, recordings

FORBIDDEN = [
    "anthropic",
    "mcp",
    "uvicorn",
    "plainquery.agent.drivers.anthropic_driver",
    "plainquery.agent.drivers.claude_code",
    "plainquery.mcp_server",
    "plainquery.cli",
]

PROBE = """
import json, sys
from fastapi.testclient import TestClient
from plainquery.api import app

c = TestClient(app)
codes = {}
codes["health"] = c.get("/api/health").status_code
codes["catalog"] = c.get("/api/catalog").status_code
codes["guard"] = c.post("/api/guard", json={"sql": "SELECT 1"}).status_code
codes["compile"] = c.post("/api/compile", json={"metric_id": "pickup_rate"}).status_code
codes["run"] = c.post("/api/run", json={"sql": "SELECT carrier_name FROM carriers"}).status_code
codes["runs"] = c.get("/api/runs").status_code
codes["get"] = c.get("/api/runs/r1").status_code
codes["replay"] = c.post("/api/runs/r1/replay").status_code
codes["evals"] = c.get("/api/evals").status_code
bad = sorted(
    m for m in sys.modules
    if any(m == f or m.startswith(f + ".") for f in json.loads(sys.argv[1]))
)
print(json.dumps({"codes": codes, "forbidden": bad, "loaded": len(sys.modules)}))
"""


def test_ac19_the_hosted_path_imports_no_model_driver_mcp_or_server(
    fixture_traces: tuple[Path, dict[str, object]],
) -> None:
    env = {
        **os.environ,
        "PYTHONPATH": str(config.ROOT),
        recordings.ENV_DIR: str(fixture_traces[0]),
    }
    done = subprocess.run(
        [sys.executable, "-c", PROBE, json.dumps(FORBIDDEN)],
        cwd=config.ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    out = json.loads(done.stdout.strip().splitlines()[-1])
    assert out["codes"] == {
        "health": 200,
        "catalog": 200,
        "guard": 200,
        "compile": 200,
        "run": 200,
        "runs": 200,
        "get": 200,
        "replay": 200,
        "evals": 200,
    }
    assert out["forbidden"] == []


API_FILES = ["api.py", "recordings.py", "examples.py", "serve_local.py"]


@pytest.mark.parametrize("name", API_FILES)
def test_the_api_files_do_not_import_duckdb_anthropic_mcp_or_drivers(name: str) -> None:
    tree = ast.parse((config.ROOT / "plainquery" / name).read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    for module in imported:
        root = module.split(".")[0]
        assert root not in {"duckdb", "anthropic", "mcp", "uvicorn"}, (name, module)
        assert "drivers.anthropic_driver" not in module and "drivers.claude_code" not in module
