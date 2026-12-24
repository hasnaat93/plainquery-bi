"""AC10: timeouts are enforced per request, memory is capped, and one request never stops another.

Every test here bypasses the guard on purpose and calls `Database.run`, so the engine alone has to
hold the line. Slow queries are built from range(), never from the full dataset.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from plainquery.config import TIMEOUT_GRACE_S
from plainquery.engine import Database
from plainquery.errors import DatabaseError, QueryMemoryExceeded, QueryTimeout
from tests.engine.helpers import (
    MEDIUM_EXPECTED,
    MEDIUM_SQL,
    MEMORY_HOG_SQL,
    RECURSIVE_SQL,
    SLOW_SQL,
    copy_db,
    run_bounded,
    short_profile,
)


@pytest.fixture
def db_file(tiny_db_path: Path, tmp_path: Path) -> Path:
    return copy_db(tiny_db_path, tmp_path)


@pytest.fixture
def db(db_file: Path) -> Iterator[Database]:
    database = Database(db_file)
    try:
        yield database
    finally:
        database.close()


@pytest.mark.parametrize("timeout_s", [0.5, 1.0])
def test_ac10_long_cross_join_is_interrupted_within_timeout_plus_grace(
    db: Database, timeout_s: float
) -> None:
    outcome, elapsed = run_bounded(
        db, SLOW_SQL, short_profile(timeout_s), wall_limit_s=timeout_s + 5
    )
    assert isinstance(outcome, QueryTimeout)
    info = outcome
    assert elapsed <= timeout_s + TIMEOUT_GRACE_S, f"took {elapsed:.3f} s for a {timeout_s} s limit"
    assert elapsed >= timeout_s - 0.05  # it really ran until the timer, it did not fail early
    assert info.code == "timeout"
    assert info.message == f"Stopped at {timeout_s:g} s"


def test_ac10_unbounded_recursive_cte_stops_at_the_timer(db: Database) -> None:
    outcome, elapsed = run_bounded(db, RECURSIVE_SQL, short_profile(0.6), wall_limit_s=5)
    assert isinstance(outcome, QueryTimeout)
    assert elapsed <= 0.6 + TIMEOUT_GRACE_S


def test_ac10_database_is_usable_after_a_timeout(db: Database) -> None:
    outcome, _ = run_bounded(db, SLOW_SQL, short_profile(0.4), wall_limit_s=5)
    assert isinstance(outcome, QueryTimeout)
    assert db.run("SELECT 41 + 1 AS answer", short_profile(2.0)).rows == [[42]]


def test_ac10_interrupt_never_touches_a_concurrent_fast_query(db: Database) -> None:
    """A slow query times out in one thread while a second thread runs queries back to back.

    If the engine interrupted the shared connection instead of the slow query's own cursor,
    one of the second thread's queries would fail.
    """
    slow_outcome: list[BaseException | None] = []
    slow_window: list[tuple[float, float]] = []
    fast_windows: list[tuple[float, float]] = []
    fast_errors: list[BaseException] = []
    fast_values: list[object] = []
    slow_started = threading.Event()
    slow_done = threading.Event()

    def slow() -> None:
        t0 = time.perf_counter()
        slow_started.set()
        try:
            db.run(SLOW_SQL, short_profile(1.0))
            slow_outcome.append(None)
        except BaseException as exc:
            slow_outcome.append(exc)
        finally:
            slow_window.append((t0, time.perf_counter()))
            slow_done.set()

    def fast() -> None:
        slow_started.wait(5)
        # Keep going until the slow query has been interrupted, plus a little after.
        while not slow_done.is_set():
            t0 = time.perf_counter()
            try:
                rs = db.run(MEDIUM_SQL, short_profile(10.0))
                fast_values.append(rs.rows[0][0])
            except BaseException as exc:
                fast_errors.append(exc)
            fast_windows.append((t0, time.perf_counter()))

    slow_thread = threading.Thread(target=slow, daemon=True)
    fast_thread = threading.Thread(target=fast, daemon=True)
    fast_thread.start()
    slow_thread.start()
    slow_thread.join(15)
    fast_thread.join(15)
    assert not slow_thread.is_alive() and not fast_thread.is_alive()

    assert len(slow_outcome) == 1, "slow query never finished"
    assert isinstance(slow_outcome[0], QueryTimeout)
    assert fast_errors == []
    assert len(fast_values) >= 2
    assert set(fast_values) == {MEDIUM_EXPECTED}
    # At least one fast query was still in flight when the slow one was cut off.
    slow_end = slow_window[0][1]
    assert any(start <= slow_end - 0.01 and end >= slow_end - 0.01 for start, end in fast_windows)


def test_ac10_memory_cap_raises_a_typed_error(db_file: Path, tmp_path: Path) -> None:
    capped = copy_db(db_file, tmp_path, "capped.duckdb")
    database = Database(capped, memory_limit="64MB")
    try:
        outcome, elapsed = run_bounded(
            database, MEMORY_HOG_SQL, short_profile(30.0), wall_limit_s=25
        )
        assert isinstance(outcome, QueryMemoryExceeded)
        assert elapsed < 10  # failed on memory, not on the 30 s timer
        assert outcome.code == "memory_limit"
        assert "64MB" in outcome.message
        # The session survives an out-of-memory query.
        assert database.run("SELECT 1 AS one", short_profile(2.0)).rows == [[1]]
    finally:
        database.close()


def test_ac10_slot_limit_turns_extra_queries_away_instead_of_queueing_forever(
    db: Database,
) -> None:
    results: list[BaseException | None] = []

    def hold() -> None:
        try:
            db.run(SLOW_SQL, short_profile(2.0))
            results.append(None)
        except BaseException as exc:
            results.append(exc)

    threads = [threading.Thread(target=hold, daemon=True) for _ in range(3)]
    for t in threads:
        t.start()
    deadline = time.perf_counter() + 5
    while db._slots._value > 0 and time.perf_counter() < deadline:
        time.sleep(0.01)
    assert db._slots._value == 0, "the three slow queries should hold every slot"

    started = time.perf_counter()
    with pytest.raises(QueryTimeout) as info:
        db.run("SELECT 1", short_profile(0.3))
    waited = time.perf_counter() - started
    assert info.value.code == "busy"
    assert 0.25 <= waited <= 0.3 + TIMEOUT_GRACE_S

    for t in threads:
        t.join(10)
    assert all(isinstance(r, QueryTimeout) for r in results) and len(results) == 3
    assert db.run("SELECT 2 AS two", short_profile(2.0)).rows == [[2]]


def test_ac10_closed_database_refuses_to_run(db_file: Path, tmp_path: Path) -> None:
    database = Database(copy_db(db_file, tmp_path, "closed.duckdb"))
    database.close()
    database.close()  # closing twice is fine
    with pytest.raises(DatabaseError):
        database.run("SELECT 1", short_profile(1.0))
