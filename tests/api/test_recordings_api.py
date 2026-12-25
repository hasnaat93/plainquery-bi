"""Recorded runs over HTTP: list, get, replay (live tools), tamper detection, unknown ids.

The recordings are fixtures built by the real loop with a scripted model (tests/api/builders.py).
Nothing here depends on the real recordings/ folder.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from plainquery import config, recordings
from plainquery.agent.trace import ReplayResult, Trace
from plainquery.recordings import RecordingError, list_recordings, load_recording
from tests.api.builders import write_trace
from tests.api.test_api import assert_error, assert_no_traceback


def test_ac19_runs_lists_every_recording_with_its_provenance(
    client: TestClient, recordings_dir: Path, fixture_traces: tuple[Path, dict[str, Trace]]
) -> None:
    r = client.get("/api/runs")
    assert r.status_code == 200
    items = {i["id"]: i for i in r.json()}
    assert set(items) == {"r1", "r2", "r3", "sql4"}
    r1 = items["r1"]
    assert set(r1) == {
        "id",
        "question",
        "outcome",
        "date",
        "model",
        "driver",
        "steps",
        "runs_made",
        "runs_discarded",
    }
    assert r1["outcome"] == "answer" and items["r2"]["outcome"] == "clarify"
    assert items["r3"]["outcome"] == "decline"
    recorded = fixture_traces[1]["r1"].header
    assert r1["question"] == recorded.question
    assert r1["steps"] == recorded.steps == 3
    assert (r1["driver"], r1["model"]) == (recorded.driver, recorded.model)
    assert (r1["runs_made"], r1["runs_discarded"]) == (1, 0)


def test_ac19_runs_is_empty_when_there_is_no_recordings_folder(client: TestClient) -> None:
    r = client.get("/api/runs")  # the autouse fixture points at a folder that does not exist
    assert r.status_code == 200 and r.json() == []


def test_ac19_get_run_returns_the_recorded_trace(
    client: TestClient, recordings_dir: Path, fixture_traces: tuple[Path, dict[str, Trace]]
) -> None:
    r = client.get("/api/runs/r1")
    assert r.status_code == 200
    got = Trace.model_validate(r.json())
    assert got == fixture_traces[1]["r1"]
    assert got.header.run_id == "r1" and got.outcome.kind == "answer"
    assert [c.name for s in got.steps for c in s.calls] == ["describe_metric", "run_metric"]


def test_ac19_replay_reruns_the_tools_and_matches(
    client: TestClient, recordings_dir: Path, fixture_traces: tuple[Path, dict[str, Trace]]
) -> None:
    for run_id in ("r1", "r2", "r3"):
        r = client.post(f"/api/runs/{run_id}/replay")
        assert r.status_code == 200, r.text
        result = ReplayResult.model_validate(r.json())
        recorded = fixture_traces[1][run_id]
        assert result.run_id == run_id
        assert result.diverged is False, run_id
        assert result.prompt_stale is False
        assert result.outcome.text == recorded.outcome.text
        assert result.outcome.kind == recorded.outcome.kind
        assert all(c.live == "match" for s in result.steps for c in s.calls)
    r1 = ReplayResult.model_validate(client.post("/api/runs/r1/replay").json())
    assert [c.live for s in r1.steps for c in s.calls] == ["match", "match"]
    assert len(r1.results) == 1 and r1.results[0].row_count == 8  # tools really ran
    assert r1.results[0].metric_ref is not None and r1.results[0].metric_ref.id == "pickup_rate"


def test_ac19_every_replay_request_gets_a_fresh_toolbox(
    client: TestClient, recordings_dir: Path
) -> None:
    """sql4 spends the whole run_sql cap (4 calls). If a toolbox outlived a request, the second
    replay would hit `call_cap` and diverge."""
    first = ReplayResult.model_validate(client.post("/api/runs/sql4/replay").json())
    second = ReplayResult.model_validate(client.post("/api/runs/sql4/replay").json())
    for result in (first, second):
        calls = [c for s in result.steps for c in s.calls]
        assert [c.name for c in calls] == ["run_sql"] * 4
        assert all(c.ok and c.live == "match" for c in calls)
        assert result.diverged is False
        assert result.outcome.kind == "answer"


def test_ac19_a_tampered_tool_input_is_reported_as_diverged(
    client: TestClient, recordings_dir: Path
) -> None:
    path = recordings_dir / "run-r1.json"
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    data["steps"][1]["calls"][0]["input"]["time_range"]["to"] = "2026-07-01"  # Q3 cut off
    path.write_text(json.dumps(data), encoding="utf-8")
    r = client.post("/api/runs/r1/replay")
    assert r.status_code == 200
    result = ReplayResult.model_validate(r.json())
    assert result.diverged is True
    live = {c.name: c.live for s in result.steps for c in s.calls}
    assert live == {"describe_metric": "match", "run_metric": "diverged"}
    assert result.results[0].row_count == 4  # the tools ran the changed query for real


def test_ac19_a_tampered_result_digest_is_reported_as_diverged(
    client: TestClient, recordings_dir: Path
) -> None:
    path = recordings_dir / "run-r1.json"
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    data["steps"][1]["calls"][0]["result_digest"] = "0" * 64
    path.write_text(json.dumps(data), encoding="utf-8")
    result = ReplayResult.model_validate(client.post("/api/runs/r1/replay").json())
    assert result.diverged is True
    assert [c.live for s in result.steps for c in s.calls] == ["match", "diverged"]


def test_ac19_a_changed_prompt_hash_marks_the_replay_stale(
    client: TestClient, recordings_dir: Path
) -> None:
    path = recordings_dir / "run-r3.json"
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    data["header"]["prompt_hash"] = "f" * 64
    path.write_text(json.dumps(data), encoding="utf-8")
    result = ReplayResult.model_validate(client.post("/api/runs/r3/replay").json())
    assert result.prompt_stale is True
    assert result.diverged is False  # the decisions still replay; the footnote is about the prompt


@pytest.mark.parametrize(
    "run_id", ["nope", "R1", "r1 ", "..", "run-r1", "r1.json", "%2e%2e%2fetc", "x" * 3000]
)
def test_ac19_an_unknown_id_is_404_for_get_and_replay(
    client: TestClient, recordings_dir: Path, run_id: str
) -> None:
    for method, path in (("GET", f"/api/runs/{run_id}"), ("POST", f"/api/runs/{run_id}/replay")):
        r = client.request(method, path)
        assert r.status_code == 404, (path[:60], r.status_code)
        assert r.json()["error"]["code"] in {"unknown_run", "not_found"}
        assert_no_traceback(r.text)
    err = assert_error(client.get("/api/runs/nope"), 404, "unknown_run")
    assert "nope" not in err["message"]  # the id is not echoed


def test_ac19_ids_come_from_the_header_not_the_file_name(
    client: TestClient, recordings_dir: Path, fixture_traces: tuple[Path, dict[str, Trace]]
) -> None:
    (recordings_dir / "run-r2.json").rename(recordings_dir / "run-renamed.json")
    assert client.get("/api/runs/r2").status_code == 200
    assert client.get("/api/runs/renamed").status_code == 404


def test_ac19_a_broken_recording_is_skipped_in_the_list_and_a_clean_500_when_asked(
    client: TestClient, recordings_dir: Path
) -> None:
    (recordings_dir / "run-r3.json").write_text("{this is not json", encoding="utf-8")
    (recordings_dir / "run-r2.json").write_text('{"header": {}}', encoding="utf-8")
    (recordings_dir / "run-binary.json").write_bytes(b"\xff\xfe\x00\x01")
    (recordings_dir / "notes.json").write_text("{}", encoding="utf-8")  # not run-*.json
    ids = {i["id"] for i in client.get("/api/runs").json()}
    assert ids == {"r1", "sql4"}
    r = client.get("/api/runs/r3")
    err = assert_error(r, 500, "recording_unreadable")
    assert err["message"] == "The recording could not be read."
    assert str(recordings_dir) not in r.text
    assert_error(client.post("/api/runs/r3/replay"), 500, "recording_unreadable")
    assert client.get("/api/runs/r1").status_code == 200  # the others still work


# ---- the loader on its own ----------------------------------------------------------------------
def test_loader_takes_a_directory_parameter_and_a_missing_directory_is_empty(
    recordings_dir: Path, tmp_path: Path
) -> None:
    assert {t.header.run_id for t in list_recordings(recordings_dir)} == {"r1", "r2", "r3", "sql4"}
    assert list_recordings(tmp_path / "missing") == []
    assert load_recording("r1", tmp_path / "missing") is None
    assert load_recording("nope", recordings_dir) is None
    found = load_recording("r2", recordings_dir)
    assert found is not None and found.header.run_id == "r2"


def test_loader_reads_the_directory_from_the_environment(
    recordings_dir: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert len(list_recordings()) == 4
    monkeypatch.setenv(recordings.ENV_DIR, str(tmp_path / "elsewhere"))
    assert list_recordings() == []
    monkeypatch.delenv(recordings.ENV_DIR)
    assert recordings.recordings_dir() == config.RECORDINGS_DIR


def test_loader_keeps_the_first_file_for_a_repeated_run_id(
    recordings_dir: Path, fixture_traces: tuple[Path, dict[str, Trace]]
) -> None:
    twin = fixture_traces[1]["r1"].model_copy(deep=True)
    write_trace(recordings_dir, twin, name="run-r1-copy.json")
    ids = [t.header.run_id for t in list_recordings(recordings_dir)]
    assert ids.count("r1") == 1


def test_loader_never_builds_a_path_from_the_id(recordings_dir: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside.json"
    outside.write_text("{}", encoding="utf-8")
    for bad in ("../outside", "..\\outside", "/etc/passwd", "C:\\x", "r1/../r2"):
        assert load_recording(bad, recordings_dir) is None


def test_loader_raises_a_fixed_error_for_a_broken_file_named_for_the_id(
    recordings_dir: Path,
) -> None:
    (recordings_dir / "run-r2.json").write_text("nope", encoding="utf-8")
    with pytest.raises(RecordingError) as caught:
        load_recording("r2", recordings_dir)
    assert caught.value.message == "The recording could not be read."
    assert str(recordings_dir) not in str(caught.value)
