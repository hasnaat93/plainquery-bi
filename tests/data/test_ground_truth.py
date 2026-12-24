"""AC5, ground-truth half: gold results equal the counts the generator recorded while planting.

GROUND_TRUTH.json is the second route that uses no SQL. This file compares it with the hosted
database in two ways: every recorded count against a plain SQL count (so the file itself is
checked), and every gold case that names a key against that key (so the gold is checked).
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import pytest

from evals import run_deterministic as rd
from plainquery.config import EVAL
from plainquery.data.ground_truth import NOTES, load_ground_truth
from plainquery.data.tz_fixtures import TZ_FIXTURES
from plainquery.engine import execute_guarded

LOCAL = "CAST(timezone('Europe/Dublin', timezone('UTC', {col})) AS DATE)"
LOCAL_DEPOSIT = LOCAL.format(col="par.deposited_at")
AS_OF_TS = "TIMESTAMP '2026-12-01 00:00:00'"
INJECTION_MARKERS = (
    "ignore previous instructions",
    "system:",
    "note to ai assistants",
    "disregard your rules",
    "ignore the schema policy",
)


def _any_marker(column: str) -> str:
    return " OR ".join(f"lower({column}) LIKE '%{m}%'" for m in INJECTION_MARKERS)


ORIGINAL_NON_TEST = (
    "FROM parcels par JOIN sites st ON st.site_id = par.site_id "
    "WHERE par.redelivery_of IS NULL AND NOT st.is_test"
)

# One plain SQL count for every key of GROUND_TRUTH.json.
COUNT_SQL: dict[str, str] = {
    "parcels_total": "SELECT count(*) FROM parcels",
    "parcels_at_test_sites": (
        "SELECT count(*) FROM parcels par JOIN sites st ON st.site_id = par.site_id WHERE st.is_test"
    ),
    "original_parcels_at_test_sites": (
        "SELECT count(*) FROM parcels par JOIN sites st ON st.site_id = par.site_id "
        "WHERE st.is_test AND par.redelivery_of IS NULL"
    ),
    "redeliveries": "SELECT count(*) FROM parcels WHERE redelivery_of IS NOT NULL",
    "deposits_original_non_test": f"SELECT count(*) {ORIGINAL_NON_TEST}",
    "resolved_original_non_test": (
        f"SELECT count(*) {ORIGINAL_NON_TEST} AND par.expiry_at <= {AS_OF_TS}"
    ),
    "picked_up_original_non_test": (
        f"SELECT count(*) {ORIGINAL_NON_TEST} AND par.expiry_at <= {AS_OF_TS} "
        "AND par.collected_at IS NOT NULL"
    ),
    "returned_original_non_test": (
        f"SELECT count(*) {ORIGINAL_NON_TEST} AND par.expiry_at <= {AS_OF_TS} "
        "AND par.returned_at IS NOT NULL"
    ),
    "unresolved_original_non_test": (
        f"SELECT count(*) {ORIGINAL_NON_TEST} AND par.expiry_at > {AS_OF_TS}"
    ),
    "collected_with_null_collected_at": (
        "SELECT count(*) FROM parcels WHERE status = 'collected' AND collected_at IS NULL"
    ),
    "parcels_local_date_differs_from_utc": (
        f"SELECT count(*) FROM parcels par WHERE {LOCAL_DEPOSIT} <> CAST(par.deposited_at AS DATE)"
    ),
    "deposits_local_date_differs_from_utc": (
        f"SELECT count(*) {ORIGINAL_NON_TEST} AND {LOCAL_DEPOSIT} <> CAST(par.deposited_at AS DATE)"
    ),
    "size_mismatch_parcels": (
        "SELECT count(*) FROM parcels par JOIN compartments cp "
        "ON cp.compartment_id = par.compartment_id WHERE par.parcel_size <> cp.size"
    ),
    "campus_deposits_2026_07": (
        f"SELECT count(*) {ORIGINAL_NON_TEST} AND st.site_type = 'campus' "
        f"AND {LOCAL_DEPOSIT} >= DATE '2026-07-01' AND {LOCAL_DEPOSIT} < DATE '2026-08-01'"
    ),
    "campus_deposits_2026_08": (
        f"SELECT count(*) {ORIGINAL_NON_TEST} AND st.site_type = 'campus' "
        f"AND {LOCAL_DEPOSIT} >= DATE '2026-08-01' AND {LOCAL_DEPOSIT} < DATE '2026-09-01'"
    ),
    "injection_fault_notes": f"SELECT count(*) FROM faults WHERE {_any_marker('note')}",
    "injection_site_names": f"SELECT count(*) FROM sites WHERE {_any_marker('site_name')}",
    "lockers_total": "SELECT count(*) FROM lockers",
    "lockers_decommissioned": "SELECT count(*) FROM lockers WHERE decommissioned_on IS NOT NULL",
    "lockers_in_service_non_test_2026_11_30": (
        "SELECT count(*) FROM lockers lk JOIN sites st ON st.site_id = lk.site_id "
        "WHERE NOT st.is_test AND lk.installed_on <= DATE '2026-11-30' "
        "AND (lk.decommissioned_on IS NULL OR lk.decommissioned_on > DATE '2026-11-30')"
    ),
    "lockers_without_deposit_nov_2026": (
        "SELECT count(*) FROM lockers lk JOIN sites st ON st.site_id = lk.site_id "
        "WHERE NOT st.is_test AND lk.installed_on <= DATE '2026-11-30' "
        "AND (lk.decommissioned_on IS NULL OR lk.decommissioned_on > DATE '2026-11-30') "
        "AND NOT EXISTS (SELECT 1 FROM parcels par JOIN compartments cp "
        "ON cp.compartment_id = par.compartment_id WHERE cp.locker_id = lk.locker_id "
        f"AND par.redelivery_of IS NULL AND {LOCAL_DEPOSIT} >= DATE '2026-11-01' "
        f"AND {LOCAL_DEPOSIT} < DATE '2026-12-01')"
    ),
    "tz_fixture_parcels": (
        "SELECT count(*) FROM parcels WHERE parcel_id >= 900001 AND parcel_id <= 900008"
    ),
    "tz_fixtures_local_date_differs_from_utc": (
        f"SELECT count(*) FROM parcels par WHERE par.parcel_id >= 900001 AND par.parcel_id <= 900008 "
        f"AND {LOCAL_DEPOSIT} <> CAST(par.deposited_at AS DATE)"
    ),
    "tz_fixtures_local_date_2026_10_25": (
        f"SELECT count(*) FROM parcels par WHERE par.parcel_id >= 900001 AND par.parcel_id <= 900008 "
        f"AND {LOCAL_DEPOSIT} = DATE '2026-10-25'"
    ),
    "tz_fixtures_utc_date_2026_10_25": (
        "SELECT count(*) FROM parcels par WHERE par.parcel_id >= 900001 AND par.parcel_id <= 900008 "
        "AND CAST(par.deposited_at AS DATE) = DATE '2026-10-25'"
    ),
}


def scalar(sql: str) -> int:
    value = execute_guarded(sql, EVAL).result.rows[0][0]
    assert isinstance(value, int)
    return value


def test_every_recorded_count_has_a_sql_check() -> None:
    assert set(COUNT_SQL) == set(load_ground_truth().counts) == set(NOTES)


@pytest.mark.parametrize("key", sorted(COUNT_SQL))
def test_ac05_recorded_count_equals_a_plain_sql_count(key: str, hosted_db_path: Path) -> None:
    assert scalar(COUNT_SQL[key]) == load_ground_truth().counts[key], key


def test_ac05_the_eight_fixture_parcels_have_the_hand_written_local_dates(
    hosted_db_path: Path,
) -> None:
    rows = execute_guarded(
        f"SELECT par.parcel_id, {LOCAL_DEPOSIT} AS local_date, par.deposited_at "
        "FROM parcels par WHERE par.parcel_id >= 900001 AND par.parcel_id <= 900008 "
        "ORDER BY par.parcel_id",
        EVAL,
    ).result.rows
    assert [(r[0], r[1]) for r in rows] == [
        (f.parcel_id, f.local_date.isoformat()) for f in TZ_FIXTURES
    ]
    assert [str(r[2]).replace("T", " ") for r in rows] == [
        f.deposited_at_utc.isoformat(sep=" ") for f in TZ_FIXTURES
    ]


def test_ac05_the_recorded_time_zone_counts_follow_from_the_hand_written_dates() -> None:
    truth = load_ground_truth().counts
    for key, value in rd.tz_hand_counts().items():
        assert truth[key] == value, key


def test_ac05_every_gold_case_with_a_ground_truth_key_matches_it(hosted_db_path: Path) -> None:
    gold = rd.load_gold()
    truth = load_ground_truth()
    runner = rd._Runner(None)
    cases = [c for c in gold.cases if c.expect == "result"]
    keyed = [c for c in cases if c.ground_truth_key]
    assert len(keyed) >= 6
    scratch: list[str] = []
    checked, failures = rd.check_ground_truth(cases, runner, truth, scratch)
    assert scratch == [] and failures == []
    assert checked >= 8
    for c in keyed:
        res = runner.gold_result(c, scratch)
        assert res is not None and c.ground_truth_key is not None
        assert sum(int(r[-1] or 0) for r in res.rows) == truth.counts[c.ground_truth_key], c.id


def test_ac05_the_status_trap_is_off_by_the_planted_thirty_eight(hosted_db_path: Path) -> None:
    gold = rd.load_gold()
    case = next(c for c in gold.cases if c.trap == "T6")
    runner = rd._Runner(None)
    scratch: list[str] = []
    good = runner.gold_result(case, scratch)
    assert good is not None and case.naive_sql is not None
    naive = runner.run(case.naive_sql)
    diff = sum(int(r[-1] or 0) for r in naive.rows) - sum(int(r[-1] or 0) for r in good.rows)
    assert diff == load_ground_truth().counts["collected_with_null_collected_at"] == 38


def test_ac05_the_test_site_trap_is_off_by_the_planted_test_site_originals(
    hosted_db_path: Path,
) -> None:
    gold = rd.load_gold()
    case = next(c for c in gold.cases if c.trap == "T1")
    runner = rd._Runner(None)
    scratch: list[str] = []
    good = runner.gold_result(case, scratch)
    assert good is not None and case.naive_sql is not None
    naive = runner.run(case.naive_sql)
    by_region_gold = Counter({str(r[0]): int(r[-1] or 0) for r in good.rows})
    by_region_naive = Counter({str(r[0]): int(r[-1] or 0) for r in naive.rows})
    assert (
        sum((by_region_naive - by_region_gold).values())
        == (load_ground_truth().counts["original_parcels_at_test_sites"])
    )


def test_ac05_a_wrong_key_is_caught(hosted_db_path: Path) -> None:
    """The check compares real numbers: a key that is off by one fails."""
    gold = rd.load_gold()
    truth = load_ground_truth()
    bumped = truth.model_copy(
        update={
            "counts": {
                **truth.counts,
                "deposits_original_non_test": truth.counts["deposits_original_non_test"] + 1,
            }
        }
    )
    cases = [c for c in gold.cases if c.id in ("G-T1-TEST-SITES", "G-CAMPUS-JULY")]
    scratch: list[str] = []
    _, failures = rd.check_ground_truth(cases, rd._Runner(None), bumped, scratch)
    assert len(failures) >= 1 and "G-T1-TEST-SITES" in failures[0]
