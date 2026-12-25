"""The scrubber finds common token formats, not only sk-ant keys. Every secret below is built from
parts so this file holds nothing that looks like a real one."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from plainquery.scrub import scan_file, scan_text

NO_NAMES: list[str] = []
REPO = Path(__file__).resolve().parent.parent

GITHUB_TOKEN = "gh" + "p_" + "a1B2c3D4e5" * 3 + "a1B2c3"
GITHUB_FINE = "github" + "_pat_" + "11ABCDEFG0" + "_" + "x9Y8z7W6v5" * 4
AWS_KEY = "AK" + "IA" + "IOSFODNN7EXAMPLE"
JWT = "ey" + "J" + "hbGciOiJIUzI1NiJ9" + "." + "eyJzdWIiOiIxIn0" + "." + "c2lnbmF0dXJl"
BEARER = "Bear" + "er " + "abcdEFGH1234ijklMNOP5678"


@pytest.mark.parametrize(
    ("text", "pattern"),
    [
        (f"token {GITHUB_TOKEN}", "github_token"),
        (f"token {GITHUB_FINE}", "github_token"),
        (f"key {AWS_KEY}", "aws_key"),
        (f"jwt {JWT}", "jwt"),
        (f"Authorization: {BEARER}", "bearer_token"),
        ('"api_key": "abcd1234efgh"', "secret_assignment"),
        ("password = hunter2hunter2", "secret_assignment"),
        ("session_id: 0198-abc", "secret_assignment"),
        ("export SECRET=abcdef123456", "secret_assignment"),
        ("access_token=zzzz9999", "secret_assignment"),
    ],
)
def test_token_formats_are_found(text: str, pattern: str) -> None:
    findings = scan_text("clean line\n" + text, machine_names=NO_NAMES)
    assert pattern in {f.pattern for f in findings}, text
    assert next(f for f in findings if f.pattern == pattern).line == 2


@pytest.mark.parametrize(
    "text",
    [
        '"input_tokens": 1200, "output_tokens": 80',
        "max_tokens = 1500",
        "the token budget is small",
        "a secret santa and a password policy",
        "Bearer of bad news",
        "tokens: 12",
        "session ended after 3 steps",
    ],
)
def test_ordinary_words_and_counters_are_not_flagged(text: str) -> None:
    assert scan_text(text, machine_names=NO_NAMES) == []


def test_the_shipped_recordings_and_results_are_clean() -> None:
    files = sorted((REPO / "recordings").glob("*.json")) + sorted(
        (REPO / "evals" / "results").glob("*.json")
    )
    assert files
    for f in files:
        json.loads(f.read_text(encoding="utf-8"))
        assert scan_file(f, machine_names=NO_NAMES) == [], f.name
