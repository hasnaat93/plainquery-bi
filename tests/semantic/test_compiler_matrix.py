"""AC4: for every metric and every allowed dimension subset of size 0 to 2, over three time
settings, the compiled SQL passes the real guard and executes through the real engine.

Unlike test_compiler.py (which runs raw DuckDB with a local shape checker), this goes through
`execute_guarded` on a locked-down read-only session, so a guard rejection or an engine refusal
(for example a TIMESTAMPTZ column) fails the test.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from plainquery.config import AGENT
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
