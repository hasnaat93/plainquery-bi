"""Loader tests: the YAML parses once, references resolve, hashes are stable and meaningful."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from plainquery import config
from plainquery.errors import SemanticError
from plainquery.semantic.loader import (
    definition_hash,
    describe_metric,
    list_metric_summaries,
    load_semantic,
    metric_ref,
    semantic,
)
from plainquery.semantic.models import SemanticModel

METRIC_IDS = [
    "parcels_deposited",
    "parcels_collected",
    "pickup_rate",
    "return_rate",
    "median_dwell_hours",
    "locker_utilisation",
    "lockers_in_service",
    "lockers_with_deposits",
]


def fresh() -> SemanticModel:
    return load_semantic()


def test_semantic_is_parsed_once() -> None:
    assert semantic() is semantic()


def test_the_eight_metrics_and_header() -> None:
    model = semantic()
    assert model.metric_ids() == METRIC_IDS
    assert str(model.as_of) == "2026-12-01" and model.as_of == config.AS_OF
    assert model.timezone == config.SITE_TIMEZONE == "Europe/Dublin"
    assert set(model.default_filters) == {"exclude_test_sites", "original_deliveries_only"}
    for f in model.default_filters.values():
        assert f.predicate and f.reason


def test_every_metric_has_owner_grain_unit_and_caveats() -> None:
    for m in semantic().metrics:
        assert m.owner and m.grain and m.description and m.version >= 1
        assert m.unit in ("ratio", "count", "hours")
        assert m.caveats and m.synonyms
    units = {m.id: m.unit for m in semantic().metrics}
    assert units["pickup_rate"] == "ratio" and units["median_dwell_hours"] == "hours"
    assert units["parcels_deposited"] == "count"


def test_labels_follow_the_brief() -> None:
    names = {m.id: m.name for m in semantic().metrics}
    assert names["pickup_rate"] == "Pickup rate"
    assert names["return_rate"] == "Return-to-carrier rate"


def test_time_words_are_never_dimensions() -> None:
    model = semantic()
    for m in model.metrics:
        assert not {"day", "week", "month", "quarter", "year", "period"} & set(m.dimensions)
        for d in m.dimensions:
            assert not model.dimensions[d].internal
    assert not {"day", "month", "quarter"} & set(model.dimensions)


def test_only_one_template_metric() -> None:
    templates = [m.id for m in semantic().metrics if m.kind == "template"]
    assert templates == ["locker_utilisation"]
    t = semantic().metric("locker_utilisation").template
    assert t is not None and {p.name for p in t.params} == {"from_date", "to_date", "as_of"}
    assert all(p.type == "date" for p in t.params)


def test_summaries_list_all_metrics_with_their_dimensions() -> None:
    summaries = list_metric_summaries()
    assert [s.id for s in summaries] == METRIC_IDS
    by_id = {s.id: s for s in summaries}
    assert by_id["lockers_in_service"].dimensions == ["site_type", "region"]
    assert "compartment_size" in by_id["pickup_rate"].dimensions


def test_describe_metric_shows_definition_filters_and_hash() -> None:
    d = describe_metric("pickup_rate")
    assert d.ref.id == "pickup_rate" and d.ref.owner == "Network Operations"
    assert re.fullmatch(r"[0-9a-f]{64}", d.ref.definition_hash)
    assert [f.name for f in d.filters_applied] == [
        "exclude_test_sites",
        "original_deliveries_only",
        "resolved_parcels_only",
    ]
    assert all(f.predicate and f.reason for f in d.filters_applied)
    assert d.time_dimension == "local_deposit_date"
    assert [x.id for x in d.dimensions][:2] == ["site_type", "region"]
    assert any("hold window" in c for c in d.caveats)
    assert "collected_at" in d.expression and "\n" not in d.expression


def test_describe_unknown_metric_names_the_known_ids() -> None:
    with pytest.raises(SemanticError) as e:
        describe_metric("churn")
    assert e.value.code == "unknown_metric"
    for mid in METRIC_IDS:
        assert mid in e.value.message


def test_definition_hash_is_stable_across_loads() -> None:
    a = {m.id: definition_hash(m, fresh()) for m in fresh().metrics}
    b = {m.id: metric_ref(m, model=fresh()).definition_hash for m in fresh().metrics}
    assert a == b
    assert len(set(a.values())) == len(a)  # different metrics, different hashes


def _hashes(model: SemanticModel) -> dict[str, str]:
    return {m.id: definition_hash(m, model) for m in model.metrics}


def test_definition_hash_changes_when_the_definition_changes() -> None:
    base = _hashes(fresh())

    m = fresh()
    m.metric(
        "median_dwell_hours"
    ).expression = "avg(date_diff('second', p.deposited_at, p.collected_at)) / 3600.0"
    changed = _hashes(m)
    assert changed["median_dwell_hours"] != base["median_dwell_hours"]
    assert {k for k in base if base[k] != changed[k]} == {"median_dwell_hours"}

    m = fresh()
    m.default_filters["exclude_test_sites"].predicate = "s.is_test IS NOT TRUE"
    changed = _hashes(m)
    uses = {x.id for x in m.metrics if "exclude_test_sites" in x.filters}
    assert {k for k in base if base[k] != changed[k]} == uses

    m = fresh()
    m.dimensions["site_type"].expression = "lower(s.site_type)"
    changed = _hashes(m)
    assert changed["pickup_rate"] != base["pickup_rate"]
    assert changed["lockers_in_service"] != base["lockers_in_service"]

    m = fresh()
    m.metric("pickup_rate").version = 4
    assert _hashes(m)["pickup_rate"] != base["pickup_rate"]

    m = fresh()
    m.as_of = m.as_of.replace(day=2)
    assert _hashes(m)["pickup_rate"] != base["pickup_rate"]


def _yaml_with(tmp_path: Path, old: str, new: str) -> Path:
    text = config.METRICS_YAML.read_text(encoding="utf-8")
    assert old in text
    path = tmp_path / "metrics.yaml"
    path.write_text(text.replace(old, new, 1), encoding="utf-8")
    return path


def test_load_reports_a_dangling_dimension(tmp_path: Path) -> None:
    path = _yaml_with(tmp_path, "dimensions: [site_type, region]", "dimensions: [site_type, zone]")
    with pytest.raises(SemanticError) as e:
        load_semantic(path)
    assert e.value.code == "invalid_semantic_model"
    assert "'zone'" in e.value.message and "lockers_in_service" in e.value.message


def test_load_reports_a_dangling_filter_and_base(tmp_path: Path) -> None:
    path = _yaml_with(
        tmp_path,
        "filters: [exclude_test_sites, original_deliveries_only]",
        "filters: [exclude_test_sites, no_such_filter]",
    )
    with pytest.raises(SemanticError, match="no_such_filter"):
        load_semantic(path)
    path = _yaml_with(tmp_path, "base: locker_inventory", "base: nowhere")
    with pytest.raises(SemanticError, match="nowhere"):
        load_semantic(path)


def test_load_reports_an_ambiguity_option_that_does_not_exist(tmp_path: Path) -> None:
    path = _yaml_with(
        tmp_path,
        "metric_id: lockers_with_deposits, label",
        "metric_id: lockers_with_deposit, label",
    )
    with pytest.raises(SemanticError, match="lockers_with_deposit"):
        load_semantic(path)


def test_load_reports_schema_errors_and_bad_files(tmp_path: Path) -> None:
    path = _yaml_with(tmp_path, "unit: count", "unit: dollars")
    with pytest.raises(SemanticError) as e:
        load_semantic(path)
    assert e.value.code == "invalid_semantic_model" and "unit" in e.value.message
    with pytest.raises(SemanticError):
        load_semantic(tmp_path / "missing.yaml")
    bad = tmp_path / "bad.yaml"
    bad.write_text("metrics: [", encoding="utf-8")
    with pytest.raises(SemanticError):
        load_semantic(bad)


def test_time_range_and_hint_serialise_with_the_key_from() -> None:
    from datetime import date

    from plainquery.semantic.contracts import TimeHint, TimeRange

    tr = TimeRange.model_validate({"from": date(2026, 1, 1), "to": date(2026, 2, 1)})
    assert tr.model_dump(mode="json") == {"from": "2026-01-01", "to": "2026-02-01", "grain": "none"}
    assert TimeRange.model_validate_json(tr.model_dump_json()) == tr
    hint = TimeHint.model_validate(
        {"phrase": "q", "from": date(2026, 1, 1), "to": date(2026, 2, 1)}
    )
    assert set(hint.model_dump(mode="json")) == {"phrase", "from", "to"}
