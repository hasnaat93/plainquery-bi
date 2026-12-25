"""AC17: recordings and eval results hold nothing that must not leave the machine, and each
recording carries its provenance fields.

The scan reads every committed recordings/*.json and evals/results/*.json. A planted fixture proves
the scan fails when it should, so a clean result means something.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from plainquery import config, scrub

RECORDINGS = sorted(config.RECORDINGS_DIR.glob("*.json"))
RESULTS = sorted(config.RESULTS_DIR.glob("*.json"))
HEADER_FIELDS = {
    "schema_version",
    "run_id",
    "question",
    "arm",
    "driver",
    "model",
    "date",
    "prompt_hash",
    "steps",
    "tokens",
    "runs_made",
    "runs_discarded",
}
TOKEN_FIELDS = {"input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens"}

# Built from parts so this file holds no path or address of its own.
PLANTED_PATH = "C:" + "\\" + "Users" + "\\" + "somebody" + "\\" + "repo"


def _scan(path: Path) -> list[scrub.Finding]:
    return scrub.scan_json_file(path)


def test_ac17_there_are_files_to_scan() -> None:
    names = {p.name for p in RECORDINGS}
    assert {"run-r1.json", "run-r2.json", "run-r3.json", "attempts.json"} <= names
    assert "spend.json" in {p.name for p in RESULTS}


@pytest.mark.parametrize("path", RECORDINGS + RESULTS, ids=lambda p: f"{p.parent.name}/{p.name}")
def test_ac17_committed_recordings_and_results_have_no_findings(path: Path) -> None:
    findings = _scan(path)
    assert findings == [], "\n".join(str(f) for f in findings)


def test_ac17_a_planted_home_path_fails_the_scan(tmp_path: Path) -> None:
    source = config.RECORDINGS_DIR / "run-r1.json"
    assert _scan(source) == []
    clean = json.loads(source.read_text("utf-8"))
    clean["steps"][0]["note"] = f"looked in {PLANTED_PATH}"
    planted = tmp_path / "run-planted.json"
    planted.write_text(json.dumps(clean), encoding="utf-8")
    findings = _scan(planted)
    assert findings
    assert {f.pattern for f in findings} >= {"windows_home_path"}


@pytest.mark.parametrize(
    ("value", "pattern"),
    [
        ("mail me at someone@example.org", "email"),
        ("token " + "sk-" + "ant-api03-abc", "key_prefix"),
        ("session 123e4567-e89b-12d3-a456-426614174000", "uuid"),
        ("cache under " + "App" + "Data", "appdata"),
        ("/home/dev/x", "unix_home_path"),
    ],
)
def test_ac17_other_planted_values_fail_the_scan(tmp_path: Path, value: str, pattern: str) -> None:
    f = tmp_path / "planted.json"
    f.write_text(json.dumps({"header": {"question": value}}), encoding="utf-8")
    assert pattern in {x.pattern for x in _scan(f)}


def test_ac17_hash_fields_are_allowed_and_nothing_else_is(tmp_path: Path) -> None:
    sha = "0123456789abcdef" * 4
    ok = tmp_path / "ok.json"
    ok.write_text(
        json.dumps({"header": {"prompt_hash": sha}, "steps": [{"result_digest": sha}]}),
        encoding="utf-8",
    )
    assert _scan(ok) == []
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"header": {"question": sha}}), encoding="utf-8")
    assert {f.pattern for f in _scan(bad)} == {"hex_run"}


@pytest.mark.parametrize(
    "path",
    [p for p in RECORDINGS if p.name.startswith("run-")],
    ids=lambda p: p.name,
)
def test_ac17_every_recording_header_has_the_provenance_fields(path: Path) -> None:
    header = json.loads(path.read_text("utf-8"))["header"]
    assert set(header) >= HEADER_FIELDS
    assert header["driver"] == "claude-code"
    assert header["model"]
    assert header["date"]
    assert header["prompt_hash"]
    assert isinstance(header["steps"], int) and header["steps"] >= 1
    assert set(header["tokens"]) >= TOKEN_FIELDS
    assert isinstance(header["runs_made"], int) and header["runs_made"] >= 1
    assert isinstance(header["runs_discarded"], int) and header["runs_discarded"] >= 0
    assert header["runs_discarded"] <= header["runs_made"] - 1
