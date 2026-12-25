"""The scrub scanner (AC17 scanner half): it must find what it is meant to find and let hashes by."""

from __future__ import annotations

import getpass
import json
from pathlib import Path

import pytest

from plainquery import scrub
from plainquery.scrub import (
    ALLOWED_HASH_KEYS,
    Finding,
    machine_identifiers,
    scan_file,
    scan_json_file,
    scan_text,
)

NO_NAMES: list[str] = []


def _patterns(findings: list[Finding]) -> set[str]:
    return {f.pattern for f in findings}


# Built from parts so this file does not itself contain a real-looking path or key.
WIN_HOME = "C:" + "\\" + "Users" + "\\" + "someone" + "\\" + "work"
WIN_HOME_ESCAPED = "C:" + "\\\\" + "Users" + "\\\\" + "someone"
UUID = "123e4567-e89b-12d3-a456-426614174000"
HEX = "0123456789abcdef" * 2
KEY = "sk-" + "ant-api03-abcdef"


@pytest.mark.parametrize(
    ("text", "pattern"),
    [
        (f"opened {WIN_HOME}", "windows_home_path"),
        (f"opened {WIN_HOME_ESCAPED}", "windows_home_path"),
        ("opened c:/users/x", "windows_home_path"),
        ("cwd /home/dev/project", "unix_home_path"),
        ("cwd /Users/dev/project", "macos_home_path"),
        ("cache in AppData", "appdata"),
        ("mail someone@example.org please", "email"),
        (f"token {KEY}", "key_prefix"),
        (f"id {UUID}", "uuid"),
        (f"digest {HEX}", "hex_run"),
        (f"digest {HEX}{HEX}", "hex_run"),
    ],
)
def test_each_pattern_is_found_with_its_line(text: str, pattern: str) -> None:
    findings = scan_text("first line is clean\n" + text, machine_names=NO_NAMES)
    assert pattern in _patterns(findings)
    hit = next(f for f in findings if f.pattern == pattern)
    assert hit.line == 2
    assert 0 < len(hit.snippet) <= 60


def test_clean_text_has_no_findings() -> None:
    text = "Pickup rate by region in 2026.\nFour sites, 12 lockers, 31 parcels.\n"
    assert scan_text(text, machine_names=NO_NAMES) == []


def test_short_hex_and_version_numbers_are_not_flagged() -> None:
    text = "commit d647b87, version 0.1.0, duckdb 2.0.1, id 8f3a9c"
    assert scan_text(text, machine_names=NO_NAMES) == []


def test_planted_leaks_in_a_json_fixture_are_all_found(tmp_path: Path) -> None:
    fixture = tmp_path / "trace.json"
    fixture.write_text(
        json.dumps(
            {
                "steps": [
                    {"note": f"read {WIN_HOME}\\notes.txt"},
                    {"note": "write to someone@example.org"},
                    {"note": f"session {UUID}"},
                    {"note": f"key {KEY}"},
                ],
                "prompt_hash": HEX,
            }
        ),
        encoding="utf-8",
    )
    found = _patterns(scan_json_file(fixture, machine_names=NO_NAMES))
    assert {"windows_home_path", "email", "uuid", "key_prefix"} <= found
    assert "hex_run" not in found  # prompt_hash is allowed


def test_decoded_strings_catch_escapes_the_raw_scan_cannot_see(tmp_path: Path) -> None:
    path = tmp_path / "t.json"
    # "C:\u005cUsers" decodes to C:\Users but the raw text never contains that spelling.
    path.write_text('{"note": "C:\\u005cUsers\\u005cx"}', encoding="utf-8")
    findings = scan_json_file(path, machine_names=NO_NAMES)
    assert "windows_home_path" in _patterns(findings)
    assert findings[0].json_path == "note" and findings[0].line == 0


@pytest.mark.parametrize("key", sorted(ALLOWED_HASH_KEYS))
def test_named_hash_keys_may_hold_hex_and_uuid_values(key: str, tmp_path: Path) -> None:
    path = tmp_path / "ok.json"
    path.write_text(json.dumps({"meta": {key: HEX, "other_" + key: UUID}}), encoding="utf-8")
    findings = scan_json_file(path, machine_names=NO_NAMES)
    # The allowed key passes, the look-alike key does not.
    assert _patterns(findings) == {"uuid"}
    assert all(f.json_path == f"meta.other_{key}" or f.line > 0 for f in findings)
    pretty = tmp_path / "pretty.json"
    pretty.write_text(json.dumps({key: HEX, "digest_list": [UUID]}, indent=2), encoding="utf-8")
    assert _patterns(scan_json_file(pretty, machine_names=NO_NAMES)) == {"uuid"}


def test_allowed_key_does_not_excuse_other_patterns() -> None:
    text = json.dumps({"digest": "someone@example.org"})
    assert _patterns(scan_text(text, machine_names=NO_NAMES)) == {"email"}


def test_allow_keys_is_a_parameter() -> None:
    text = json.dumps({"my_hash": HEX})
    assert _patterns(scan_text(text, machine_names=NO_NAMES)) == {"hex_run"}
    assert scan_text(text, allow_keys={"my_hash"}, machine_names=NO_NAMES) == []
    assert _patterns(
        scan_text(json.dumps({"digest": HEX}), allow_keys=set(), machine_names=NO_NAMES)
    ) == {"hex_run"}


def test_clean_json_file_passes(tmp_path: Path) -> None:
    path = tmp_path / "clean.json"
    path.write_text(
        json.dumps(
            {
                "model": "claude-opus-5-6",
                "date": "2026-12-01",
                "prompt_hash": HEX,
                "steps": [{"note": "Look up pickup rate.", "tool": "run_metric"}],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    assert scan_file(path, machine_names=NO_NAMES) == []


def test_invalid_json_is_reported(tmp_path: Path) -> None:
    path = tmp_path / "broken.json"
    path.write_text("{not json", encoding="utf-8")
    assert _patterns(scan_json_file(path, machine_names=NO_NAMES)) == {"invalid_json"}


def test_scan_file_handles_jsonl_and_text(tmp_path: Path) -> None:
    path = tmp_path / "log.jsonl"
    path.write_text('{"a": 1}\n{"note": "mail someone@example.org"}\n', encoding="utf-8")
    findings = scan_file(path, machine_names=NO_NAMES)
    assert [(f.pattern, f.line, f.path) for f in findings] == [("email", 2, "log.jsonl")]


# ----- the current machine -------------------------------------------------------------------


def test_machine_user_name_from_the_environment_is_flagged(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    name = "quillfeather"
    home = tmp_path / name
    for var in ("USERNAME", "USER", "LOGNAME"):
        monkeypatch.setenv(var, name)
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(getpass, "getuser", lambda: name)
    assert machine_identifiers() == {name}

    findings = scan_text(f"The user {name.title()} opened a file.")
    assert _patterns(findings) == {"machine_user_name"}
    assert findings[0].snippet == "<redacted>"  # the name is not echoed into logs
    assert scan_text("nothing about quillfeathers here, nor myquillfeather") == []

    path = tmp_path / "t.json"
    path.write_text(json.dumps({"note": f"hello {name}"}), encoding="utf-8")
    assert _patterns(scan_json_file(path)) == {"machine_user_name"}


def test_home_directory_name_is_flagged_even_when_it_differs_from_the_user_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for var in ("USERNAME", "USER", "LOGNAME"):
        monkeypatch.setenv(var, "accountname")
    monkeypatch.setattr(getpass, "getuser", lambda: "accountname")
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "homefolder"))
    monkeypatch.setenv("HOME", str(tmp_path / "homefolder"))
    assert {"accountname", "homefolder"} <= machine_identifiers()
    assert _patterns(scan_text("see homefolder notes")) == {"machine_user_name"}


def test_generic_and_short_names_are_not_used(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("USERNAME", "USER", "LOGNAME"):
        monkeypatch.setenv(var, "runner")
    monkeypatch.setenv("USERPROFILE", "/home/ab")
    monkeypatch.setenv("HOME", "/home/ab")
    monkeypatch.setattr(getpass, "getuser", lambda: "runner")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: cls("/home/root")))
    assert machine_identifiers() == frozenset()
    assert scan_text("the test runner ran") == []


def test_real_machine_identifiers_are_flagged_without_being_stored() -> None:
    names = machine_identifiers()
    if not names:
        pytest.skip("this environment has no user name specific enough to scan for")
    name = sorted(names)[0]
    assert _patterns(scan_text(f"leaked: {name}")) == {"machine_user_name"}
    assert name not in Path(scrub.__file__).read_text(encoding="utf-8").lower()
    assert name not in Path(__file__).read_text(encoding="utf-8").lower()
