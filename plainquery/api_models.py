"""HTTP request and response bodies of the hosted API. FROZEN by the lead (UI and API orders share it).

Errors are always `{"error": {"code", "message", "detail"?}}` (ApiError). Statuses: 200 ok;
400 malformed body; 413 body over 8 KB; 422 guard_rejected or semantic_error (detail.reasons holds
guard reasons); 408 timeout; 404 unknown run id; 500 internal (no traceback). The UI reads the body,
not only the status.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from plainquery.engine import ColumnInfo, JsonValue
from plainquery.guard.reasons import GuardResult
from plainquery.semantic.contracts import (
    ColumnSpec,
    CompiledQuery,
    DimensionInfo,
    MetricDetail,
    MetricQuery,
    MetricRef,
)
from plainquery.tools.schemas import DescribeSchemaOutput


class Api(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ErrorBody(Api):
    code: str
    message: str
    detail: dict[str, Any] = Field(default_factory=dict)


class ApiError(Api):
    error: ErrorBody


class HealthResponse(Api):
    ok: bool
    as_of: str
    db_read_only: bool
    probe: JsonValue  # result of a one-row read-only query, e.g. count(*) of sites
    manifest: dict[str, dict[str, Any]]  # table -> {rows, sha256} from data/MANIFEST.json
    versions: dict[str, str]  # duckdb, sqlglot, fastapi, pydantic, python
    data_version: int


class GuardRequest(Api):
    sql: str = Field(max_length=20000)  # over-long input is a guard verdict (too_long), not a 422


class CompileResponse(Api):
    compiled: CompiledQuery
    guard: GuardResult


class RunRequest(Api):
    metric_query: MetricQuery | None = None
    sql: str | None = Field(default=None, max_length=20000)

    @model_validator(mode="after")
    def _one_of(self) -> RunRequest:
        if (self.metric_query is None) == (self.sql is None):
            raise ValueError("send exactly one of metric_query or sql")
        return self


class RunResponse(Api):
    kind: str  # "metric" | "sql"
    sql: str  # the executed (normalized) SQL
    columns: list[ColumnInfo]
    rows: list[list[JsonValue]]
    row_count: int
    truncated: bool
    elapsed_ms: float
    guard: GuardResult
    limit: int  # profile max_rows, so the UI can say "500 of ..." style messages
    metric_ref: MetricRef | None = None
    column_specs: list[ColumnSpec] = Field(default_factory=list)  # metric runs only
    notes: list[str] = Field(default_factory=list)


class ExampleQuery(Api):
    id: str
    title: str
    metric_query: MetricQuery | None = None
    sql: str | None = None


class GuardSample(Api):
    id: str
    label: str
    sql: str
    expect: str  # "accepted" | "rejected" (a test asserts the guard agrees)


class CatalogResponse(Api):
    company: str
    region: str
    as_of: str
    timezone: str
    metrics: list[MetricDetail]
    dimensions: list[DimensionInfo]
    schema_: DescribeSchemaOutput = Field(alias="schema")
    examples: list[ExampleQuery]  # first one is the scenario query the Query screen runs on load
    guard_samples: list[GuardSample]  # 9: 4 accepted, 5 rejected (plan section 5)
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class RunListItem(Api):
    id: str
    question: str
    outcome: str  # answer | clarify | decline | withheld | stopped
    date: str
    model: str
    driver: str
    steps: int
    runs_made: int
    runs_discarded: int
