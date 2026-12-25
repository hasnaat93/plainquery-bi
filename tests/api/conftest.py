"""Fixtures for the API tests. They use the hosted database and never read the real recordings."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from plainquery import recordings
from plainquery.agent.trace import Trace
from plainquery.api import EVALS_SUMMARY_ENV, app
from tests.api.builders import write_all


@pytest.fixture(scope="session")
def fixture_traces(
    hosted_db_path: Path, tmp_path_factory: pytest.TempPathFactory
) -> tuple[Path, dict[str, Trace]]:
    """Directory holding run-r1, r2, r3 and sql4 fixtures, built once with the real tools."""
    directory = tmp_path_factory.mktemp("recordings")
    return directory, write_all(directory)


@pytest.fixture
def recordings_dir(
    fixture_traces: tuple[Path, dict[str, Trace]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """A private copy of the fixture recordings (tests may tamper with it) set as the active one."""
    directory = tmp_path / "recordings"
    directory.mkdir()
    for src in fixture_traces[0].glob("run-*.json"):
        (directory / src.name).write_bytes(src.read_bytes())
    monkeypatch.setenv(recordings.ENV_DIR, str(directory))
    return directory


@pytest.fixture(autouse=True)
def isolate_inputs(
    hosted_db_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    """No test here reads the real recordings/ or data/evals_summary.json unless it sets them."""
    monkeypatch.setenv(recordings.ENV_DIR, str(tmp_path / "no-recordings"))
    monkeypatch.setenv(EVALS_SUMMARY_ENV, str(tmp_path / "no-evals.json"))
    yield


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)
