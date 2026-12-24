"""AC4: for every metric and every allowed dimension subset of size 0 to 2, over three time
settings, the compiled SQL passes the real guard and executes through the real engine.

Unlike test_compiler.py (which runs raw DuckDB with a local shape checker), this goes through
`execute_guarded` on a locked-down read-only session, so a guard rejection or an engine refusal
(for example a TIMESTAMPTZ column) fails the test.

Three parts: the whole matrix on the small fixture database (fast); the same queries on the
fixture that has `recipient_hash` filled, to prove no result cell holds a pseudonymous value
(AC7 d); and a smaller matrix plus the utilisation timings on the real hosted data (heavy).
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from plainquery.config import AGENT, LIVE
from plainquery.engine import Database, execute_guarded
from plainquery.guard.check import check_sql
from plainquery.semantic.compiler import compile_query
from plainquery.semantic.contracts import MetricQuery
from plainquery.semantic.loader import semantic
from tests.engine.helpers import copy_db


@pytest.fixture(scope="module")
def db(tiny_db_path: Path, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Database]:
    database = Database(copy_db(tiny_db_path, tmp_path_factory.mktemp("matrix")))
    try:
        yield database
    finally:
        database.close()


@pytest.fixture(scope="module")
def full_db(
    tiny_full_db_path: Path, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[Database]:
    database = Database(copy_db(tiny_full_db_path, tmp_path_factory.mktemp("matrix-full")))
    try:
        yield database
    finally:
        database.close()


def _queries() -> list[tuple[str, MetricQuery]]:
    out: list[tuple[str, MetricQuery]] = []
    for m in semantic().metrics:
        dims = m.dimensions
        subsets: list[tuple[str, ...]] = [()]
        subsets += [(a,) for a in dims]
        subsets += [(a, b) for i, a in enumerate(dims) for b in dims[i + 1 :]]
        grains = ["none"] if m.time_mode == "snapshot" else ["none", "day", "month", "quarter"]
        for sub in subsets:
            ranges: list[dict[str, Any] | None] = [None]
            ranges += [{"from": "2026-01-01", "to": "2026-04-01", "grain": g} for g in grains]
            for tr in ranges:
                data: dict[str, Any] = {"metric_id": m.id, "dimensions": list(sub)}
                if tr is not None:
                    data["time_range"] = tr
                grain = tr["grain"] if tr else "no-range"
                out.append(
                    (f"{m.id}|{'+'.join(sub) or '-'}|{grain}", MetricQuery.model_validate(data))
                )
    return out


QUERIES = _queries()


def test_the_matrix_is_not_empty_and_covers_every_metric() -> None:
    assert len(QUERIES) >= 300
    assert {key.split("|")[0] for key, _ in QUERIES} == {m.id for m in semantic().metrics}


@pytest.mark.parametrize(("key", "query"), QUERIES, ids=[k for k, _ in QUERIES])
def test_ac04_compiled_query_passes_the_guard_and_executes(
    db: Database, key: str, query: MetricQuery
) -> None:
    compiled = compile_query(query)
    verdict = check_sql(compiled.sql, AGENT)
    assert verdict.ok, [(r.code.value, r.message) for r in verdict.reasons]
    result = execute_guarded(compiled.sql, AGENT, db=db).result
    assert [c.name for c in result.columns] == [c.name for c in compiled.columns]


def test_ac07_no_matrix_result_holds_a_pseudonymous_value(full_db: Database) -> None:
    """The same queries on the build that has recipient_hash return aggregates only."""
    seen = 0
    for key, query in QUERIES:
        rows = execute_guarded(compile_query(query).sql, AGENT, db=full_db).result.rows
        assert "hash-" not in str(rows), key
        seen += len(rows)
    assert seen > 0


# ---- real data (heavy) ------------------------------------------------------------------------

Q3 = {"from": "2026-07-01", "to": "2026-10-01"}


def _real_data_queries() -> list[tuple[str, MetricQuery]]:
    out: list[tuple[str, MetricQuery]] = []
    for m in semantic().metrics:
        grains = ["none"] if m.time_mode == "snapshot" else ["none", "month"]
        for dims in [(), *[(d,) for d in m.dimensions]]:
            for grain in grains:
                data: dict[str, Any] = {"metric_id": m.id, "dimensions": list(dims)}
                if m.time_mode != "snapshot" or grain == "none":
                    data["time_range"] = {**Q3, "grain": grain}
                out.append(
                    (f"{m.id}|{'+'.join(dims) or '-'}|Q3-{grain}", MetricQuery.model_validate(data))
                )
    return out


REAL = _real_data_queries()


@pytest.mark.heavy
@pytest.mark.parametrize(("key", "query"), REAL, ids=[k for k, _ in REAL])
def test_ac04_compiled_queries_run_on_the_hosted_data_within_the_live_limits(
    hosted_db_path: Path, key: str, query: MetricQuery
) -> None:
    compiled = compile_query(query)
    result = execute_guarded(compiled.sql, LIVE).result  # the 3 s live timeout would raise
    assert not result.truncated
    assert [c.name for c in result.columns] == [c.name for c in compiled.columns]
    assert result.row_count >= 1


@pytest.mark.heavy
def test_locker_utilisation_stays_fast_on_the_hosted_data(hosted_db_path: Path) -> None:
    """A quarter and a 6-month trend must finish inside the live timeout (3 s), and the whole
    range inside the agent timeout (5 s). The limits are the product's own: a slower query raises
    QueryTimeout, so there is no separate wall-clock assert that could flake on a busy machine."""
    import time

    def timed(data: dict[str, Any], profile: Any) -> float:
        query = MetricQuery.model_validate({"metric_id": "locker_utilisation", **data})
        started = time.perf_counter()
        result = execute_guarded(compile_query(query).sql, profile).result
        assert result.row_count >= 1
        return time.perf_counter() - started

    quarter = timed({"time_range": {**Q3, "grain": "none"}}, LIVE)
    trend = timed(
        {"time_range": {"from": "2026-06-01", "to": "2026-12-01", "grain": "month"}}, LIVE
    )
    everything = timed({"dimensions": ["region"]}, AGENT)
    print(
        f"utilisation: quarter {quarter:.2f} s, 6-month trend {trend:.2f} s, all data {everything:.2f} s"
    )
