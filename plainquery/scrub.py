"""Scanner for text that must not leave the machine: recordings, eval results, docs.

Pure functions, no state. `scan_text`, `scan_json_file` and `scan_file` return a list of
`Finding`. An empty list means clean. The tests for recordings and eval results (AC17) call these.

Static patterns: Windows and Unix home paths, AppData, email addresses, key prefixes, uuids and
long hex runs. Dynamic checks: the current machine's user name and home directory name, read from
the environment when the scan runs. They are never written to a file in the repo, and a finding for
them does not print the name.

Hashes are legitimate in traces. Values of the keys in `ALLOWED_HASH_KEYS` may be uuid-like or long
hex strings; every other pattern still applies to them.
"""

from __future__ import annotations

import contextlib
import getpass
import json
import os
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

ALLOWED_HASH_KEYS: frozenset[str] = frozenset(
    {
        "prompt_hash",
        "digest",
        "sha256",
        "result_digest",
        "definition_hash",
        "statement_hash",
    }
)

# Patterns that a hash value is allowed to trigger when it sits under an allowed key.
_HASH_LIKE = frozenset({"hex_run", "uuid"})

_SNIPPET_CHARS = 60
# User names that say nothing about a person and would flag ordinary words.
_GENERIC_NAMES = frozenset(
    {"runner", "root", "user", "users", "admin", "ubuntu", "vsts", "default", "public", "home"}
)
_MIN_NAME_CHARS = 4

_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    # C:\Users, C:/Users and the JSON-escaped C:\\Users.
    ("windows_home_path", re.compile(r"[A-Za-z]:(?:\\{1,4}|/)Users\b", re.IGNORECASE)),
    ("unix_home_path", re.compile(r"/home/")),
    ("macos_home_path", re.compile(r"/Users/")),
    ("appdata", re.compile(r"AppData", re.IGNORECASE)),
    ("email", re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)+")),
    ("key_prefix", re.compile(r"sk-ant")),
    (
        "uuid",
        re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"),
    ),
    ("hex_run", re.compile(r"[0-9a-fA-F]{32,}")),
    ("github_token", re.compile(r"gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,}")),
    ("aws_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("jwt", re.compile(r"eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]*")),
    ("bearer_token", re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{16,}")),
    (
        # key = value for the usual secret names. `tokens` and `max_tokens` are counters: the name
        # must stand alone, so they do not match.
        "secret_assignment",
        re.compile(
            r"(?<![A-Za-z0-9_])(?:api[_-]?key|secret|password|passwd|access[_-]?token|"
            r"auth[_-]?token|session[_-]?id|token)(?![A-Za-z0-9])[\"']?\s*[:=]\s*[\"']?"
            r"[A-Za-z0-9._~+/-]{4,}",
            re.IGNORECASE,
        ),
    ),
)

_KEY_VALUE_RE = re.compile(r'"([^"\\]+)"\s*:\s*"((?:[^"\\]|\\.)*)"')


@dataclass(frozen=True)
class Finding:
    """One thing the scanner does not want to see. `line` is 1-based; 0 means "not in the raw text"."""

    pattern: str
    snippet: str
    line: int
    path: str | None = None
    json_path: str | None = None

    def __str__(self) -> str:
        where = f"{self.path}:" if self.path else ""
        extra = f" ({self.json_path})" if self.json_path else ""
        return f"{where}{self.line}: {self.pattern}: {self.snippet!r}{extra}"


def machine_identifiers() -> frozenset[str]:
    """The current machine's user name and home directory name, lower-cased.

    Read from the environment on every call. Names that are too short or too generic to mean
    anything (for example "runner" on a CI box) are left out so they do not flag ordinary words.
    """
    raw: set[str] = set()
    with contextlib.suppress(Exception):  # no passwd entry and no env: nothing to add
        raw.add(getpass.getuser())
    for var in ("USERNAME", "USER", "LOGNAME"):
        raw.add(os.environ.get(var, ""))
    for var in ("USERPROFILE", "HOME"):
        value = os.environ.get(var, "").strip()
        if value:
            raw.add(Path(value).name)
    with contextlib.suppress(RuntimeError):  # home directory cannot be determined
        raw.add(Path.home().name)
    names = {n.strip().lower() for n in raw}
    return frozenset(n for n in names if len(n) >= _MIN_NAME_CHARS and n not in _GENERIC_NAMES)


def _snippet(line: str, start: int, end: int) -> str:
    left = max(0, start - 15)
    text = line[left : min(len(line), max(end, left + _SNIPPET_CHARS))]
    return text[:_SNIPPET_CHARS]


def _allowed_spans(line: str, allow_keys: frozenset[str]) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    if not allow_keys:
        return spans
    for m in _KEY_VALUE_RE.finditer(line):
        if m.group(1) in allow_keys:
            spans.append(m.span(2))
    return spans


def _name_patterns(names: Iterable[str]) -> list[tuple[str, re.Pattern[str]]]:
    return [
        (
            "machine_user_name",
            re.compile(rf"(?<![A-Za-z0-9]){re.escape(n)}(?![A-Za-z0-9])", re.IGNORECASE),
        )
        for n in sorted(names)
    ]


def scan_text(
    text: str,
    *,
    allow_keys: frozenset[str] | set[str] = ALLOWED_HASH_KEYS,
    machine_names: Iterable[str] | None = None,
) -> list[Finding]:
    """Scan raw text line by line. `machine_names=None` reads the current machine's identifiers."""
    keys = frozenset(allow_keys)
    names = (
        machine_identifiers()
        if machine_names is None
        else frozenset(n.strip().lower() for n in machine_names if n.strip())
    )
    dynamic = _name_patterns(names)
    findings: list[Finding] = []
    for number, line in enumerate(text.splitlines(), start=1):
        spans = _allowed_spans(line, keys)
        for name, pattern in _PATTERNS:
            for m in pattern.finditer(line):
                if name in _HASH_LIKE and any(a <= m.start() and m.end() <= b for a, b in spans):
                    continue
                findings.append(Finding(name, _snippet(line, m.start(), m.end()), number))
        for name, pattern in dynamic:
            if pattern.search(line):
                findings.append(Finding(name, "<redacted>", number))
    return findings


def _walk_strings(
    node: Any, trail: str, allow_keys: frozenset[str]
) -> Iterator[tuple[str, str, bool]]:
    """Yield (json_path, string, is_allowed_hash_value) for every key and string in a JSON value."""
    if isinstance(node, dict):
        for key, value in node.items():
            sub = f"{trail}.{key}" if trail else str(key)
            yield sub, str(key), False
            if isinstance(value, str):
                yield sub, value, key in allow_keys
            else:
                yield from _walk_strings(value, sub, allow_keys)
    elif isinstance(node, list):
        for i, value in enumerate(node):
            sub = f"{trail}[{i}]"
            if isinstance(value, str):
                yield sub, value, False
            else:
                yield from _walk_strings(value, sub, allow_keys)
    elif isinstance(node, str):
        yield trail, node, False


def scan_json_file(
    path: Path | str,
    *,
    allow_keys: frozenset[str] | set[str] = ALLOWED_HASH_KEYS,
    machine_names: Iterable[str] | None = None,
) -> list[Finding]:
    """Scan a JSON file twice: as raw text, and as decoded strings (so an escaped path is caught
    whatever the escaping). Decoded hits that the raw scan already reported are not repeated."""
    file = Path(path)
    text = file.read_text(encoding="utf-8")
    label = file.name
    findings = [
        replace(f, path=label)
        for f in scan_text(text, allow_keys=allow_keys, machine_names=machine_names)
    ]
    try:
        data = json.loads(text)
    except ValueError:
        findings.append(Finding("invalid_json", "file does not parse as JSON", 0, path=label))
        return findings
    keys = frozenset(allow_keys)
    seen = {(f.pattern, f.snippet) for f in findings}
    for json_path, value, allowed in _walk_strings(data, "", keys):
        for f in scan_text(value, allow_keys=frozenset(), machine_names=machine_names):
            if allowed and f.pattern in _HASH_LIKE:
                continue
            if (f.pattern, f.snippet) in seen:
                continue
            seen.add((f.pattern, f.snippet))
            findings.append(replace(f, line=0, path=label, json_path=json_path))
    return findings


def scan_file(
    path: Path | str,
    *,
    allow_keys: frozenset[str] | set[str] = ALLOWED_HASH_KEYS,
    machine_names: Iterable[str] | None = None,
) -> list[Finding]:
    """Scan one file: `.json` through `scan_json_file`, anything else (including `.jsonl`) as text."""
    file = Path(path)
    if file.suffix.lower() == ".json":
        return scan_json_file(file, allow_keys=allow_keys, machine_names=machine_names)
    text = file.read_text(encoding="utf-8", errors="replace")
    return [
        replace(f, path=file.name)
        for f in scan_text(text, allow_keys=allow_keys, machine_names=machine_names)
    ]


def scan_paths(paths: Iterable[Path | str]) -> list[Finding]:
    """Scan many files; findings carry the file name."""
    out: list[Finding] = []
    for p in paths:
        out.extend(scan_file(p))
    return out


__all__ = [
    "ALLOWED_HASH_KEYS",
    "Finding",
    "machine_identifiers",
    "scan_file",
    "scan_json_file",
    "scan_paths",
    "scan_text",
]
