"""Typed form of semantic/metrics.yaml (plan 3.4). OWNER: semantic-core order (wave 1).

First draft by the lead. The owner may refine fields, but the PUBLIC shapes other orders use are in
contracts.py and must not change.
"""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from plainquery.semantic.contracts import Unit


class DefaultFilter(BaseModel):
    model_config = ConfigDict(extra="forbid")

    predicate: str  # SQL over the aliases used in metric `base` (p = parcels, s = sites, ...)
    reason: str


class DimensionDef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str
    description: str = ""
    expression: str  # SQL; may reference other dimensions as <dimension_id>
    requires: list[str] = Field(default_factory=list)  # table aliases the expression needs


class TemplateParam(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    type: Literal["date", "int", "string"]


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
    base: str | None = None
    expression: str | None = None
    template_sql: str | None = (
        None  # kind == template: SQL fragment with :from / :to style typed params
    )
    template_params: list[TemplateParam] = Field(default_factory=list)
    filters: list[str] = Field(default_factory=list)  # default_filters names or raw predicates
    time_dimension: str | None = None
    dimensions: list[str] = Field(default_factory=list)
    caveats: list[str] = Field(default_factory=list)
    version: int = 1


class AmbiguityDef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    term: str
    metric_ids: list[str] = Field(min_length=2)
    question: str = ""
    labels: dict[str, str] = Field(default_factory=dict)  # metric id -> option label


class SemanticModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int
    as_of: date
    timezone: str
    default_filters: dict[str, DefaultFilter]
    dimensions: dict[str, DimensionDef]
    metrics: list[MetricDef]
    ambiguity: list[AmbiguityDef] = Field(default_factory=list)

    def metric(self, metric_id: str) -> MetricDef:
        for m in self.metrics:
            if m.id == metric_id:
                return m
        raise KeyError(metric_id)
