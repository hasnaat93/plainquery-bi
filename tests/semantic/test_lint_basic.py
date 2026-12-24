"""Lint tests (the checks that need no guard). Each check is proven by breaking a copy of the real
model in one way and expecting exactly that code."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from plainquery import config
from plainquery.cli import main
from plainquery.commands import lint as lint_command
from plainquery.semantic.lint import LintIssue, lint, skipped_checks
from plainquery.semantic.loader import load_semantic
from plainquery.semantic.models import DimensionDef, MetricFilter, SemanticModel


def broken(change: Callable[[SemanticModel], None]) -> list[LintIssue]:
    model = load_semantic()  # a fresh copy each time, not the cached one
    change(model)
    return lint(model, check_gold=False)


def codes(issues: list[LintIssue]) -> set[str]:
    return {i.code for i in issues if i.severity == "error"}


def test_the_real_file_lints_clean() -> None:
    issues = lint(check_gold=False)
    assert [i for i in issues if i.severity == "error"] == []
    assert [i for i in issues if i.severity == "warning"] == []


def test_guard_backed_checks_run_and_are_not_reported_as_skipped() -> None:
    assert not any("guard" in s for s in skipped_checks())


def test_a_guard_rejection_of_compiled_sql_is_a_lint_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plainquery.guard import check as guard_check
    from plainquery.guard.reasons import GuardResult, Reason, ReasonCode

    def reject(sql: str, *args: object, **kwargs: object) -> GuardResult:
        reason = Reason(code=ReasonCode.FUNCTION_NOT_ALLOWED, message="nope", fragment=None)
        return GuardResult(ok=False, reasons=[reason])

    monkeypatch.setattr(guard_check, "check_sql", reject)
    found = [i for i in lint(check_gold=False) if i.code == "guard_rejects_compiled_sql"]
    assert {i.where for i in found} >= {"metric:pickup_rate", "metric:locker_utilisation"}


def test_duplicate_metric_id() -> None:
    def change(m: SemanticModel) -> None:
        m.metrics.append(m.metrics[0].model_copy(deep=True))

    assert "duplicate_metric_id" in codes(broken(change))


@pytest.mark.parametrize("field", ["owner", "grain", "description", "name"])
def test_missing_required_text(field: str) -> None:
    def change(m: SemanticModel) -> None:
        setattr(m.metric("pickup_rate"), field, "  ")

    assert "missing_field" in codes(broken(change))


def test_unknown_and_internal_dimensions() -> None:
    def unknown(m: SemanticModel) -> None:
        m.metric("pickup_rate").dimensions.append("zone")

    def internal(m: SemanticModel) -> None:
        m.metric("pickup_rate").dimensions.append("local_deposit_date")

    assert "dangling_reference" in codes(broken(unknown))
    assert "dangling_reference" in codes(broken(internal))


@pytest.mark.parametrize("word", ["month", "quarter", "day"])
def test_time_words_are_not_dimensions(word: str) -> None:
    def as_metric_dimension(m: SemanticModel) -> None:
        m.dimensions[word] = DimensionDef(label=word, expression="s.region", requires=["s"])
        m.metric("pickup_rate").dimensions.append(word)

    issues = broken(as_metric_dimension)
    assert "time_as_dimension" in codes(issues)
    assert {i.where for i in issues if i.code == "time_as_dimension"} >= {
        "metric:pickup_rate",
        f"dimension:{word}",
    }


def test_unknown_default_filter() -> None:
    def change(m: SemanticModel) -> None:
        m.metric("pickup_rate").filters.append("no_such_filter")

    assert "dangling_reference" in codes(broken(change))


def test_duplicate_filter_in_one_metric() -> None:
    def change(m: SemanticModel) -> None:
        m.metric("pickup_rate").filters.append("exclude_test_sites")

    assert "duplicate_filter" in codes(broken(change))


def test_sql_that_does_not_parse() -> None:
    def change(m: SemanticModel) -> None:
        m.dimensions["region"].expression = "s.region +* ("

    assert "sql_parse_error" in codes(broken(change))


def test_unknown_column_is_found_by_compiling_against_schema_yaml() -> None:
    def change(m: SemanticModel) -> None:
        m.metric("parcels_deposited").expression = "count(p.parcel_no)"

    issues = broken(change)
    assert "unknown_column" in codes(issues)
    assert any("parcel_no" in i.message for i in issues)


def test_unknown_table_is_found() -> None:
    def change(m: SemanticModel) -> None:
        m.bases["parcels"].joins["s"] = "JOIN sitez s ON s.site_id = p.site_id"

    assert "unknown_table" in codes(broken(change))


def test_a_column_the_schema_does_not_list_for_the_table() -> None:
    def change(m: SemanticModel) -> None:
        m.dimensions["region"].expression = "p.region"  # region lives on sites
        m.dimensions["region"].requires = ["p"]

    assert "unknown_column" in codes(broken(change))


def test_restricted_column_is_named() -> None:
    def change(m: SemanticModel) -> None:
        m.dimensions["carrier"].expression = "p.recipient_hash"
        m.dimensions["carrier"].requires = ["p"]

    issues = broken(change)
    assert "restricted_column" in codes(issues)
    assert any("recipient_hash" in i.message for i in issues)


def test_declared_requires_must_match_the_expression() -> None:
    def change(m: SemanticModel) -> None:
        m.dimensions["site_type"].requires = ["s", "c"]

    assert "requires_mismatch" in codes(broken(change))


def test_unknown_parameter_in_a_simple_fragment() -> None:
    def change(m: SemanticModel) -> None:
        m.metric("pickup_rate").filters[-1] = MetricFilter(
            name="resolved_parcels_only", predicate="p.expiry_at <= :cutoff", reason="r"
        )

    assert "unknown_parameter" in codes(broken(change))


def test_template_parameters_must_be_declared_and_used() -> None:
    def undeclared(m: SemanticModel) -> None:
        t = m.metric("locker_utilisation").template
        assert t is not None
        t.params = [p for p in t.params if p.name != "to_date"]

    def unused(m: SemanticModel) -> None:
        t = m.metric("locker_utilisation").template
        assert t is not None
        t.from_sql = t.from_sql.replace("cal.date < :as_of", "cal.date < :to_date")

    def renamed(m: SemanticModel) -> None:
        t = m.metric("locker_utilisation").template
        assert t is not None
        t.params[0].name = "since"
        t.from_sql = t.from_sql.replace(":from_date", ":since")

    assert "undeclared_parameter" in codes(broken(undeclared))
    assert "unused_parameter" in codes(broken(unused))
    assert "unknown_parameter" in codes(broken(renamed))


def test_template_that_does_not_parse() -> None:
    def change(m: SemanticModel) -> None:
        t = m.metric("locker_utilisation").template
        assert t is not None
        t.from_sql = t.from_sql + " JOIN ON"

    assert "sql_parse_error" in codes(broken(change))


def test_time_zone_literal_must_match_the_model() -> None:
    def change(m: SemanticModel) -> None:
        m.dimensions[
            "local_deposit_date"
        ].expression = "CAST(timezone('Europe/Paris', timezone('UTC', p.deposited_at)) AS DATE)"

    assert "timezone_mismatch" in codes(broken(change))


def test_synonym_collision_and_shadowed_ambiguity_word() -> None:
    def collide(m: SemanticModel) -> None:
        m.metric("return_rate").synonyms.append("pickup")

    def shadow(m: SemanticModel) -> None:
        m.metric("parcels_deposited").synonyms.append("volume")

    assert "synonym_collision" in codes(broken(collide))
    assert "ambiguity_shadowed" in codes(broken(shadow))


def test_ambiguity_needs_real_metrics_and_two_options() -> None:
    def change(m: SemanticModel) -> None:
        m.ambiguity[0].options[0].metric_id = "ghost"

    issues = broken(change)
    assert "unknown_metric" in codes(issues) or "dangling_reference" in codes(issues)

    def single(m: SemanticModel) -> None:
        m.ambiguity[0].options[1].metric_id = m.ambiguity[0].options[0].metric_id

    assert "too_few_options" in codes(broken(single))


def test_a_model_that_cannot_load_is_reported_not_raised(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from plainquery.semantic import lint as lint_module

    bad = tmp_path / "metrics.yaml"
    bad.write_text("version: 1\n", encoding="utf-8")
    monkeypatch.setattr(config, "METRICS_YAML", bad)
    monkeypatch.setattr(lint_module, "semantic", lambda: load_semantic(bad))
    issues = lint()
    assert [i.code for i in issues] == ["invalid_semantic_model"]


def test_every_metric_needs_a_gold_case_when_gold_exists(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    gold = tmp_path / "gold.yaml"
    gold.write_text(
        "version: 1\ncases:\n"
        "  - {id: A, category: single, question: q, metric_query: {metric_id: pickup_rate}}\n"
        "  - {id: B, category: ambiguous, question: q, gold_metric_ids: [lockers_in_service]}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(config, "GOLD_YAML", gold)
    missing = {i.where for i in lint() if i.code == "no_gold_case"}
    assert "metric:pickup_rate" not in missing and "metric:lockers_in_service" not in missing
    assert "metric:return_rate" in missing and len(missing) == 6
    monkeypatch.setattr(config, "GOLD_YAML", tmp_path / "absent.yaml")
    assert [i for i in lint() if i.code == "no_gold_case"] == []
    assert any("gold" in s for s in skipped_checks())


def test_command_exits_zero_on_the_real_file(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["lint"]) == 0
    out = capsys.readouterr().out
    assert "0 error(s)" in out
    assert "SKIPPED compiled SQL" not in out


def test_command_exits_one_and_prints_the_issue(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    issue = LintIssue(severity="error", code="demo_error", where="metric:x", message="broken")
    monkeypatch.setattr(lint_command, "lint", lambda **_: [issue])
    assert main(["lint"]) == 1
    out = capsys.readouterr().out
    assert "ERROR" in out and "demo_error" in out and "metric:x: broken" in out
    assert "1 error(s)" in out
    warn = LintIssue(severity="warning", code="w", where="x", message="m")
    monkeypatch.setattr(lint_command, "lint", lambda **_: [warn])
    assert main(["lint"]) == 0
