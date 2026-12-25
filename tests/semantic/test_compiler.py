"""Compiler tests: SQL shape (no guard, no big database) and values computed by hand from the rows
of tests/fixtures/tiny.py plus a few extra rows added in this file.

Hand-computed facts (non-test sites 1 and 2, original deliveries only, so parcels 1, 2, 3 and 6;
parcel 4 is a redelivery and parcel 5 is at the test site 3):
  deposits 4 | collected 2 (parcels 1, 3) | returned 1 (parcel 2)
  pickup rate 2/4 | return rate 1/4 (all four hold windows ended before 2026-12-01)
  dwell hours: parcel 1 = 6, parcel 3 = 32.5 (01-03 23:30 to 01-05 08:00), median 19.25
  local deposit dates in January equal the UTC dates (Dublin is on UTC in winter).
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import duckdb
import pytest
import sqlglot
from sqlglot import exp

from plainquery.errors import SemanticError
from plainquery.semantic.compiler import compile_query
from plainquery.semantic.contracts import MetricQuery
from plainquery.semantic.loader import describe_metric, semantic
from tests.fixtures.tiny import make_tiny_db

# ---- helpers ------------------------------------------------------------------------------------


def q(
    metric: str,
    dims: tuple[str, ...] = (),
    frm: str | None = None,
    to: str | None = None,
    grain: str = "none",
    **extra: Any,
) -> MetricQuery:
    data: dict[str, Any] = {"metric_id": metric, "dimensions": list(dims), **extra}
    if frm is not None and to is not None:
        data["time_range"] = {"from": frm, "to": to, "grain": grain}
    return MetricQuery.model_validate(data)


def run(db: Path, query: MetricQuery, *, check_shape: bool = True) -> list[tuple[Any, ...]]:
    """Compile, check the SQL shape, execute on a raw read-only test connection."""
    sql = compile_query(query).sql
    if check_shape:
        assert_guard_shape(sql)
    con = duckdb.connect(str(db), read_only=True)
    try:
        con.execute("SET TimeZone='UTC'")
        return con.execute(sql).fetchall()
    finally:
        con.close()


ALLOWED_FUNCTIONS = {
    # aggregates and scalar functions the guard allows, by sqlglot's spelling
    "count", "sum", "avg", "min", "max", "median", "percentile_cont", "quantile_cont",
    "round", "floor", "ceil", "abs", "coalesce", "nullif", "greatest", "least",
    "date_trunc", "timestamp_trunc", "date_part", "extract", "date_diff", "datediff", "epoch",
    "time_to_unix",
    "timezone", "make_date", "strftime", "time_to_str", "lower", "upper", "length", "concat",
    "substr", "substring", "trim",
    # casts and conditionals are node classes, not function calls
    "cast", "case", "if", "exists",
}  # fmt: skip
DENIED_NAMES = {
    "now", "current_date", "current_timestamp", "today", "range", "generate_series", "unnest",
    "repeat", "read_csv", "read_parquet", "getenv", "to_json", "row", "struct_pack",
}  # fmt: skip


def _depth(node: exp.Expr, level: int = 0) -> int:
    deepest = level
    for child in node.iter_expressions():
        inc = 1 if isinstance(child, (exp.Subquery, exp.Select)) and node is not child else 0
        if isinstance(node, exp.Subquery) and isinstance(child, exp.Select):
            inc = 0
        deepest = max(deepest, _depth(child, level + inc))
    return deepest


def assert_guard_shape(sql: str) -> exp.Expr:
    """A local stand-in for the shape rules of the guard, applied to the whole query."""
    trees = sqlglot.parse(sql, read="duckdb")
    assert len(trees) == 1 and trees[0] is not None
    tree = trees[0]
    assert isinstance(tree, exp.Select)
    assert len(list(tree.walk())) < 400, "too many AST nodes"
    assert not any(tree.find_all(exp.Placeholder)), "unbound parameter"
    assert not any(w.args.get("recursive") for w in tree.find_all(exp.With)), "recursive CTE"
    assert not any(tree.find_all(exp.Unnest, exp.Explode, exp.Columns, exp.Lambda, exp.Bracket))
    for select in tree.find_all(exp.Select):
        assert not any(isinstance(e, exp.Star) for e in select.expressions), "SELECT *"
    for select in tree.find_all(exp.Select):  # the guard's cap of 4 is per SELECT
        assert len(select.args.get("joins") or []) <= 4, "more than 4 joins in one SELECT"
    joins = list(tree.find_all(exp.Join))
    for j in joins:
        assert j.args.get("on") is not None or j.args.get("using") is not None, "join without ON"
        if j.args.get("on") is not None:
            sides = {c.table for c in j.args["on"].find_all(exp.Column)}
            joined = j.this.alias_or_name
            assert joined in sides and len(sides) >= 2, f"ON must use both sides: {sides}"
    assert _depth(tree) <= 3, "subquery depth"
    for node in tree.find_all(exp.Func):
        if isinstance(node, (exp.Binary, exp.Unary)):
            continue  # AND, OR and friends are operators, not function calls
        name = node.name.lower() if isinstance(node, exp.Anonymous) else node.sql_name().lower()
        assert name not in DENIED_NAMES, name
        assert name in ALLOWED_FUNCTIONS, f"function {name!r} is not on the guard's allow-list"
    return tree


@pytest.fixture(scope="module")
def tiny(tiny_db_path: Path) -> Path:
    return tiny_db_path


def _parcel(pid: int, **kw: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "parcel_id": pid,
        "carrier_id": 1,
        "compartment_id": 2,
        "site_id": 1,
        "parcel_size": "M",
        "deposited_at": None,
        "expiry_at": None,
        "collected_at": None,
        "returned_at": None,
        "status": "returned",
        "pickup_attempts": 0,
        "redelivery_of": None,
    }
    row.update(kw)
    return row


EXTRA_PARCELS = [
    # same compartment, same local day as parcel 1 (handover): must not double count utilisation
    _parcel(
        101, compartment_id=1, parcel_size="S", deposited_at="2026-01-02 16:00:00",
        expiry_at="2026-01-04 16:00:00", collected_at="2026-01-02 20:00:00", status="collected",
    ),
    # local date versus UTC date (Dublin is UTC+1 in summer, and the clock changes on 03-29, 10-25)
    _parcel(102, deposited_at="2026-03-28 23:30:00", expiry_at="2026-03-30 23:30:00"),  # local 03-28
    _parcel(103, deposited_at="2026-03-29 23:30:00", expiry_at="2026-03-31 23:30:00"),  # local 03-30
    _parcel(104, deposited_at="2026-06-30 23:30:00", expiry_at="2026-07-02 23:30:00"),  # local 07-01
    _parcel(105, deposited_at="2026-07-01 23:30:00", expiry_at="2026-07-03 23:30:00"),  # local 07-02
    _parcel(106, deposited_at="2026-10-24 23:30:00", expiry_at="2026-10-26 23:30:00"),  # local 10-25
    _parcel(107, deposited_at="2026-10-25 23:30:00", expiry_at="2026-10-27 23:30:00"),  # local 10-25
    # February: collected, status says collected but no door record (T6), returned, and a
    # carrier-declared size S in a size L compartment (T9)
    _parcel(
        110, deposited_at="2026-02-10 10:00:00", expiry_at="2026-02-12 10:00:00",
        collected_at="2026-02-10 12:00:00", status="collected",
    ),
    _parcel(
        111, deposited_at="2026-02-11 10:00:00", expiry_at="2026-02-13 10:00:00", status="collected"
    ),
    _parcel(
        112, deposited_at="2026-02-12 10:00:00", expiry_at="2026-02-15 10:00:00",
        returned_at="2026-02-15 10:00:00",
    ),
    # a collected redelivery of parcel 110: it must not count anywhere (deposits, collected, dwell)
    _parcel(
        117, redelivery_of=110, deposited_at="2026-02-14 10:00:00", expiry_at="2026-02-16 10:00:00",
        collected_at="2026-02-14 12:00:00", status="collected",
    ),
    _parcel(
        116, carrier_id=2, compartment_id=3, site_id=2, parcel_size="S",
        deposited_at="2026-02-20 10:00:00", expiry_at="2026-02-22 10:00:00",
        collected_at="2026-02-20 11:00:00", status="collected",
    ),
    # November: 113 is still inside its hold window at the as-of date (unresolved), 114 was
    # collected, 115 expires exactly at the as-of instant (resolved, at or before)
    _parcel(
        113, deposited_at="2026-11-30 12:00:00", expiry_at="2026-12-03 12:00:00",
        status="in_locker",
    ),
    _parcel(
        114, deposited_at="2026-11-10 10:00:00", expiry_at="2026-11-12 10:00:00",
        collected_at="2026-11-10 12:00:00", status="collected",
    ),
    _parcel(
        115, deposited_at="2026-11-28 00:00:00", expiry_at="2026-12-01 00:00:00",
        status="in_locker",
    ),
]  # fmt: skip


@pytest.fixture(scope="module")
def ext(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The tiny database plus EXTRA_PARCELS, in a copy (the session fixture stays untouched)."""
    path = make_tiny_db(tmp_path_factory.mktemp("ext") / "ext.duckdb")
    con = duckdb.connect(str(path))
    try:
        for row in EXTRA_PARCELS:
            cols = ", ".join(row)
            marks = ", ".join("?" for _ in row)
            con.execute(f"INSERT INTO parcels ({cols}) VALUES ({marks})", list(row.values()))
    finally:
        con.close()
    return path


@pytest.fixture(scope="module")
def november(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The tiny database with calendar days around the as-of date and two parcels that are still
    inside their compartments (parcels 113 and 115 of EXTRA_PARCELS). Parcel 6 is removed so that
    compartment 1 is empty in November."""
    path = make_tiny_db(tmp_path_factory.mktemp("november") / "november.duckdb")
    con = duckdb.connect(str(path))
    try:
        con.execute("DELETE FROM parcels WHERE parcel_id = 6")
        for row in EXTRA_PARCELS:
            if row["parcel_id"] in (113, 115):
                cols = ", ".join(row)
                marks = ", ".join("?" for _ in row)
                con.execute(f"INSERT INTO parcels ({cols}) VALUES ({marks})", list(row.values()))
        for offset in range(18):  # 2026-11-25 .. 2026-12-12
            day = date(2026, 11, 25) + timedelta(days=offset)
            week_start = day - timedelta(days=day.weekday())
            con.execute(
                'INSERT INTO "calendar" VALUES (?, ?, ?, ?, ?, ?)',
                [day, week_start, day.replace(day=1), date(2026, 10, 1), day.weekday() >= 5, False],
            )
    finally:
        con.close()
    return path


JAN = ("2026-01-01", "2026-01-11")

# ---- hand-computed values on the tiny rows ------------------------------------------------------


def test_counts_exclude_test_sites_and_redeliveries(tiny: Path) -> None:
    assert run(tiny, q("parcels_deposited")) == [(4,)]
    assert run(tiny, q("parcels_collected")) == [(2,)]


def test_pickup_and_return_rate_values(tiny: Path) -> None:
    assert run(tiny, q("pickup_rate"))[0][0] == pytest.approx(2 / 4)
    assert run(tiny, q("return_rate"))[0][0] == pytest.approx(1 / 4)


def test_median_dwell_is_median_of_picked_up_parcels_only(tiny: Path) -> None:
    # parcel 1: 6 h, parcel 3: 32.5 h. The test-site parcel 5 (9 h) would give 9.0.
    assert run(tiny, q("median_dwell_hours"))[0][0] == pytest.approx(19.25)


def test_rates_by_site_type(tiny: Path) -> None:
    rows = run(tiny, q("pickup_rate", ("site_type",)))
    assert [r[0] for r in rows] == ["campus", "transit"]
    assert rows[0][1] == pytest.approx(1.0)  # parcel 3 of 1
    assert rows[1][1] == pytest.approx(1 / 3)  # parcel 1 of 1, 2, 6
    dwell = run(tiny, q("median_dwell_hours", ("site_type",)))
    assert dict(dwell) == pytest.approx({"campus": 32.5, "transit": 6.0})


def test_counts_by_carrier_and_sizes(tiny: Path) -> None:
    assert dict(run(tiny, q("parcels_collected", ("carrier",)))) == {
        "Carrier A": 1,
        "Carrier B": 1,
    }
    assert dict(run(tiny, q("parcels_deposited", ("compartment_size",)))) == {
        "S": 2,  # parcels 1 and 6 in compartment 1
        "M": 1,
        "L": 1,
    }
    assert dict(run(tiny, q("parcels_deposited", ("parcel_size",)))) == {"S": 2, "M": 1, "L": 1}


def test_day_grain_has_date_period_first_and_to_is_exclusive(tiny: Path) -> None:
    rows = run(tiny, q("parcels_deposited", (), *JAN, grain="day"))
    assert rows == [(date(2026, 1, 2), 2), (date(2026, 1, 3), 1), (date(2026, 1, 9), 1)]
    assert all(type(r[0]) is date for r in rows)
    # parcel 6 is deposited on 01-09: `to` 01-09 excludes it, `to` 01-10 includes it
    assert run(tiny, q("parcels_deposited", (), "2026-01-03", "2026-01-09")) == [(1,)]
    assert run(tiny, q("parcels_deposited", (), "2026-01-03", "2026-01-10")) == [(2,)]


def test_month_grain_with_dimension_and_order(tiny: Path) -> None:
    rows = run(tiny, q("parcels_deposited", ("site_type",), *JAN, grain="month"))
    assert rows == [(date(2026, 1, 1), "campus", 1), (date(2026, 1, 1), "transit", 3)]
    desc = run(
        tiny,
        q(
            "parcels_deposited", ("site_type",), *JAN, grain="month",
            order_by=[{"by": "parcels_deposited", "direction": "desc"}],
        ),
    )  # fmt: skip
    assert [r[1] for r in desc] == ["transit", "campus"]


def test_dimension_filters(tiny: Path) -> None:
    def deposits(**f: Any) -> int:
        return int(run(tiny, q("parcels_deposited", filters=[f]))[0][0])

    assert deposits(dimension="site_type", op="=", values=["campus"]) == 1
    assert deposits(dimension="site_type", op="=", values=["CAMPUS"]) == 1  # case is normalised
    assert deposits(dimension="site_type", op="!=", values=["campus"]) == 3
    assert deposits(dimension="site_type", op="in", values=["campus", "transit"]) == 4
    assert deposits(dimension="carrier", op="=", values=["Carrier B"]) == 1


def test_utilisation_hand_value_and_populations(tiny: Path) -> None:
    # 3 in-service compartments (1, 2, 3; compartment 4 is at the test site) over 10 days = 30.
    # Occupied (compartment, day): comp 1: 01-02, 01-09, 01-10; comp 2: 01-02..01-04;
    # comp 3: 01-03..01-05 and 01-08..01-10 (parcel 4 is a redelivery and still counts) = 12.
    assert run(tiny, q("locker_utilisation", (), *JAN))[0][0] == pytest.approx(12 / 30)
    by_type = dict(run(tiny, q("locker_utilisation", ("site_type",), *JAN)))
    assert by_type == pytest.approx({"campus": 6 / 10, "transit": 6 / 20})
    by_size = dict(run(tiny, q("locker_utilisation", ("compartment_size",), *JAN)))
    assert by_size == pytest.approx({"S": 3 / 10, "M": 3 / 10, "L": 6 / 10})


def test_utilisation_by_day(tiny: Path) -> None:
    rows = run(tiny, q("locker_utilisation", (), *JAN, grain="day"))
    got = {r[0]: r[1] for r in rows}
    assert len(rows) == 10
    third = 1 / 3
    expected = {
        1: 0, 2: 2 * third, 3: 2 * third, 4: 2 * third, 5: third,
        6: 0, 7: 0, 8: third, 9: 2 * third, 10: 2 * third,
    }  # fmt: skip
    assert got == pytest.approx({date(2026, 1, d): v for d, v in expected.items()})


def test_utilisation_month_grain_matches_the_range_total(tiny: Path) -> None:
    rows = run(tiny, q("locker_utilisation", (), *JAN, grain="month"))
    assert rows[0][0] == date(2026, 1, 1)
    assert rows[0][1] == pytest.approx(12 / 30)


def test_utilisation_counts_a_same_day_handover_once(ext: Path) -> None:
    # Parcel 101 leaves comp 1 on 01-02 evening; parcel 1 already occupied it that day.
    assert run(ext, q("locker_utilisation", (), *JAN))[0][0] == pytest.approx(12 / 30)


def test_utilisation_counts_a_parcel_that_is_still_inside_up_to_the_as_of_date(
    november: Path,
) -> None:
    # Locker 2 was decommissioned in June, so only compartments 1 and 2 are in service: 6 days x 2.
    # Parcel 115 is neither collected nor returned and sits in compartment 2 from local 11-28, parcel
    # 113 the same from 11-30: compartment 2 is occupied on 11-28, 11-29 and 11-30 = 3 of 12.
    until_as_of = run(november, q("locker_utilisation", (), "2026-11-25", "2026-12-01"))
    assert until_as_of[0][0] == pytest.approx(3 / 12)
    # A range that runs past the as-of date still measures only the days before it.
    past_as_of = run(november, q("locker_utilisation", (), "2026-11-25", "2026-12-10"))
    assert past_as_of[0][0] == pytest.approx(3 / 12)


def test_utilisation_is_not_computed_per_compartment_and_day_pair() -> None:
    """Regression: a correlated EXISTS per (day, compartment) took 2.7 s over all the data. The
    occupied days are now one derived table that is joined once (0.7 to 1.4 s)."""
    sql = compile_query(q("locker_utilisation", ())).sql.upper()
    assert "EXISTS" not in sql
    assert sql.count("TIMEZONE(") == 4  # two local days per parcel, computed once per parcel


def test_lockers_in_service_uses_the_last_local_day(tiny: Path) -> None:
    # Locker 2 is decommissioned on 2026-06-01: not in service on that day.
    assert run(tiny, q("lockers_in_service", (), "2026-05-01", "2026-06-01")) == [(2,)]  # 05-31
    assert run(tiny, q("lockers_in_service", (), "2026-05-01", "2026-06-02")) == [(1,)]  # 06-01
    assert run(tiny, q("lockers_in_service")) == [(1,)]  # no range: the day before the as-of date
    by_type = run(tiny, q("lockers_in_service", ("site_type",), "2026-05-01", "2026-06-01"))
    assert by_type == [("campus", 1), ("transit", 1)]  # the test-site locker 3 is excluded


def test_lockers_in_service_has_no_grain(tiny: Path) -> None:
    with pytest.raises(SemanticError) as e:
        compile_query(q("lockers_in_service", (), *JAN, grain="month"))
    assert e.value.code == "grain_not_supported"


def test_lockers_with_deposits(tiny: Path) -> None:
    assert run(tiny, q("lockers_with_deposits")) == [(2,)]
    assert run(tiny, q("lockers_with_deposits", (), "2026-01-05", "2026-01-11")) == [
        (1,)
    ]  # parcel 6
    assert run(tiny, q("lockers_with_deposits", (), "2026-01-02", "2026-01-03")) == [(1,)]
    # parcel 4 (locker 2) is a redelivery: it does not make the locker count
    assert run(tiny, q("lockers_with_deposits", (), "2026-01-08", "2026-01-09")) == [(0,)]
    assert run(tiny, q("lockers_with_deposits", ("site_type",))) == [("campus", 1), ("transit", 1)]


# ---- local days, censoring, status (extra rows) -------------------------------------------------


def test_local_day_not_utc_day(ext: Path) -> None:
    # 03-29 23:30 UTC is already 03-30 in Dublin (clock change); 10-24 23:30 UTC is 10-25 (BST)
    spring = run(ext, q("parcels_deposited", (), "2026-03-28", "2026-04-01", grain="day"))
    assert spring == [(date(2026, 3, 28), 1), (date(2026, 3, 30), 1)]
    autumn = run(ext, q("parcels_deposited", (), "2026-10-24", "2026-10-27", grain="day"))
    assert autumn == [(date(2026, 10, 25), 2)]


def test_local_quarter_boundary(ext: Path) -> None:
    # 06-30 23:30 UTC is 07-01 local, so both summer parcels fall in Q3 and none in Q2
    rows = run(ext, q("parcels_deposited", (), "2026-04-01", "2026-10-01", grain="quarter"))
    assert rows == [(date(2026, 7, 1), 2)]
    assert run(ext, q("parcels_deposited", (), "2026-07-01", "2026-07-02")) == [(1,)]
    assert run(ext, q("parcels_deposited", (), "2026-07-02", "2026-07-03")) == [(1,)]


def test_unresolved_parcels_are_left_out_of_rates_but_not_counts(ext: Path) -> None:
    nov = ("2026-11-01", "2026-12-01")
    assert run(ext, q("parcels_deposited", (), *nov)) == [(3,)]  # 113, 114, 115
    # resolved: 114 and 115 (expiry exactly at the as-of instant counts); 113 is excluded
    assert run(ext, q("pickup_rate", (), *nov))[0][0] == pytest.approx(1 / 2)
    assert run(ext, q("return_rate", (), *nov))[0][0] == pytest.approx(0 / 2)


def test_a_range_with_nothing_resolved_gives_null_not_an_error(ext: Path) -> None:
    assert run(ext, q("pickup_rate", (), "2026-11-30", "2026-12-01")) == [(None,)]


def test_picked_up_means_collected_at_not_status(ext: Path) -> None:
    feb = ("2026-02-01", "2026-03-01")
    # 110 and 116 have collected_at; 111 only says status collected
    assert run(ext, q("parcels_collected", (), *feb)) == [(2,)]
    assert run(ext, q("parcels_deposited", (), *feb)) == [(4,)]
    assert run(ext, q("pickup_rate", (), *feb))[0][0] == pytest.approx(2 / 4)
    assert run(ext, q("return_rate", (), *feb))[0][0] == pytest.approx(1 / 4)  # parcel 112


def test_collected_redeliveries_are_ignored_by_counts_and_dwell(ext: Path) -> None:
    feb = ("2026-02-01", "2026-03-01")
    # originals 110 (2 h in the locker) and 116 (1 h) are collected; the redelivery 117 (2 h) is not
    # counted, so the median is 1.5 h and not 2.0 h
    assert run(ext, q("parcels_collected", (), *feb)) == [(2,)]
    assert run(ext, q("median_dwell_hours", (), *feb))[0][0] == pytest.approx(1.5)
    assert run(ext, q("parcels_deposited", (), *feb)) == [(4,)]


def test_declared_size_differs_from_compartment_size(ext: Path) -> None:
    feb = ("2026-02-01", "2026-03-01")
    assert dict(run(ext, q("parcels_deposited", ("parcel_size",), *feb))) == {"M": 3, "S": 1}
    assert dict(run(ext, q("parcels_deposited", ("compartment_size",), *feb))) == {"M": 3, "L": 1}


# ---- validation and errors ----------------------------------------------------------------------


def test_unknown_metric_names_known_ids() -> None:
    with pytest.raises(SemanticError) as e:
        compile_query(q("pickup_ratio"))
    assert e.value.code == "unknown_metric"
    assert "pickup_rate" in e.value.message and "locker_utilisation" in e.value.message


@pytest.mark.parametrize("bad", ["month", "quarter", "day", "colour"])
def test_disallowed_dimension_names_the_allowed_ones(bad: str) -> None:
    with pytest.raises(SemanticError) as e:
        compile_query(q("pickup_rate", (bad,)))
    assert e.value.code == "dimension_not_allowed"
    assert "site_type" in e.value.message and "carrier" in e.value.message
    if bad != "colour":
        assert "grain" in e.value.message  # time is not a dimension


def test_dimension_not_allowed_for_this_metric() -> None:
    with pytest.raises(SemanticError, match="Allowed dimensions: site_type, region"):
        compile_query(q("lockers_in_service", ("carrier",)))
    with pytest.raises(SemanticError):
        compile_query(q("locker_utilisation", ("parcel_size",)))
    with pytest.raises(SemanticError):
        compile_query(q("pickup_rate", filters=[{"dimension": "month", "values": ["x"]}]))


def test_duplicate_dimension_is_rejected() -> None:
    with pytest.raises(SemanticError) as e:
        compile_query(q("pickup_rate", ("region", "region")))
    assert e.value.code == "duplicate_dimension"


@pytest.mark.parametrize(
    ("frm", "to", "code"),
    [
        ("2026-05-01", "2026-05-01", "bad_time_range"),
        ("2026-05-02", "2026-05-01", "bad_time_range"),
        ("2026-12-01", "2027-01-01", "bad_time_range"),  # nothing exists from the as-of date on
    ],
)
def test_bad_ranges(frm: str, to: str, code: str) -> None:
    with pytest.raises(SemanticError) as e:
        compile_query(q("pickup_rate", (), frm, to))
    assert e.value.code == code


def test_filter_value_errors() -> None:
    with pytest.raises(SemanticError, match="Allowed values: transit, supermarket"):
        compile_query(q("pickup_rate", filters=[{"dimension": "site_type", "values": ["moon"]}]))
    with pytest.raises(SemanticError, match="exactly one value"):
        compile_query(
            q(
                "pickup_rate",
                filters=[{"dimension": "region", "op": "=", "values": ["North", "Coast"]}],
            )
        )
    with pytest.raises(SemanticError, match="text values"):
        compile_query(q("pickup_rate", filters=[{"dimension": "carrier", "values": [7]}]))


def test_order_by_must_name_an_output_column() -> None:
    with pytest.raises(SemanticError) as e:
        compile_query(q("pickup_rate", ("region",), order_by=[{"by": "carrier"}]))
    assert e.value.code == "bad_order_by"
    with pytest.raises(SemanticError):  # `period` exists only when there is a grain
        compile_query(q("pickup_rate", order_by=[{"by": "period"}]))


def test_limit_is_applied() -> None:
    sql = compile_query(q("pickup_rate", ("region",), limit=7)).sql
    assert sqlglot.parse_one(sql, read="duckdb").args["limit"].expression.name == "7"


# ---- output contract, notes, shape --------------------------------------------------------------


def test_column_contract_and_names_match_the_result(tiny: Path) -> None:
    query = q("pickup_rate", ("site_type", "region"), "2026-01-01", "2026-04-01", grain="quarter")
    compiled = compile_query(query)
    names = [c.name for c in compiled.columns]
    assert names == ["period", "site_type", "region", "pickup_rate"]
    assert [c.role for c in compiled.columns] == ["time", "dimension", "dimension", "metric"]
    assert compiled.columns[-1].unit == "ratio"
    con = duckdb.connect(str(tiny), read_only=True)
    try:
        con.execute("SET TimeZone='UTC'")
        cur = con.execute(compiled.sql)
        assert [d[0] for d in cur.description] == names
        assert str(cur.description[0][1]) == "DATE"
    finally:
        con.close()
    no_grain = compile_query(q("pickup_rate", ("region",)))
    assert [c.name for c in no_grain.columns] == ["region", "pickup_rate"]


def test_notes_name_every_filter_and_the_as_of_date() -> None:
    notes = " ".join(compile_query(q("pickup_rate", (), "2026-01-01", "2026-04-01")).notes)
    assert "2026-12-01" in notes
    for name in ("exclude_test_sites", "original_deliveries_only", "resolved_parcels_only"):
        assert name in notes
    assert "exclusive" in notes
    dep = " ".join(compile_query(q("parcels_deposited")).notes)
    assert "resolved_parcels_only" not in dep and "exclude_test_sites" in dep
    snap = " ".join(compile_query(q("lockers_in_service")).notes)
    assert "2026-11-30" in snap
    # utilisation is measured on calendar days, not on deposit dates
    util = " ".join(compile_query(q("locker_utilisation", (), "2026-01-01", "2026-04-01")).notes)
    assert "calendar days from 2026-01-01" in util and "deposit dates" not in util
    assert "not measured" in util
    assert "deposit dates from 2026-01-01" in notes


def test_metric_ref_travels_with_the_query() -> None:
    compiled = compile_query(q("return_rate"))
    ref = compiled.metric_ref
    assert (ref.id, ref.name, ref.unit) == ("return_rate", "Return-to-carrier rate", "ratio")
    assert ref.definition_hash == describe_metric("return_rate").ref.definition_hash


def _all_combinations() -> list[tuple[str, tuple[str, ...]]]:
    out: list[tuple[str, tuple[str, ...]]] = []
    for m in semantic().metrics:
        dims = m.dimensions
        out.append((m.id, ()))
        out += [(m.id, (a,)) for a in dims]
        out += [(m.id, (a, b)) for i, a in enumerate(dims) for b in dims[i + 1 :]]
    return out


@pytest.mark.parametrize(("metric", "dims"), _all_combinations())
def test_every_combination_has_a_guardable_shape_and_runs(
    tiny: Path, metric: str, dims: tuple[str, ...]
) -> None:
    m = semantic().metric(metric)
    grain = "none" if m.time_mode == "snapshot" else "month"
    rows = run(tiny, q(metric, dims, *JAN, grain=grain))
    assert isinstance(rows, list)


def test_shape_checker_catches_what_it_should() -> None:
    """The local checker is only worth something if it fails on bad shapes."""
    bad = [
        "SELECT * FROM parcels p",
        "SELECT count(*) FROM parcels p, sites s",
        "SELECT count(*) FROM parcels p JOIN sites s ON TRUE",
        "SELECT now()",
        "SELECT to_json(p) FROM parcels p",
        "WITH RECURSIVE r AS (SELECT 1 AS n UNION ALL SELECT n + 1 FROM r) SELECT n FROM r",
    ]
    for sql in bad:
        with pytest.raises(AssertionError):
            assert_guard_shape(sql)


def test_the_largest_query_stays_under_the_node_budget() -> None:
    query = q(
        "locker_utilisation",
        ("site_type", "region", "compartment_size"),
        "2026-01-01",
        "2026-07-01",
        grain="quarter",
        filters=[{"dimension": "region", "op": "in", "values": ["North", "Coast"]}],
    )
    tree = assert_guard_shape(compile_query(query).sql)
    assert len(list(tree.walk())) < 400


def test_rerendered_sql_gives_the_same_rows(tiny: Path) -> None:
    """The guard executes sqlglot's re-rendered text, so that text must mean the same thing."""
    con = duckdb.connect(str(tiny), read_only=True)
    try:
        con.execute("SET TimeZone='UTC'")
        for metric, dims in _all_combinations():
            m = semantic().metric(metric)
            grain = "none" if m.time_mode == "snapshot" else "month"
            sql = compile_query(q(metric, dims, *JAN, grain=grain)).sql
            again = sqlglot.parse_one(sql, read="duckdb").sql(dialect="duckdb")
            assert con.execute(sql).fetchall() == con.execute(again).fetchall(), (metric, dims)
    finally:
        con.close()


def test_user_values_become_literals_never_sql_text(tiny: Path) -> None:
    hostile = "x'; DROP TABLE parcels; --"
    query = q("parcels_deposited", filters=[{"dimension": "carrier", "values": [hostile]}])
    sql = compile_query(query).sql
    trees = sqlglot.parse(sql, read="duckdb")
    assert len(trees) == 1
    literals = [lit.name for lit in trees[0].find_all(exp.Literal) if lit.is_string]  # type: ignore[union-attr]  # parse() may yield None entries, checked above
    assert hostile in literals
    assert run(tiny, query, check_shape=False) == [(0,)]
    assert run(tiny, q("parcels_deposited")) == [(4,)]  # the table is still there


def test_no_placeholder_text_survives_in_the_sql() -> None:
    for m in semantic().metrics:
        sql = compile_query(q(m.id)).sql
        assert ":as_of" not in sql and ":period_end" not in sql and ":from_date" not in sql
        assert "$" not in sql  # sqlglot renders an unbound :name as $name


def test_compiled_query_is_json_serialisable() -> None:
    compiled = compile_query(q("pickup_rate", ("region",), "2026-01-01", "2026-04-01"))
    assert json.loads(compiled.model_dump_json())["metric_ref"]["id"] == "pickup_rate"


def _notes(metric_id: str, start: str, end: str, grain: str) -> list[str]:
    query = MetricQuery.model_validate(
        {
            "metric_id": metric_id,
            "time_range": {"from": start, "to": end, "grain": grain},
        }
    )
    return [n for n in compile_query(query).notes if n.startswith("Partial")]


@pytest.mark.parametrize("metric_id", ["parcels_deposited", "locker_utilisation"])
def test_an_unaligned_month_range_names_its_partial_first_and_last_row(metric_id: str) -> None:
    notes = _notes(metric_id, "2026-02-15", "2026-05-10", "month")
    assert len(notes) == 2
    assert "first row (2026-02-01) covers only 2026-02-15 to 2026-03-01" in notes[0]
    assert "last row (2026-05-01) covers only 2026-05-01 to 2026-05-10" in notes[1]


def test_a_range_inside_one_quarter_names_the_single_partial_row() -> None:
    notes = _notes("parcels_deposited", "2026-02-01", "2026-03-01", "quarter")
    assert len(notes) == 1 and "row for 2026-01-01 covers only 2026-02-01 to 2026-03-01" in notes[0]


@pytest.mark.parametrize(
    ("start", "end", "grain"),
    [
        ("2026-02-01", "2026-05-01", "month"),
        ("2026-01-01", "2026-07-01", "quarter"),
        ("2026-02-15", "2026-02-20", "day"),
        ("2026-02-15", "2026-05-10", "none"),
    ],
)
def test_aligned_ranges_and_other_grains_get_no_partial_note(
    start: str, end: str, grain: str
) -> None:
    assert _notes("parcels_deposited", start, end, grain) == []


def test_a_range_ending_at_the_as_of_date_does_not_repeat_the_cap() -> None:
    """locker_utilisation caps its days at the as-of date; with no range the end is the same date."""
    sql = compile_query(MetricQuery(metric_id="locker_utilisation", dimensions=["region"])).sql
    cap = f"cal.date < CAST('{semantic().as_of}' AS DATE)"
    assert sql.count(cap) == 1, sql


def test_a_range_past_the_as_of_date_names_no_row_that_cannot_exist() -> None:
    assert _notes("locker_utilisation", "2026-10-01", "2026-12-31", "month") == []
    late = _notes("locker_utilisation", "2026-10-15", "2026-12-31", "month")
    assert len(late) == 1 and "2026-10-15" in late[0]
