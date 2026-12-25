"""Result conversion, truncation, error messages and the read-only file system fallback."""

from __future__ import annotations

import json
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import duckdb
import pytest

from plainquery import config
from plainquery.config import LIVE, Profile
from plainquery.engine import (
    Database,
    get_database,
    reset_database_cache,
    sanitise_message,
    to_json_value,
)
from plainquery.errors import DatabaseError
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


def test_values_become_json_safe_scalars(db: Database) -> None:
    rs = db.run(
        "SELECT DATE '2026-01-02' AS d, TIMESTAMP '2026-01-02 03:04:05' AS ts, "
        "CAST(1.50 AS DECIMAL(5,2)) AS dec, 5 AS i, true AS b, NULL AS n, 'x' AS s, "
        "CAST(1.5 AS DOUBLE) AS f, INTERVAL 1 DAY AS iv, [1, 2] AS l, {'a': 1} AS st, "
        "TIME '01:02:03' AS t, CAST(170141183460469231731687303715884105727 AS HUGEINT) AS h, "
        "CAST('nan' AS DOUBLE) AS nan",
        LIVE,
    )
    names = [c.name for c in rs.columns]
    row = dict(zip(names, rs.rows[0], strict=True))
    assert row["d"] == "2026-01-02"
    assert row["ts"] == "2026-01-02T03:04:05"
    assert row["dec"] == 1.5 and isinstance(row["dec"], float)
    assert row["i"] == 5 and type(row["i"]) is int
    assert row["b"] is True
    assert row["n"] is None
    assert row["s"] == "x"
    assert row["f"] == 1.5
    assert isinstance(row["iv"], str) and "1" in row["iv"]
    assert isinstance(row["l"], str) and isinstance(row["st"], str)
    assert row["t"] == "01:02:03"
    assert row["h"] == "170141183460469231731687303715884105727"  # beyond 2**53: a string
    assert row["nan"] is None
    json.dumps(rs.model_dump(mode="json"), allow_nan=False)


def test_column_types_are_duckdb_names(db: Database) -> None:
    rs = db.run("SELECT 1 AS a, 'x' AS b, DATE '2026-01-01' AS c, 1.5 AS d", LIVE)
    assert [(c.name, c.type) for c in rs.columns] == [
        ("a", "INTEGER"),
        ("b", "VARCHAR"),
        ("c", "DATE"),
        ("d", "DECIMAL(2,1)"),
    ]


def test_to_json_value_unit_cases() -> None:
    import datetime as dt
    import decimal

    assert to_json_value(None) is None
    assert to_json_value(True) is True
    assert to_json_value(3) == 3
    assert to_json_value(decimal.Decimal("2.25")) == 2.25
    assert to_json_value(dt.datetime(2026, 1, 2, 3, 4, 5)) == "2026-01-02T03:04:05"
    assert to_json_value(dt.date(2026, 1, 2)) == "2026-01-02"
    assert to_json_value(float("inf")) is None
    assert to_json_value(b"ab") == "b'ab'"
    assert to_json_value(dt.timedelta(days=1)) == "1 day, 0:00:00"


def test_truncation_fetches_one_extra_row_then_trims(db: Database) -> None:
    profile = Profile("t", max_rows=10, timeout_s=5.0)
    over = db.run("SELECT i FROM range(25) AS r(i) ORDER BY i", profile)
    assert over.row_count == 10 and len(over.rows) == 10 and over.truncated is True
    assert over.rows[0] == [0] and over.rows[-1] == [9]

    exact = db.run("SELECT i FROM range(10) AS r(i)", profile)
    assert exact.row_count == 10 and exact.truncated is False

    one_more = db.run("SELECT i FROM range(11) AS r(i)", profile)
    assert one_more.row_count == 10 and one_more.truncated is True

    under = db.run("SELECT i FROM range(3) AS r(i)", profile)
    assert under.row_count == 3 and under.truncated is False


def test_empty_result_keeps_its_columns(db: Database) -> None:
    rs = db.run("SELECT carrier_id, carrier_name FROM carriers WHERE carrier_id < 0", LIVE)
    assert rs.rows == [] and rs.row_count == 0 and rs.truncated is False
    assert [c.name for c in rs.columns] == ["carrier_id", "carrier_name"]


def test_elapsed_ms_is_measured(db: Database) -> None:
    assert db.run("SELECT 1", LIVE).elapsed_ms > 0


def test_params_are_bound_not_spliced(db: Database) -> None:
    rs = db.run("SELECT carrier_name FROM carriers WHERE carrier_id = ?", LIVE, [1])
    assert rs.rows == [["Carrier A"]]
    rs = db.run("SELECT ? AS s", LIVE, ["x'; DROP TABLE carriers; --"])
    assert rs.rows == [["x'; DROP TABLE carriers; --"]]
    assert db.run("SELECT count(*) FROM carriers", LIVE).rows == [[2]]


def test_scalar_returns_the_first_value(db: Database) -> None:
    assert db.scalar("SELECT count(*) FROM carriers") == 2
    assert db.scalar("SELECT carrier_name FROM carriers WHERE carrier_id < 0") is None


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT nope FROM carriers",
        "SELECT * FROM no_such_table",
        "SELEC 1",
        "SELECT 1 / 0::INT AS x WHERE (SELECT 1) = 'a'",
    ],
)
def test_database_errors_are_one_clean_line(db: Database, sql: str) -> None:
    with pytest.raises(DatabaseError) as info:
        db.run(sql, LIVE)
    message = info.value.message
    assert message and "\n" not in message
    assert "Traceback" not in message and "LINE 1" not in message
    assert "SELECT nope" not in message  # query text is not echoed back wholesale
    assert info.value.code == "database_error"
    assert "exception" in info.value.detail


def test_sanitise_message_removes_paths_and_extra_lines() -> None:
    win = RuntimeError('IO Error: Cannot open file "C:\\Users\\someone\\x\\a.duckdb": denied\nmore')
    assert sanitise_message(win) == 'IO Error: Cannot open file "<path>": denied'
    posix = RuntimeError("IO Error: Cannot open /var/task/data/a.duckdb for reading")
    assert sanitise_message(posix) == "IO Error: Cannot open <path> for reading"
    spaced = RuntimeError(
        'Permission Error: Cannot access directory "C:\\Users\\First Last\\.duckdb\\ext": disabled'
    )
    assert (
        sanitise_message(spaced) == 'Permission Error: Cannot access directory "<path>": disabled'
    )
    quoted_posix = RuntimeError("Cannot access file '/srv/my data/x.csv' now")
    assert sanitise_message(quoted_posix) == 'Cannot access file "<path>" now'
    drive_slash = RuntimeError("bad D:/work/a.db here")
    assert sanitise_message(drive_slash) == "bad <path> here"
    assert sanitise_message(RuntimeError("")) == "RuntimeError"
    assert len(sanitise_message(RuntimeError("x" * 1000))) == 200


def test_missing_file_is_a_clean_error(tmp_path: Path) -> None:
    with pytest.raises(DatabaseError) as info:
        Database(tmp_path / "nope.duckdb")
    assert str(tmp_path) not in info.value.message


def test_garbage_file_is_a_clean_error_and_no_copy_is_made(tmp_path: Path) -> None:
    bad = tmp_path / "bad.duckdb"
    bad.write_bytes(b"this is not a database" * 100)
    before = _tmp_copies()
    with pytest.raises(DatabaseError) as info:
        Database(bad)
    assert str(tmp_path) not in info.value.message
    assert _tmp_copies() == before


def _tmp_copies() -> set[str]:
    return {p.name for p in Path(tempfile.gettempdir()).glob("plainquery-db-*")}


# ----- read-only file system fallback -----------------------------------------------


class _ReadOnlyFs:
    """Make duckdb.connect fail for one path the way a read-only mount can."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, blocked: Path, exc: Exception) -> None:
        self.calls: list[str] = []
        real = duckdb.connect

        def fake(database: str = ":memory:", *args: Any, **kwargs: Any) -> Any:
            self.calls.append(database)
            if database == str(blocked):
                raise exc
            return real(database, *args, **kwargs)

        monkeypatch.setattr("plainquery.engine.duckdb.connect", fake)


def test_read_only_filesystem_falls_back_to_a_temp_copy(
    db_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = db_file.read_bytes()
    fs = _ReadOnlyFs(
        monkeypatch, db_file, duckdb.IOException("IO Error: Read-only file system, cannot open")
    )
    database = Database(db_file)
    try:
        assert database.used_copy_fallback is True
        copy_dir = database._copy_dir
        assert copy_dir is not None and copy_dir.exists()
        assert copy_dir != db_file.parent
        assert fs.calls[0] == str(db_file) and fs.calls[1] != str(db_file)
        # Same lockdown on the copy.
        assert database.run("SELECT count(*) FROM carriers", LIVE).rows == [[2]]
        assert database.run("SELECT current_setting('TimeZone')", LIVE).rows == [["UTC"]]
        with pytest.raises(DatabaseError):
            database.run("INSERT INTO carriers VALUES (97, 'Evil', 'standard')", LIVE)
        with pytest.raises(DatabaseError):
            database.run("SET memory_limit='4GB'", LIVE)
    finally:
        database.close()
    assert copy_dir is not None and not copy_dir.exists()  # close() removed the temp copy
    assert db_file.read_bytes() == original


def test_normal_open_does_not_copy(db_file: Path) -> None:
    database = Database(db_file)
    try:
        assert database.used_copy_fallback is False
        assert database.read_only is True
    finally:
        database.close()


def test_fallback_that_also_fails_leaves_no_temp_dir(
    db_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = _tmp_copies()

    def always_fail(database: str = ":memory:", *args: Any, **kwargs: Any) -> Any:
        raise duckdb.IOException("IO Error: Read-only file system")

    monkeypatch.setattr("plainquery.engine.duckdb.connect", always_fail)
    with pytest.raises(DatabaseError) as info:
        Database(db_file)
    assert str(db_file.parent) not in info.value.message
    assert _tmp_copies() == before


# ----- cached database, shared instance ---------------------------------------------------------


def test_get_database_is_cached_per_configured_path(
    db_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PLAINQUERY_DB", str(db_file))
    assert config.db_path() == db_file
    reset_database_cache()
    try:
        first = get_database()
        assert get_database() is first
        assert first.run("SELECT count(*) FROM carriers", LIVE).rows == [[2]]
    finally:
        reset_database_cache()
    again = get_database()
    try:
        assert again is not first
    finally:
        reset_database_cache()


def test_second_database_on_the_same_file_reuses_the_locked_session(db_file: Path) -> None:
    first = Database(db_file)
    try:
        second = Database(db_file)
        try:
            assert second.run("SELECT current_setting('TimeZone')", LIVE).rows == [["UTC"]]
            with pytest.raises(DatabaseError):
                second.run("SET memory_limit='4GB'", LIVE)
        finally:
            second.close()
        # Closing one handle leaves the other working.
        assert first.run("SELECT 1 AS one", LIVE).rows == [[1]]
        with pytest.raises(DatabaseError) as info:
            Database(db_file, memory_limit="64MB")
        assert "already open" in info.value.message
    finally:
        first.close()


def test_bad_arguments_are_rejected(db_file: Path) -> None:
    with pytest.raises(ValueError):
        Database(db_file, memory_limit="64MB'; DROP")
    with pytest.raises(ValueError):
        Database(db_file, threads=0)
