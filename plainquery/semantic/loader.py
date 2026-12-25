"""Load semantic/metrics.yaml into typed models, once per process. OWNER: semantic-core order (wave 1)."""

from __future__ import annotations

import hashlib
import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from plainquery import config
from plainquery.errors import SemanticError
from plainquery.semantic.contracts import (
    DimensionInfo,
    FilterApplied,
    MetricDetail,
    MetricRef,
    MetricSummary,
)
from plainquery.semantic.models import (
    MetricDef,
    SemanticModel,
    metric_filter_objects,
)

INVALID_MODEL = "invalid_semantic_model"


def _collapse(sql: str) -> str:
    return re.sub(r"\s+", " ", sql).strip()


def check_references(model: SemanticModel) -> list[str]:
    """Problems with names that point at nothing. Empty list means every reference resolves.

    Deeper checks (SQL parses, tables and columns exist) are in `semantic.lint`.
    """
    problems: list[str] = []
    metric_ids = set(model.metric_ids())
    for m in model.metrics:
        where = f"metric {m.id!r}"
        if m.kind == "simple":
            if m.base is None:
                problems.append(f"{where}: a simple metric needs `base`")
            elif m.base not in model.bases:
                problems.append(
                    f"{where}: base {m.base!r} is not defined (known: {sorted(model.bases)})"
                )
            if m.template is not None:
                problems.append(f"{where}: only template metrics have `template`")
        else:
            if m.template is None:
                problems.append(f"{where}: a template metric needs `template`")
            if m.base is not None:
                problems.append(f"{where}: a template metric must not set `base`")
        for f in m.filters:
            if isinstance(f, str) and f not in model.default_filters:
                problems.append(
                    f"{where}: default filter {f!r} is not defined "
                    f"(known: {sorted(model.default_filters)})"
                )
        for dim in m.dimensions:
            d = model.dimensions.get(dim)
            if d is None:
                problems.append(
                    f"{where}: dimension {dim!r} is not defined "
                    f"(known: {model.public_dimension_ids()})"
                )
            elif d.internal:
                problems.append(f"{where}: dimension {dim!r} is internal and cannot be listed")
        if m.time_dimension is not None and m.time_dimension not in model.dimensions:
            problems.append(f"{where}: time_dimension {m.time_dimension!r} is not defined")
        if m.time_mode in ("range", "params") and m.time_dimension is None:
            problems.append(f"{where}: time_mode {m.time_mode!r} needs a time_dimension")
        if m.time_mode == "snapshot" and m.time_dimension is not None:
            problems.append(f"{where}: a snapshot metric has no time_dimension")
        if m.time_mode == "params" and m.kind != "template":
            problems.append(f"{where}: time_mode 'params' is only for template metrics")
    for a in model.ambiguity:
        for opt in a.options:
            if opt.metric_id not in metric_ids:
                problems.append(
                    f"ambiguity {a.term!r}: option metric {opt.metric_id!r} is not defined"
                )
    return problems


def load_semantic(path: Path | None = None) -> SemanticModel:
    """Parse and validate (pydantic) the YAML. Raises a clear error if a referenced name is missing."""
    target = path or config.METRICS_YAML
    try:
        raw: Any = yaml.safe_load(target.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as e:
        raise SemanticError(
            f"cannot read {target.name}: {type(e).__name__}", code=INVALID_MODEL
        ) from e
    try:
        model = SemanticModel.model_validate(raw)
    except ValidationError as e:
        lines = [f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in e.errors()]
        raise SemanticError(
            f"{target.name} is invalid: " + "; ".join(lines[:8]),
            code=INVALID_MODEL,
            detail={"errors": lines},
        ) from e
    problems = check_references(model)
    if problems:
        raise SemanticError(
            f"{target.name} has dangling references: " + "; ".join(problems),
            code=INVALID_MODEL,
            detail={"errors": problems},
        )
    return model


@lru_cache(maxsize=1)
def _cached() -> SemanticModel:
    return load_semantic()


def semantic() -> SemanticModel:
    """Cached SemanticModel for config.METRICS_YAML."""
    return _cached()


def definition_payload(m: MetricDef, model: SemanticModel) -> dict[str, Any]:
    """Everything that decides what the metric returns: the metric, the predicates and expressions
    it uses, its base, and the as-of date and time zone."""
    dims = list(m.dimensions) + ([m.time_dimension] if m.time_dimension else [])
    return {
        "metric": m.model_dump(mode="json"),
        "filters": {f.name: f.predicate for f in metric_filter_objects(model, m)},
        "dimensions": {d: model.dimensions[d].expression for d in dims},
        "base": model.bases[m.base].model_dump(mode="json") if m.base else None,
        "as_of": model.as_of.isoformat(),
        "timezone": model.timezone,
    }


def definition_hash(m: MetricDef, model: SemanticModel | None = None) -> str:
    """sha256 hex of the canonical JSON of definition_payload. Stable across runs."""
    payload = definition_payload(m, model or semantic())
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def additive_over(metric_id: str, unit: str | None = None) -> bool | frozenset[str]:
    """How a governed result may be added up: True (any rows), False (never) or the set of grouping
    names it may be summed over ("time" stands for a period column). A metric that does not say
    adds up when it is a count. Unknown ids follow the unit alone."""
    try:
        m = semantic().metric(metric_id)
    except KeyError:
        return unit == "count"
    a = m.additive
    if a is None:
        return m.unit == "count"
    return frozenset(a) if isinstance(a, list) else a


def metric_ref(m: MetricDef, *, model: SemanticModel | None = None) -> MetricRef:
    model = model or semantic()
    return MetricRef(
        id=m.id,
        name=m.name,
        version=m.version,
        owner=m.owner,
        unit=m.unit,
        definition_hash=definition_hash(m, model),
    )


def list_metric_summaries(model: SemanticModel | None = None) -> list[MetricSummary]:
    model = model or semantic()
    return [
        MetricSummary(
            id=m.id,
            name=m.name,
            description=m.description,
            unit=m.unit,
            dimensions=list(m.dimensions),
        )
        for m in model.metrics
    ]


def find_metric(metric_id: str, model: SemanticModel) -> MetricDef:
    """The metric, or SemanticError `unknown_metric` naming the known ids."""
    for m in model.metrics:
        if m.id == metric_id:
            return m
    raise SemanticError(
        f"Unknown metric {metric_id!r}. Known metrics: {', '.join(model.metric_ids())}.",
        code="unknown_metric",
        detail={"known": model.metric_ids()},
    )


def describe_metric(metric_id: str, model: SemanticModel | None = None) -> MetricDetail:
    """Raises SemanticError (code `unknown_metric`) naming the known ids."""
    model = model or semantic()
    m = find_metric(metric_id, model)
    if m.kind == "template" and m.template is not None:
        base = _collapse(m.template.from_sql)
    else:
        assert m.base is not None  # check_references guarantees it
        bd = model.bases[m.base]
        base = bd.from_sql
        if bd.joins:
            base += " (joins added only when used: " + "; ".join(bd.joins.values()) + ")"
    return MetricDetail(
        ref=metric_ref(m, model=model),
        description=m.description,
        grain=m.grain,
        synonyms=list(m.synonyms),
        expression=_collapse(m.expression),
        base=base,
        filters_applied=[
            FilterApplied(name=f.name, predicate=_collapse(f.predicate), reason=f.reason)
            for f in metric_filter_objects(model, m)
        ],
        time_dimension=m.time_dimension,
        dimensions=[
            DimensionInfo(
                id=d, label=model.dimensions[d].label, description=model.dimensions[d].description
            )
            for d in m.dimensions
        ],
        caveats=list(m.caveats),
    )
