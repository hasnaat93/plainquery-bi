"""Shared helpers for the engine tests."""

from __future__ import annotations

import shutil
import threading
import time
from pathlib import Path

from plainquery.config import Profile
from plainquery.engine import Database, ResultSet

# 10^12 row pairs: never finishes inside a test, so only an interrupt can end it.
SLOW_SQL = (
    "SELECT sum(hash(a.i * 1000003 + b.i)) "
    "FROM range(1000000) AS a(i) CROSS JOIN range(1000000) AS b(i)"
)

# Takes a fraction of a second and returns a known value, so it can straddle another query's end.
MEDIUM_SQL = "SELECT count(*) FROM range(3000000) AS r(i) WHERE hash(i) % 2 = 0 OR hash(i) % 2 = 1"
MEDIUM_EXPECTED = 3000000

RECURSIVE_SQL = (
    "WITH RECURSIVE c(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM c) SELECT max(n) FROM c"
)

# Collecting 200 million values into one list needs far more than a 64 MB cap.
MEMORY_HOG_SQL = "SELECT list(i) FROM range(200000000) AS r(i)"


def short_profile(timeout_s: float, max_rows: int = 100) -> Profile:
    return Profile("test", max_rows=max_rows, timeout_s=timeout_s)


def copy_db(source: Path, directory: Path, name: str = "copy.duckdb") -> Path:
    """Copy a fixture database so a test owns its file (and its own DuckDB instance)."""
    target = directory / name
    shutil.copyfile(source, target)
    return target


def run_bounded(
    db: Database, sql: str, profile: Profile, *, wall_limit_s: float
) -> tuple[ResultSet | BaseException, float]:
    """Run `db.run` in a daemon thread and fail (not hang) if it outlives `wall_limit_s`.

    Returns the result or the exception it raised, and the elapsed seconds. If the engine's
    interrupt were broken, a runaway query would otherwise freeze the whole test run.
    """
    box: list[ResultSet | BaseException] = []

    def target() -> None:
        try:
            box.append(db.run(sql, profile))
        except BaseException as exc:
            box.append(exc)

    started = time.perf_counter()
    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join(wall_limit_s)
    elapsed = time.perf_counter() - started
    if thread.is_alive():
        raise AssertionError(f"query still running after {wall_limit_s} s: the interrupt failed")
    return box[0], elapsed
