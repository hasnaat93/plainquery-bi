"""AC4 and AC11: a governed result that hits the query limit is marked truncated, and the claim
checker refuses totals over it."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from plainquery.agent.verify import VerifyContext, verify_final
from plainquery.engine import execute_guarded
from plainquery.errors import QueryTimeout
from plainquery.tools import impl
from plainquery.tools.impl import DefaultToolBox
from tests.agent.scripted import answer, claim

DAILY: dict[str, Any] = {
    "metric_id": "parcels_deposited",
    "time_range": {"from": "2025-01-01", "to": "2026-12-01", "grain": "day"},
}


@pytest.fixture
def tb(hosted_db_path: Path) -> DefaultToolBox:
    return DefaultToolBox("governed")


def test_a_cut_at_the_limit_sets_truncated_and_adds_a_note(tb: DefaultToolBox) -> None:
    out = tb.call("run_metric", DAILY)
    assert out.ok and out.output is not None
    assert out.output["row_count"] == 200
    assert out.output["truncated"] is True
    assert any("limit of 200 rows" in n for n in out.output["notes"])
    assert "LIMIT 200" in out.output["sql"]  # the SQL shown is the SQL that produced the rows


def test_the_checker_refuses_a_total_over_a_cut_result(tb: DefaultToolBox) -> None:
    out = tb.call("run_metric", DAILY)
    final = answer(
        "Total across the days is {c1}.",
        [claim("c1", agg={"fn": "sum", "result_id": out.result_id, "column": "parcels_deposited"})],
    )
    res = verify_final(final, tb.store, VerifyContext(question="total parcels per day"))
    assert not res.ok and res.issues[0].code == "bad_ref" and "truncated" in res.issues[0].detail


def test_a_breakdown_with_644_groups_is_truncated(tb: DefaultToolBox) -> None:
    out = tb.call(
        "run_metric",
        {
            "metric_id": "pickup_rate",
            "dimensions": ["carrier", "region"],
            "time_range": {"from": "2025-01-01", "to": "2026-12-01", "grain": "month"},
        },
    )
    assert out.ok and out.output is not None
    assert out.output["row_count"] == 200 and out.output["truncated"] is True


def test_exactly_200_groups_is_not_truncated(tb: DefaultToolBox) -> None:
    out = tb.call(
        "run_metric",
        {
            "metric_id": "parcels_deposited",
            "time_range": {"from": "2025-01-01", "to": "2025-07-20", "grain": "day"},
        },
    )
    assert out.ok and out.output is not None
    assert out.output["row_count"] == 200  # 200 days, one row each
    assert out.output["truncated"] is False
    assert not any("limit of 200 rows" in n for n in out.output["notes"])


def test_a_short_result_runs_one_query_only(
    tb: DefaultToolBox, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    real = execute_guarded

    def counting(sql: str, *a: Any, **k: Any) -> Any:
        calls.append(sql)
        return real(sql, *a, **k)

    monkeypatch.setattr(impl, "execute_guarded", counting)
    out = tb.call("run_metric", {"metric_id": "parcels_deposited", "dimensions": ["region"]})
    assert out.ok and len(calls) == 1


def test_a_probe_that_times_out_is_reported_as_truncated(
    tb: DefaultToolBox, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = execute_guarded
    seen = {"n": 0}

    def flaky(sql: str, *a: Any, **k: Any) -> Any:
        seen["n"] += 1
        if seen["n"] == 2:
            raise QueryTimeout("too slow")
        return real(sql, *a, **k)

    monkeypatch.setattr(impl, "execute_guarded", flaky)
    out = tb.call("run_metric", DAILY)
    assert out.ok and out.output is not None and out.output["truncated"] is True
