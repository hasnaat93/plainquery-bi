"""AC3, guard-backed half: every metric's compiled SQL, including the template metric with sample
typed parameters, goes through the REAL guard in `plainquery lint`.

tests/semantic/test_lint_basic.py covers the checks that need no guard and fakes one guard
rejection. Here nothing about the guard is faked: a deliberately broken copy of the model makes the
real guard say no, and lint must report it. Every test uses check_gold=False or its own gold file,
so a gold.yaml that is being written elsewhere cannot make these fail.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
import yaml

from plainquery import config
from plainquery.guard import check as guard_check
from plainquery.guard.reasons import GuardResult
from plainquery.semantic.lint import LintIssue, lint, skipped_checks
from plainquery.semantic.loader import load_semantic
from plainquery.semantic.models import MetricFilter, SemanticModel


def broken(change: Callable[[SemanticModel], None]) -> list[LintIssue]:
    model = load_semantic()  # a fresh copy, not the cached one
    change(model)
    return lint(model, check_gold=False)


def guard_issues(issues: list[LintIssue]) -> list[LintIssue]:
    return [i for i in issues if i.code == "guard_rejects_compiled_sql"]


def errors(issues: list[LintIssue]) -> list[LintIssue]:
    return [i for i in issues if i.severity == "error"]


# ---- the real file ------------------------------------------------------------------------------
def test_ac03_real_metrics_file_passes_every_check_including_the_guard() -> None:
    issues = lint(check_gold=False)
    assert issues == []
    assert not [s for s in skipped_checks(check_gold=False)]


def test_ac03_every_metric_is_run_through_the_real_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    real = guard_check.check_sql

    def spy(sql: str, *args: object, **kwargs: object) -> GuardResult:
        seen.append(sql)
        result = real(sql, *args, **kwargs)  # type: ignore[arg-type]  # forwarded unchanged to the real check
        assert result.ok, [r.message for r in result.reasons]
        return result

    monkeypatch.setattr(guard_check, "check_sql", spy)
    model = load_semantic()
    assert lint(model, check_gold=False) == []
    assert len(model.metrics) == 8
    # Per metric at least: no-dimension sample with a range, no range at all, and one query per
    # dimension. So the guard saw many more statements than metrics.
    assert len(seen) >= len(model.metrics) * 2 + sum(len(m.dimensions) for m in model.metrics)
    # No unbound parameter reaches the guard; dates arrive as typed literals.
    assert not any(":from_date" in s or ":to_date" in s or ":as_of" in s for s in seen)
    template_sql = [s for s in seen if "calendar" in s and "compartments" in s]
    assert template_sql, "the template metric was not guarded"
    assert all("CAST('2026-" in s and "AS DATE)" in s for s in template_sql[:1])
    # The statement without a time range uses the data window start and the as-of date.
    assert any(
        "CAST('2025-01-01' AS DATE)" in s and "CAST('2026-12-01' AS DATE)" in s
        for s in template_sql
    )


# ---- a real guard rejection makes lint fail, per fragment kind ----------------------------------
def test_ac03_a_clock_function_in_a_simple_metric_expression_is_found() -> None:
    def change(m: SemanticModel) -> None:
        m.metric("parcels_deposited").expression = "count(*) + 0 * extract(year FROM now())"

    found = guard_issues(broken(change))
    assert found and {i.where for i in found} == {"metric:parcels_deposited"}
    assert any(i.message.startswith("nondeterministic_time") for i in found)


def test_ac03_a_clock_function_in_a_default_filter_hits_every_metric_that_uses_it() -> None:
    def change(m: SemanticModel) -> None:
        m.default_filters[
            "exclude_test_sites"
        ].predicate = "s.is_test = FALSE AND now() IS NOT NULL"

    found = guard_issues(broken(change))
    metrics_with_filter = {
        m.id for m in load_semantic().metrics if "exclude_test_sites" in m.filters
    }
    assert (
        metrics_with_filter
        and {i.where.removeprefix("metric:") for i in found} == metrics_with_filter
    )


def test_ac03_a_metric_local_filter_is_checked_too() -> None:
    def change(m: SemanticModel) -> None:
        m.metric("pickup_rate").filters.append(
            MetricFilter(name="clock", predicate="p.expiry_at <= now()", reason="r")
        )

    found = guard_issues(broken(change))
    assert [i.where for i in found] == ["metric:pickup_rate"]


def test_ac03_a_dimension_expression_is_checked_when_the_metric_uses_it() -> None:
    def change(m: SemanticModel) -> None:
        m.dimensions["carrier"].expression = "concat(c.carrier_name, CAST(random() AS VARCHAR))"

    found = guard_issues(broken(change))
    assert found
    assert {i.where for i in found} <= {
        f"metric:{x.id}" for x in load_semantic().metrics if "carrier" in x.dimensions
    }
    assert any("random" in i.message or "function" in i.message for i in found)


def test_ac03_the_template_fragment_is_checked_with_sample_parameters() -> None:
    def change(m: SemanticModel) -> None:
        t = m.metric("locker_utilisation").template
        assert t is not None
        t.from_sql = t.from_sql.replace(
            "cal.date < :as_of)", "cal.date < :as_of AND now() IS NOT NULL)"
        )

    found = guard_issues(broken(change))
    assert [i.where for i in found] == ["metric:locker_utilisation"]
    assert found[0].message.startswith("nondeterministic_time")


def test_ac03_the_template_expression_is_checked() -> None:
    def change(m: SemanticModel) -> None:
        m.metric(
            "locker_utilisation"
        ).expression = "CAST(count(*) AS DOUBLE) / nullif(count(read_text('x.txt')), 0)"

    found = guard_issues(broken(change))
    assert found and found[0].where == "metric:locker_utilisation"


def test_ac03_a_join_that_breaks_the_guard_shape_rules_is_found() -> None:
    """An ON condition that does not compare both sides multiplies rows. The guard says so."""

    def change(m: SemanticModel) -> None:
        t = m.metric("locker_utilisation").template
        assert t is not None
        t.from_sql = t.from_sql.replace(
            "JOIN sites s ON s.site_id = l.site_id", "JOIN sites s ON 1 = 1"
        )

    found = guard_issues(broken(change))
    assert [i.where for i in found] == ["metric:locker_utilisation"]
    assert found[0].message.startswith("cartesian_join")


def test_each_distinct_rejection_is_reported_once_per_metric() -> None:
    def change(m: SemanticModel) -> None:
        m.metric("parcels_deposited").expression = "count(*) + 0 * extract(year FROM now())"

    found = guard_issues(broken(change))
    keys = [(i.where, i.message.split(":")[0]) for i in found]
    assert len(keys) == len(set(keys))


def test_the_guard_checks_are_skipped_when_a_fragment_does_not_parse() -> None:
    """A sound model is a precondition for compiling. The parse error is reported, once."""

    def change(m: SemanticModel) -> None:
        m.dimensions["region"].expression = "s.region +* ("

    issues = broken(change)
    assert {i.code for i in errors(issues)} == {"sql_parse_error"}
    assert guard_issues(issues) == []


# ---- gold coverage, with the file that exists or not --------------------------------------------
def write_gold(path: Path, metric_ids: list[str]) -> Path:
    cases = [
        {
            "id": f"G-{i}",
            "category": "single_metric",
            "question": "q",
            "metric_query": {"metric_id": mid},
        }
        for i, mid in enumerate(metric_ids)
    ]
    path.write_text(yaml.safe_dump({"version": 1, "cases": cases}), encoding="utf-8")
    return path


def test_ac03_without_a_gold_file_lint_warns_in_the_skipped_list_and_does_not_fail(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(config, "GOLD_YAML", tmp_path / "gold.yaml")
    issues = lint()
    assert errors(issues) == []
    skipped = skipped_checks()
    assert len(skipped) == 1 and "gold" in skipped[0] and "does not exist" in skipped[0]


def test_ac03_a_gold_file_that_covers_all_eight_metrics_passes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ids = load_semantic().metric_ids()
    monkeypatch.setattr(config, "GOLD_YAML", write_gold(tmp_path / "gold.yaml", ids))
    assert lint() == []
    assert skipped_checks() == []


def test_ac03_each_uncovered_metric_is_one_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ids = load_semantic().metric_ids()
    left_out = ids[3]
    monkeypatch.setattr(
        config, "GOLD_YAML", write_gold(tmp_path / "gold.yaml", [i for i in ids if i != left_out])
    )
    found = [i for i in lint() if i.code == "no_gold_case"]
    assert [(i.severity, i.where) for i in found] == [("error", f"metric:{left_out}")]


def test_ac03_the_real_gold_file_covers_every_metric_when_it_exists() -> None:
    if not config.GOLD_YAML.exists():
        pytest.skip("evals/gold.yaml has not been written yet")
    assert [i for i in lint() if i.code == "no_gold_case"] == []
