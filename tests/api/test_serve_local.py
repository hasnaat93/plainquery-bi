"""`plainquery serve`: the local app wraps the hosted routes and serves public/ at `/`."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from plainquery import config
from plainquery.api import app as hosted_app
from plainquery.cli import build_parser
from plainquery.commands import serve as serve_command
from plainquery.serve_local import build_local_app
from tests.api.test_api import assert_error


@pytest.fixture
def public_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "public"
    (directory / "js").mkdir(parents=True)
    (directory / "index.html").write_text("<!doctype html><title>local</title>", encoding="utf-8")
    (directory / "js" / "app.js").write_text("console.log(1)", encoding="utf-8")
    return directory


def test_the_local_app_serves_public_and_the_same_api(public_dir: Path) -> None:
    local = TestClient(build_local_app(public_dir))
    root = local.get("/")
    assert root.status_code == 200 and "<title>local</title>" in root.text
    assert local.get("/js/app.js").text == "console.log(1)"
    assert local.get("/api/health").json()["ok"] is True
    g = local.post("/api/guard", json={"sql": "SELECT * FROM parcels"}).json()
    assert [r["code"] for r in g["reasons"]] == ["restricted_column"]
    # Same guardrails as the hosted app: body size, JSON only, JSON errors.
    assert_error(
        local.post("/api/guard", content=b" " * 9000, headers={"content-type": "application/json"}),
        413,
    )
    assert_error(
        local.post("/api/guard", content=b"{}", headers={"content-type": "text/plain"}), 400
    )
    assert_error(local.get("/api/nope"), 404, "not_found")  # not the static mount's plain 404
    assert_error(local.post("/api/nope", json={}), 404, "not_found")


def test_the_hosted_app_and_the_local_app_are_separate_objects(public_dir: Path) -> None:
    local = build_local_app(public_dir)
    assert local is not hosted_app
    assert TestClient(hosted_app).get("/").status_code == 404  # hosted never serves public/


def test_the_local_app_needs_a_public_folder(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        build_local_app(tmp_path / "missing")


def test_the_serve_command_is_registered_with_a_port_flag() -> None:
    args = build_parser().parse_args(["serve", "--port", "8765"])
    assert (args.command, args.port, args.host) == ("serve", 8765, "127.0.0.1")
    assert build_parser().parse_args(["serve"]).port == 8000


def test_the_serve_command_starts_uvicorn_on_the_given_port(
    public_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import uvicorn

    seen: dict[str, Any] = {}

    def fake_run(application: Any, **kwargs: Any) -> None:
        seen["app"], seen["kwargs"] = application, kwargs

    monkeypatch.setattr(uvicorn, "run", fake_run)
    monkeypatch.setattr(config, "PUBLIC_DIR", public_dir)
    code = serve_command.run(argparse.Namespace(port=8765, host="127.0.0.1"))
    assert code == 0
    assert seen["kwargs"] == {"host": "127.0.0.1", "port": 8765, "log_level": "warning"}
    assert TestClient(seen["app"]).get("/").status_code == 200
    assert "http://127.0.0.1:8765/" in capsys.readouterr().out


def test_the_serve_command_refuses_a_bad_port_and_a_missing_public_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert serve_command.run(argparse.Namespace(port=0, host="127.0.0.1")) == 2
    assert serve_command.run(argparse.Namespace(port=70000, host="127.0.0.1")) == 2
    monkeypatch.setattr(config, "PUBLIC_DIR", tmp_path / "missing")
    assert serve_command.run(argparse.Namespace(port=8000, host="127.0.0.1")) == 1
    assert "not found" in capsys.readouterr().err


def test_importing_the_hosted_app_does_not_import_uvicorn_or_the_serve_module() -> None:
    code = (
        "import sys; import plainquery.api; "
        "print(sorted(m for m in ('uvicorn','plainquery.serve_local','plainquery.commands.serve') "
        "if m in sys.modules))"
    )
    done = subprocess.run(
        [sys.executable, "-c", code],
        cwd=config.ROOT,
        env={**os.environ, "PYTHONPATH": str(config.ROOT)},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr[-1000:]
    assert done.stdout.strip() == "[]"
