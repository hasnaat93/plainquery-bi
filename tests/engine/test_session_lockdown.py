"""AC9: the executed text is the guard's re-rendered SQL, and the session is locked down."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from pathlib import Path

import duckdb
import pytest

from plainquery import engine
from plainquery.config import LIVE
from plainquery.engine import Database, execute_guarded
from plainquery.errors import DatabaseError, GuardRejected, TimestamptzResult
from plainquery.guard.reasons import GuardResult, Reason, ReasonCode
from tests.engine.helpers import copy_db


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


def _snapshot(directory: Path) -> dict[str, str]:
    return {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(directory.iterdir())
        if p.is_file()
    }


# (sql, exception class DuckDB raises on the locked session)
FORBIDDEN: list[tuple[str, type[Exception]]] = [
    ("SELECT * FROM read_csv('x.csv')", duckdb.PermissionException),
    ("SELECT * FROM read_parquet('x.parquet')", duckdb.PermissionException),
    ("SELECT * FROM read_json('x.json')", duckdb.PermissionException),
    ("SELECT * FROM read_text('x.txt')", duckdb.PermissionException),
    ("SELECT * FROM glob('*')", duckdb.PermissionException),
    ("SELECT * FROM 'x.csv'", duckdb.PermissionException),
    ("ATTACH 'other.db' AS other", duckdb.PermissionException),
    ("INSTALL httpfs", duckdb.PermissionException),
    ("LOAD httpfs", duckdb.PermissionException),
    ("COPY carriers TO 'out.csv'", duckdb.PermissionException),
    ("EXPORT DATABASE 'out_dir'", duckdb.PermissionException),
    ("SET memory_limit='4GB'", duckdb.InvalidInputException),
    ("SET threads=16", duckdb.InvalidInputException),
    ("SET TimeZone='Asia/Tokyo'", duckdb.InvalidInputException),
    ("SET enable_external_access=true", duckdb.InvalidInputException),
    ("SET lock_configuration=false", duckdb.InvalidInputException),
    ("PRAGMA threads=16", duckdb.InvalidInputException),
    ("PRAGMA memory_limit='4GB'", duckdb.InvalidInputException),
    ("INSERT INTO carriers VALUES (99, 'Evil', 'standard')", duckdb.InvalidInputException),
    ("UPDATE carriers SET carrier_name = 'x'", duckdb.InvalidInputException),
    ("DELETE FROM carriers", duckdb.InvalidInputException),
    ("CREATE TABLE extra (a INTEGER)", duckdb.InvalidInputException),
    ("CREATE VIEW v AS SELECT 1", duckdb.InvalidInputException),
    ("ALTER TABLE carriers ADD COLUMN z INTEGER", duckdb.InvalidInputException),
    ("DROP TABLE carriers", duckdb.InvalidInputException),
]


@pytest.mark.parametrize(("sql", "expected"), FORBIDDEN, ids=[s for s, _ in FORBIDDEN])
def test_ac9_locked_session_refuses_raw_statement(
    db: Database, sql: str, expected: type[Exception]
) -> None:
    """The guard is bypassed on purpose: the session itself must say no."""
    cur = db._base.cursor()
    try:
        with pytest.raises(expected):
            cur.execute(sql)
    finally:
        cur.close()


def test_ac9_forbidden_statements_leave_the_file_and_folder_untouched(
    db: Database, db_file: Path
) -> None:
    before = _snapshot(db_file.parent)
    cur = db._base.cursor()
    for sql, _ in FORBIDDEN:
        with pytest.raises(duckdb.Error):
            cur.execute(sql)
    cur.close()
    db.close()
    assert _snapshot(db_file.parent) == before


@pytest.mark.parametrize("sql", [s for s, _ in FORBIDDEN])
def test_ac9_run_maps_every_refusal_to_a_clean_database_error(db: Database, sql: str) -> None:
    with pytest.raises(DatabaseError) as info:
        db.run(sql, LIVE)
    message = info.value.message
    assert "\n" not in message
    assert "Traceback" not in message
    assert "\\" not in message and ":/" not in message
    assert "/tmp" not in message
    assert db_error_has_no_path(message)


def db_error_has_no_path(message: str) -> bool:
    return not any(token in message for token in ("\\Users", "/Users", "/home/", "AppData"))


def test_ac9_session_time_zone_is_utc_on_every_cursor(db: Database) -> None:
    # The machine's own zone is whatever it is; a cursor must still see UTC.
    rs = db.run("SELECT current_setting('TimeZone') AS tz", LIVE)
    assert rs.rows == [["UTC"]]
    rs = db.run("SELECT CAST(TIMESTAMPTZ '2026-07-01 23:30:00+00' AS VARCHAR) AS s", LIVE)
    assert rs.rows == [["2026-07-01 23:30:00+00"]]
    rs = db.run("SELECT CAST(TIMESTAMPTZ '2026-07-01 23:30:00+00' AS DATE) AS d", LIVE)
    assert rs.rows == [["2026-07-01"]]


def test_ac9_session_reports_external_access_off_and_config_locked(db: Database) -> None:
    rs = db.run(
        "SELECT current_setting('enable_external_access') AS e, "
        "current_setting('lock_configuration') AS l",
        LIVE,
    )
    assert rs.rows == [[False, True]]


def test_ac9_file_is_read_only_for_writes_through_run(db: Database, db_file: Path) -> None:
    before = _snapshot(db_file.parent)
    with pytest.raises(DatabaseError):
        db.run("INSERT INTO carriers VALUES (98, 'Evil', 'standard')", LIVE)
    db.close()
    assert _snapshot(db_file.parent) == before


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT now() AS t",
        "SELECT TIMESTAMPTZ '2026-01-01 00:00:00+00' AS t",
        "SELECT [now()] AS t",
        "SELECT TIMETZ '01:02:03+00' AS t",
    ],
)
def test_ac9_timestamptz_result_column_is_refused(db: Database, sql: str) -> None:
    with pytest.raises(TimestamptzResult) as info:
        db.run(sql, LIVE)
    assert info.value.code == "timestamptz_result"
    assert info.value.detail["hint"] == "cast to a timestamp or date"
    assert info.value.detail["column"] == "t"


def test_ac9_cast_timestamptz_is_accepted(db: Database) -> None:
    rs = db.run(
        "SELECT CAST(now() AS TIMESTAMP) IS NOT NULL AS ok, CAST(now() AS DATE) IS NOT NULL", LIVE
    )
    assert rs.rows[0][0] is True


def _guard_result(sql: str) -> GuardResult:
    return GuardResult(ok=True, normalized_sql=sql, statement_hash="abc123")


def test_ac9_executed_text_is_the_guards_normalized_sql(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    submitted = "SELECT 1 AS one"
    normalized = "SELECT 2 AS two"
    monkeypatch.setattr(engine, "check_sql", lambda sql, profile, policy: _guard_result(normalized))
    out = execute_guarded(submitted, LIVE, db=db)
    assert [c.name for c in out.result.columns] == ["two"]
    assert out.result.rows == [[2]]
    assert out.guard.normalized_sql == normalized
    assert out.profile == "live"


def test_ac9_execute_guarded_passes_submitted_text_and_profile_to_the_guard(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[str, str]] = []

    def fake(sql: str, profile: object, policy: object) -> GuardResult:
        seen.append((sql, getattr(profile, "name", "")))
        return _guard_result("SELECT 7 AS n")

    monkeypatch.setattr(engine, "check_sql", fake)
    execute_guarded("select   whatever", LIVE, db=db)
    assert seen == [("select   whatever", "live")]


def test_ac9_a_rejected_statement_never_reaches_the_database(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    rejected = GuardResult(
        ok=False,
        reasons=[Reason(code=ReasonCode.STATEMENT_NOT_ALLOWED, message="no")],
    )
    monkeypatch.setattr(engine, "check_sql", lambda sql, profile, policy: rejected)

    def boom(*args: object, **kwargs: object) -> None:
        raise AssertionError("run must not be called for a rejected statement")

    monkeypatch.setattr(db, "run", boom)
    with pytest.raises(GuardRejected) as info:
        execute_guarded("DROP TABLE carriers", LIVE, db=db)
    assert info.value.detail["reasons"][0]["code"] == "statement_not_allowed"
    json.dumps(info.value.to_dict())


def test_ac9_ok_result_without_normalized_sql_is_rejected(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        engine, "check_sql", lambda sql, profile, policy: GuardResult(ok=True, normalized_sql=None)
    )
    with pytest.raises(GuardRejected):
        execute_guarded("SELECT 1", LIVE, db=db)
