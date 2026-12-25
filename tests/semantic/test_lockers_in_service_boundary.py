"""lockers_in_service on and around a decommission date, against an independent query.

Lockers 107 and 132 are decommissioned on 2026-08-18. A locker is in service on a day when it is
installed on or before it and not decommissioned on or before it, so both are in service on
2026-08-17 and out on 2026-08-18. The period end is the last local day before the exclusive `to`.
An off-by-one in the YAML predicate (`>=` for `>`) moves the second count and fails here.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path

import pytest

from plainquery.config import LIVE
from plainquery.engine import Database, execute_guarded
from plainquery.semantic.compiler import compile_query
from plainquery.semantic.contracts import MetricQuery
from tests.engine.helpers import copy_db

# Written without the governed predicate: the test-site rule and the two date bounds are inline.
REFERENCE_SQL = """
SELECT count(*)
FROM lockers lk
JOIN sites st ON st.site_id = lk.site_id
WHERE NOT st.is_test
  AND lk.installed_on <= DATE '{day}'
  AND (lk.decommissioned_on IS NULL OR lk.decommissioned_on > DATE '{day}')
"""


@pytest.fixture(scope="module")
def database(hosted_db_path: Path, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Database]:
    copy = copy_db(hosted_db_path, tmp_path_factory.mktemp("lockers"), "hosted.duckdb")
    db = Database(copy)
    try:
        yield db
    finally:
        db.close()


def _in_service(database: Database, to: date) -> int:
    query = MetricQuery.model_validate(
        {
            "metric_id": "lockers_in_service",
            "time_range": {"from": "2026-01-01", "to": to.isoformat()},
        }
    )
    row = execute_guarded(compile_query(query).sql, LIVE, db=database).result.rows[0]
    return int(row[-1])  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "to",
    [date(2026, 8, 18), date(2026, 8, 19), date(2026, 8, 20), date(2026, 11, 30)],
    ids=lambda d: d.isoformat(),
)
def test_count_matches_the_reference_on_the_last_day_before_to(
    database: Database, to: date
) -> None:
    day = to - timedelta(days=1)
    expected = database.scalar(REFERENCE_SQL.format(day=day.isoformat()))
    assert _in_service(database, to) == expected


def test_two_lockers_leave_on_the_decommission_date(database: Database) -> None:
    before = _in_service(database, date(2026, 8, 18))  # counted on 2026-08-17
    on_the_day = _in_service(database, date(2026, 8, 19))  # counted on 2026-08-18
    assert before - on_the_day == 2
