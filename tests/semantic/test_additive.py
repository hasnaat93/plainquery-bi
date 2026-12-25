"""Additivity is declared in metrics.yaml and does not change any definition hash."""

from __future__ import annotations

from plainquery.semantic.lint import lint
from plainquery.semantic.loader import additive_over, definition_hash, load_semantic, semantic
from plainquery.semantic.models import MetricDef


def test_every_metric_declares_additivity() -> None:
    assert [m.id for m in semantic().metrics if m.additive is None] == []


def test_declared_values() -> None:
    assert additive_over("parcels_deposited") is True
    assert additive_over("pickup_rate") is False
    assert additive_over("median_dwell_hours") is False
    assert additive_over("lockers_with_deposits") == frozenset({"site_type", "region"})
    assert additive_over("lockers_in_service") == frozenset({"site_type", "region"})


def test_an_undeclared_metric_adds_up_only_when_it_is_a_count() -> None:
    assert additive_over("no_such_metric", "count") is True
    assert additive_over("no_such_metric", "ratio") is False


def test_the_field_is_not_part_of_the_definition_hash() -> None:
    model = load_semantic()
    m = model.metric("pickup_rate")
    before = definition_hash(m, model)
    changed = m.model_copy(update={"additive": True})
    assert isinstance(changed, MetricDef) and changed.additive is True
    assert definition_hash(changed, model) == before


def test_lint_rejects_a_ratio_declared_additive() -> None:
    model = load_semantic()
    model.metric("pickup_rate").additive = True
    assert "bad_additive" in {i.code for i in lint(model, check_gold=False)}


def test_lint_rejects_an_unknown_dimension_in_additive() -> None:
    model = load_semantic()
    model.metric("lockers_with_deposits").additive = ["site_type", "planet"]
    assert "bad_additive" in {i.code for i in lint(model, check_gold=False)}
