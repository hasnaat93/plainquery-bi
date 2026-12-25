"""Typed form of semantic/metrics.yaml (plan 3.4). OWNER: semantic-core order (wave 1).

The PUBLIC shapes other orders use are in contracts.py. This module is the YAML schema: it is
validated by pydantic at load time, and cross-references (dimension ids, filter names, base ids)
are checked by `loader.check_references`.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from plainquery.semantic.contracts import Unit

# SQL parameters usable in fragments. All are dates. They are bound as typed literal nodes.
BUILTIN_PARAMS = ("as_of", "from_date", "to_date", "period_end")

_ID_RE = re.compile(r"^[a-z][a-z0-9_]*$")


class DefaultFilter(BaseModel):
    model_config = ConfigDict(extra="forbid")

    predicate: str  # SQL over the table aliases (p parcels, s sites, ...)
    reason: str


class MetricFilter(DefaultFilter):
    """A predicate that belongs to one metric (for example "resolved parcels only")."""

    name: str


class BaseDef(BaseModel):
    """A base table plus the optional joins that are added only when their alias is used."""

    model_config = ConfigDict(extra="forbid")

    from_sql: str
    joins: dict[str, str] = Field(default_factory=dict)  # alias -> "JOIN table alias ON ..."


class DimensionDef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str
    description: str = ""
    expression: str  # SQL over table aliases
    requires: list[str] = Field(default_factory=list)  # table aliases the expression needs
    synonyms: list[str] = Field(default_factory=list)
    values: list[str] | None = None  # closed set of values, when there is one
    type: Literal["string", "int", "bool"] = "string"
    internal: bool = False  # time expressions: usable for ranges and `period`, never as dimensions


class TemplateParam(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    type: Literal["date"]  # dates only; filter values are typed literals bound by the compiler


class TemplateDef(BaseModel):
    """A parsed SQL fragment with typed parameters, used by the one `template` metric."""

    model_config = ConfigDict(extra="forbid")

    params: list[TemplateParam]
    from_sql: str  # FROM clause including its joins; may use :name parameters


class MetricDef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    description: str
    owner: str
    grain: str
    unit: Unit
    synonyms: list[str] = Field(default_factory=list)
    kind: Literal["simple", "template"] = "simple"
    base: str | None = None  # key of `bases`; simple metrics only
    template: TemplateDef | None = None  # template metrics only
    expression: str
    filters: list[str | MetricFilter] = Field(default_factory=list)
    time_dimension: str | None = None
    # range: filter the time dimension to [from, to). params: the template binds the range itself.
    # snapshot: point in time on period_end, no time column, no grain.
    time_mode: Literal["range", "params", "snapshot"] = "range"
    dimensions: list[str] = Field(default_factory=list)
    caveats: list[str] = Field(default_factory=list)
    version: int = 1
    # Which result rows may be added up. true: any rows. false: never. A list: only results that
    # are grouped by these dimension ids (and "time" for a period column) and nothing else.
    # Not set: counts add up, ratios and hours do not. It describes how a result may be used, not
    # what the metric returns, so it stays out of the definition hash.
    additive: bool | list[str] | None = Field(default=None, exclude=True)

    @field_validator("id")
    @classmethod
    def _id_shape(cls, v: str) -> str:
        if not _ID_RE.match(v):
            raise ValueError("metric ids are lower-case words joined by underscores")
        return v


class AmbiguityOption(BaseModel):
    model_config = ConfigDict(extra="forbid")

    metric_id: str
    label: str


class AmbiguityDef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    term: str
    aliases: list[str] = Field(default_factory=list)
    question: str
    options: list[AmbiguityOption] = Field(min_length=2)


class SemanticModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int
    as_of: date
    timezone: str
    default_filters: dict[str, DefaultFilter]
    bases: dict[str, BaseDef]
    dimensions: dict[str, DimensionDef]
    metrics: list[MetricDef]
    ambiguity: list[AmbiguityDef] = Field(default_factory=list)

    def metric(self, metric_id: str) -> MetricDef:
        for m in self.metrics:
            if m.id == metric_id:
                return m
        raise KeyError(metric_id)

    def metric_ids(self) -> list[str]:
        return [m.id for m in self.metrics]

    def public_dimension_ids(self) -> list[str]:
        return [k for k, d in self.dimensions.items() if not d.internal]


def metric_filter_objects(model: SemanticModel, metric: MetricDef) -> list[MetricFilter]:
    """The metric's filters as objects, in order. Names from default_filters are expanded.

    Raises KeyError for an unknown default filter name (the loader reports that earlier).
    """
    out: list[MetricFilter] = []
    for f in metric.filters:
        if isinstance(f, MetricFilter):
            out.append(f)
        else:
            d = model.default_filters[f]
            out.append(MetricFilter(name=f, predicate=d.predicate, reason=d.reason))
    return out
