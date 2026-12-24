"""Differential test of the compiler: for many metric queries on the real hosted data, the compiled
result equals the result of a second, hand-written query built here in plain SQL.

The gold set (evals/gold.yaml) holds 17 such pairs. This file widens the check to every metric,
every single dimension, a few pairs, and three time settings, so a definition that is wrong only
for one dimension or one grain is still caught. The reference builders below are written from
docs/brief.md and use their own aliases and predicates, not the strings of semantic/metrics.yaml.
"""

from __future__ import annotations

from datetime import date, timedelta
from itertools import combinations
from pathlib import Path
from typing import Any

import pytest

from evals.scoring import result_sets_equal
from plainquery.config import AS_OF, EVAL
from plainquery.engine import execute_guarded
from plainquery.eval_models import GoldCase
from plainquery.semantic.compiler import compile_query
from plainquery.semantic.contracts import MetricQuery
from plainquery.semantic.loader import semantic

LOCAL = "CAST(timezone('Europe/Dublin', timezone('UTC', {col})) AS DATE)"
DATA_START = date(2025, 1, 1)
PARCEL_DIMS = {
    "site_type": "st.site_type",
    "region": "st.region",
    "carrier": "ca.carrier_name",
    "parcel_size": "par.parcel_size",
    "compartment_size": "cp.size",
}
ROOM_DIMS = {"site_type": "st.site_type", "region": "st.region", "compartment_size": "cp.size"}
PARCEL_VALUE = {
    "parcels_deposited": ("count(*)", ""),
    "parcels_collected": ("count(collected_at)", ""),
    "pickup_rate": (
        "count(collected_at) * 1.0 / count(*)",
        f"AND expiry_at <= TIMESTAMP '{AS_OF} 00:00:00'",
    ),
    "return_rate": (
        "count(returned_at) * 1.0 / count(*)",
        f"AND expiry_at <= TIMESTAMP '{AS_OF} 00:00:00'",
    ),
    "median_dwell_hours": (
        "quantile_cont((epoch(collected_at) - epoch(deposited_at)) / 3600.0, 0.5)",
        "AND collected_at IS NOT NULL",
    ),
    "lockers_with_deposits": ("count(DISTINCT locker_id)", ""),
}


def period_sql(column: str, grain: str) -> str:
    return column if grain == "day" else f"CAST(date_trunc('{grain}', {column}) AS DATE)"


def parcel_reference(q: MetricQuery) -> str:
    value, extra = PARCEL_VALUE[q.metric_id]
    grain = q.time_range.grain if q.time_range else "none"
    selected = ", ".join(f"{PARCEL_DIMS[d]} AS {d}" for d in q.dimensions)
    where = ""
    if q.time_range:
        where = f"WHERE local_day >= DATE '{q.time_range.from_}' AND local_day < DATE '{q.time_range.to}'"
    outer = [period_sql("local_day", grain) + " AS period"] if grain != "none" else []
    outer += [*q.dimensions, f"{value} AS v"]
    group = ([period_sql("local_day", grain)] if grain != "none" else []) + list(q.dimensions)
    return (
        "WITH facts AS ("
        f" SELECT {LOCAL.format(col='par.deposited_at')} AS local_day, par.collected_at AS collected_at,"
        " par.returned_at AS returned_at, par.deposited_at AS deposited_at, par.expiry_at AS expiry_at,"
        f" cp.locker_id AS locker_id{', ' + selected if selected else ''}"
        " FROM parcels par JOIN sites st ON st.site_id = par.site_id"
        " JOIN carriers ca ON ca.carrier_id = par.carrier_id"
        " JOIN compartments cp ON cp.compartment_id = par.compartment_id"
        f" WHERE NOT st.is_test AND par.redelivery_of IS NULL {extra}"
        f") SELECT {', '.join(outer)} FROM facts {where}"
        + (f" GROUP BY {', '.join(group)}" if group else "")
    )


def utilisation_reference(q: MetricQuery) -> str:
    tr = q.time_range
    start = tr.from_ if tr else DATA_START
    end = tr.to if tr else AS_OF
    grain = tr.grain if tr else "none"
    room_dims = "".join(f", {ROOM_DIMS[d]} AS {d}" for d in q.dimensions)
    carried = "".join(f", r.{d} AS {d}" for d in q.dimensions)
    bucket = period_sql("i.day", grain)
    keys = ([bucket] if grain != "none" else []) + list(q.dimensions)
    outer = ([f"{bucket} AS period"] if grain != "none" else []) + list(q.dimensions)
    outer.append("sum(CASE WHEN o.compartment_id IS NULL THEN 0 ELSE 1 END) * 1.0 / count(*) AS v")
    first_day = LOCAL.format(col="deposited_at")
    last_day = LOCAL.format(col="coalesce(collected_at, returned_at)")
    return (
        "WITH days AS (SELECT date AS day FROM calendar"
        f" WHERE date >= DATE '{start}' AND date < DATE '{end}' AND date < DATE '{AS_OF}'),"
        " rooms AS (SELECT cp.compartment_id AS compartment_id, lk.installed_on AS installed_on,"
        f" lk.decommissioned_on AS decommissioned_on{room_dims}"
        " FROM compartments cp JOIN lockers lk ON lk.locker_id = cp.locker_id"
        " JOIN sites st ON st.site_id = lk.site_id WHERE NOT st.is_test),"
        f" in_service AS (SELECT d.day AS day, r.compartment_id AS compartment_id{carried}"
        " FROM days d JOIN rooms r ON r.installed_on <= d.day"
        " AND coalesce(r.decommissioned_on, DATE '9999-12-31') > d.day),"
        f" stays AS (SELECT compartment_id, {first_day} AS first_day, {last_day} AS last_day"
        " FROM parcels),"
        " occupied AS (SELECT DISTINCT i.day AS day, i.compartment_id AS compartment_id"
        " FROM in_service i JOIN stays sy ON sy.compartment_id = i.compartment_id"
        " AND sy.first_day <= i.day AND coalesce(sy.last_day, DATE '9999-12-31') >= i.day)"
        f" SELECT {', '.join(outer)}"
        " FROM in_service i LEFT JOIN occupied o"
        " ON o.day = i.day AND o.compartment_id = i.compartment_id"
        + (f" GROUP BY {', '.join(keys)}" if keys else "")
    )


def in_service_reference(q: MetricQuery) -> str:
    tr = q.time_range
    end = tr.to if tr else AS_OF
    last_day = min(end - timedelta(days=1), AS_OF - timedelta(days=1))
    selected = "".join(f"st.{d} AS {d}, " for d in q.dimensions)
    return (
        f"SELECT {selected}count(*) AS v FROM lockers lk JOIN sites st ON st.site_id = lk.site_id"
        f" WHERE NOT st.is_test AND lk.installed_on <= DATE '{last_day}'"
        f" AND coalesce(lk.decommissioned_on, DATE '9999-12-31') > DATE '{last_day}'"
        + (" GROUP BY " + ", ".join(f"st.{d}" for d in q.dimensions) if q.dimensions else "")
    )


def reference_sql(q: MetricQuery) -> str:
    if q.metric_id == "locker_utilisation":
        return utilisation_reference(q)
    if q.metric_id == "lockers_in_service":
        return in_service_reference(q)
    return parcel_reference(q)


def build_queries() -> list[tuple[str, MetricQuery]]:
    out: list[tuple[str, MetricQuery]] = []
    q3 = {"from": "2026-07-01", "to": "2026-10-01"}
    for m in semantic().metrics:
        dims = m.dimensions
        subsets: list[tuple[str, ...]] = [(), *[(d,) for d in dims]]
        subsets += list(combinations(dims, 2))[:3]
        for sub in subsets:
            for label, tr in (
                ("all", None),
                ("q3", {**q3, "grain": "none"}),
                ("q3-month", {**q3, "grain": "month"}),
                ("h1-quarter", {"from": "2026-01-01", "to": "2026-07-01", "grain": "quarter"}),
            ):
                if m.time_mode == "snapshot" and tr is not None and tr["grain"] != "none":
                    continue
                if m.id == "locker_utilisation" and label == "all" and len(sub) > 1:
                    continue  # the longest case, covered with one dimension
                data: dict[str, Any] = {"metric_id": m.id, "dimensions": list(sub)}
                if tr is not None:
                    data["time_range"] = tr
                out.append(
                    (f"{m.id}|{'+'.join(sub) or '-'}|{label}", MetricQuery.model_validate(data))
                )
    return out


QUERIES = build_queries()
CASE = GoldCase(id="DIFF", category="single_metric", question="differential")


def test_the_differential_set_covers_every_metric_and_dimension() -> None:
    assert {k.split("|")[0] for k, _ in QUERIES} == set(semantic().metric_ids())
    covered = {(q.metric_id, d) for _, q in QUERIES for d in q.dimensions}
    expected = {(m.id, d) for m in semantic().metrics for d in m.dimensions}
    assert covered == expected
    assert len(QUERIES) > 150


@pytest.mark.heavy
@pytest.mark.parametrize(("key", "query"), QUERIES, ids=[k for k, _ in QUERIES])
def test_ac05_compiled_result_equals_an_independent_query(
    hosted_db_path: Path, key: str, query: MetricQuery
) -> None:
    want = execute_guarded(reference_sql(query), EVAL).result
    got = execute_guarded(compile_query(query).sql, EVAL).result
    assert want.row_count >= 1
    score = result_sets_equal(want, got, CASE)
    assert score.passed, f"{key}: {score.reason}"
