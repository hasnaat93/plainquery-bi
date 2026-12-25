"""Read recorded agent runs (recordings/run-*.json) as Trace objects.

Used by the hosted API (GET /api/runs, GET /api/runs/{id}, POST /api/runs/{id}/replay). The
directory is `recordings/` in the repo, overridable with the environment variable
PLAINQUERY_RECORDINGS_DIR or the `directory` parameter (tests build their own).

Rules:
  * A missing directory is an empty list, not an error.
  * Ids come from `header.run_id`. An id is never turned into a file path, so a request for
    `../x` can only miss.
  * A file that cannot be read or parsed is skipped in the list and logged by file name only.
    Asking for a recording whose file is broken raises RecordingError (a PlainqueryError with a
    fixed message), never the raw OS or pydantic error.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from pydantic import ValidationError

from plainquery import config
from plainquery.agent.trace import Trace
from plainquery.errors import PlainqueryError

log = logging.getLogger("plainquery.recordings")

ENV_DIR = "PLAINQUERY_RECORDINGS_DIR"
_MAX_BYTES = 2_000_000  # a recording is a few hundred KB at most; refuse anything absurd


class RecordingError(PlainqueryError):
    """A recording file exists but cannot be read as a Trace."""

    code = "recording_unreadable"


def recordings_dir(directory: Path | None = None) -> Path:
    if directory is not None:
        return Path(directory)
    override = os.environ.get(ENV_DIR, "").strip()
    return Path(override) if override else config.RECORDINGS_DIR


def _files(directory: Path) -> list[Path]:
    try:
        if not directory.is_dir():
            return []
        return sorted(p for p in directory.glob("run-*.json") if p.is_file())
    except OSError:
        log.warning("recordings directory could not be listed")
        return []


def _read(path: Path) -> Trace:
    try:
        if path.stat().st_size > _MAX_BYTES:
            raise RecordingError("The recording is too large to read.")
        return Trace.model_validate_json(path.read_text(encoding="utf-8"))
    except RecordingError:
        raise
    except (OSError, UnicodeDecodeError, ValidationError, ValueError):
        raise RecordingError("The recording could not be read.") from None


def list_recordings(directory: Path | None = None) -> list[Trace]:
    """Every readable recording, sorted by file name; a repeated run_id keeps the first file."""
    seen: set[str] = set()
    found: list[Trace] = []
    for path in _files(recordings_dir(directory)):
        try:
            trace = _read(path)
        except RecordingError:
            log.warning("skipping unreadable recording %s", path.name)
            continue
        rid = trace.header.run_id
        if rid in seen:
            log.warning("skipping %s: run id %r is already loaded", path.name, rid)
            continue
        seen.add(rid)
        found.append(trace)
    return found


def load_recording(run_id: str, directory: Path | None = None) -> Trace | None:
    """The recording whose header.run_id is `run_id`, or None when there is none.

    Raises RecordingError when no readable recording matches but a file named `run-<id>.json`
    exists and is broken (so the client sees "unreadable", not "unknown"). The id is only compared
    with names and headers of files the directory listing returned."""
    broken = False
    for path in _files(recordings_dir(directory)):
        try:
            trace = _read(path)
        except RecordingError:
            broken = broken or path.name == f"run-{run_id}.json"
            continue
        if trace.header.run_id == run_id:
            return trace
    if broken:
        raise RecordingError("The recording could not be read.")
    return None
