"""Public data shapes of the semantic layer. FROZEN by the lead: tools, API, UI, agent and tests
import these. Changing a field needs the lead (or a later wave's brief) to say so. Adding a module
elsewhere is free; editing this file is not.

Output column naming contract for compiled queries (the compiler, tools, UI and gold cases rely on it):
  * one column per requested dimension, named by the dimension id (e.g. `site_type`, `month`);
  * when time_range.grain != "none", one extra DATE column named `period` (start of the bucket,
    in Europe/Dublin local dates), placed FIRST;
  * the metric value is the LAST column, named by the metric id (e.g. `pickup_rate`);
  * rows are ordered by `period` then dimensions unless order_by says otherwise.

Time rule (one spelling only): time bucketing is expressed ONLY through time_range.grain. `day`,
`month` and `quarter` are NOT dimension ids and metrics.yaml must not list them in `dimensions`.
"Pickup rate by site type over two quarters" is
    MetricQuery(metric_id="pickup_rate", dimensions=["site_type"],
                time_range={from: 2026-04-01, to: 2026-10-01, grain: "quarter"})
and returns columns [period, site_type, pickup_rate]. Grain buckets are LOCAL (Europe/Dublin) dates;
`to` is exclusive; with grain none the range only filters and no `period` column appears.
Dimensions are categorical attributes only (site_type, region, carrier, parcel_size, ...).
"""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Unit = Literal["ratio", "count", "hours"]
Grain = Literal["day", "month", "quarter", "none"]


class TimeRange(BaseModel):
    """Half-open range of LOCAL deposit dates: from <= d < to. JSON keys are `from` and `to`."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True, serialize_by_alias=True)

    from_: date = Field(alias="from")
    to: date
    grain: Grain = "none"


class FilterSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dimension: str
    op: Literal["=", "!=", "in"] = "="
    values: list[str | int | bool] = Field(min_length=1, max_length=20)


class OrderSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    by: str  # `period`, a dimension id, or the metric id
    direction: Literal["asc", "desc"] = "asc"


class MetricQuery(BaseModel):
    """Input of the run_metric tool, of POST /api/compile and of MCP query_metric."""

    model_config = ConfigDict(extra="forbid")

    metric_id: str
    dimensions: list[str] = Field(default_factory=list, max_length=3)
    filters: list[FilterSpec] = Field(default_factory=list, max_length=5)
    time_range: TimeRange | None = None
    order_by: list[OrderSpec] = Field(default_factory=list, max_length=3)
    limit: int = Field(default=200, ge=1, le=200)


class MetricRef(BaseModel):
    """Travels with every governed result so an answer can show which definition produced it."""

    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    version: int
    owner: str
    unit: Unit
    definition_hash: (
        str  # sha256 hex of the canonical metric definition (first 16 chars is enough to show)
    )


class ColumnSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    role: Literal["time", "dimension", "metric"]
    label: str
    unit: Unit | None = None  # set on the metric column


class CompiledQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sql: str  # not yet guarded; execute only through plainquery.engine.execute_guarded
    columns: list[ColumnSpec]
    metric_ref: MetricRef
    notes: list[str] = Field(default_factory=list)  # default filters applied, as-of date, etc.


class MetricSummary(BaseModel):
    """list_metrics output item."""

    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    description: str
    unit: Unit
    dimensions: list[str]


class FilterApplied(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    predicate: str
    reason: str


class DimensionInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    label: str
    description: str = ""


class MetricDetail(BaseModel):
    """describe_metric output and the Query screen's definition card."""

    model_config = ConfigDict(extra="forbid")

    ref: MetricRef
    description: str
    grain: str
    synonyms: list[str]
    expression: str
    base: str
    filters_applied: list[FilterApplied]
    time_dimension: str | None
    dimensions: list[DimensionInfo]
    caveats: list[str]


class TermMatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["metric", "dimension"]
    id: str
    name: str


class ClarifyOption(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str
    metric_id: str


class TermResolution(BaseModel):
    model_config = ConfigDict(extra="forbid")

    term: str
    matches: list[TermMatch]
    ambiguous: bool = False
    options: list[ClarifyOption] = Field(default_factory=list)  # >= 2 when ambiguous
    note: str = ""


class TimeHint(BaseModel):
    """A relative time phrase resolved against AS_OF, never against now()."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True, serialize_by_alias=True)

    phrase: str
    from_: date = Field(alias="from")
    to: date  # exclusive


class ResolveResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    as_of: date
    terms: list[TermResolution]
    time_hints: list[TimeHint] = Field(default_factory=list)

    def ambiguous_terms(self) -> list[TermResolution]:
        return [t for t in self.terms if t.ambiguous]
