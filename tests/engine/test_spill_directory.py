"""A query that passes the memory cap must not need to write next to the database file.

On the hosted site the folder that holds the database is read-only. DuckDB spills to a folder
named after the database file by default, so the session points it at a writable temp folder.
"""

from __future__ import annotations

import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from plainquery.engine import Database, execute_guarded
from plainquery.semantic.compiler import compile_query
from plainquery.semantic.contracts import MetricQuery
from tests.engine.helpers import copy_db, short_profile

# Sorting 20 million rows needs far more than a 64 MB cap holds in memory, so DuckDB must spill.
SPILL_SQL = (
    "SELECT sum(rn) FROM (SELECT row_number() OVER (ORDER BY hash(i)) AS rn "
    "FROM range(20000000) AS r(i))"
)


@pytest.fixture
def db_file(tiny_db_path: Path, tmp_path: Path) -> Path:
    return copy_db(tiny_db_path, tmp_path)


@pytest.fixture
def capped(db_file: Path) -> Iterator[Database]:
    database = Database(db_file, memory_limit="64MB")
    try:
        yield database
    finally:
        database.close()


def test_spill_folder_is_a_temp_folder_not_the_database_folder(
    capped: Database, db_file: Path
) -> None:
    folder = Path(str(capped.scalar("SELECT current_setting('temp_directory')")))
    assert folder.parent == Path(tempfile.gettempdir())
    assert db_file.parent not in folder.parents
    assert folder.is_dir()


def test_a_spilling_query_finishes_and_leaves_nothing_beside_the_database(
    capped: Database, db_file: Path
) -> None:
    rows = capped.run(SPILL_SQL, short_profile(60.0)).rows
    assert rows == [[20000000 * 20000001 // 2]]
    assert not Path(str(db_file) + ".tmp").exists()


def test_close_removes_the_spill_folder(db_file: Path) -> None:
    database = Database(db_file, memory_limit="64MB")
    folder = Path(str(database.scalar("SELECT current_setting('temp_directory')")))
    assert folder.is_dir()
    database.close()
    assert not folder.exists()


@pytest.mark.heavy
def test_two_breakdown_utilisation_over_all_time_needs_no_write_beside_the_file(
    hosted_db_path: Path, tmp_path: Path
) -> None:
    """The live failure: locker_utilisation by site_type and region, no time range."""
    copy = copy_db(hosted_db_path, tmp_path, "hosted.duckdb")
    database = Database(copy)
    try:
        query = MetricQuery.model_validate(
            {"metric_id": "locker_utilisation", "dimensions": ["site_type", "region"]}
        )
        executed = execute_guarded(compile_query(query).sql, short_profile(30.0, 200), db=database)
        assert executed.result.row_count > 0
        assert not Path(str(copy) + ".tmp").exists()
    finally:
        database.close()
