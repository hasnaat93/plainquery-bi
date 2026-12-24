"""Tool input and output models (pydantic, strict, extra=forbid). FROZEN by the lead.

The same models back the agent loop, the MCP server and the API, so a tool has one definition.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from plainquery.engine import ColumnInfo, JsonValue
from plainquery.semantic.contracts import (
    MetricDetail,
    MetricQuery,
    MetricRef,
    MetricSummary,
    ResolveResult,
)


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---- inputs -------------------------------------------------------------------------------------
class DescribeSchemaInput(StrictModel):
    table: str | None = None


class ListMetricsInput(StrictModel):
    pass


class DescribeMetricInput(StrictModel):
    metric_id: str


class ResolveTermsInput(StrictModel):
    terms: list[str] = Field(min_length=1, max_length=8)


RunMetricInput = MetricQuery


class RunSqlInput(StrictModel):
    sql: str = Field(max_length=4000)
    purpose: str = Field(max_length=200)


class ValidateSqlInput(StrictModel):  # MCP and API only; not an agent tool
    sql: str = Field(max_length=4000)


# ---- outputs ------------------------------------------------------------------------------------
class SchemaColumn(StrictModel):
    name: str
    type: str
    description: str


class SchemaTable(StrictModel):
    name: str
    description: str
    columns: list[SchemaColumn]  # only policy allow and in the hosted build


class DescribeSchemaOutput(StrictModel):
    tables: list[SchemaTable]
    note: str = "Restricted columns are not listed and cannot be queried."


class ListMetricsOutput(StrictModel):
    metrics: list[MetricSummary]
    as_of: str


DescribeMetricOutput = MetricDetail
ResolveTermsOutput = ResolveResult


class QueryOutput(StrictModel):
    """run_metric and run_sql output. `rows` holds at most 50 rows (model view); the store has all."""

    result_id: str
    sql: str
    columns: list[ColumnInfo]
    row_count: int
    rows_shown: int
    truncated: bool
    metric_ref: MetricRef | None = None
    notes: list[str] = Field(default_factory=list)
    limit_note: str | None = None
    elapsed_ms: float = 0.0
    rows: list[list[JsonValue]]  # last on purpose: a length cut then removes only row tail


class ToolErrorBody(StrictModel):
    code: str  # invalid_tool_input, guard_rejected, semantic_error, timeout, unknown_tool, call_cap, ...
    message: str
    reasons: list[dict[str, Any]] = Field(
        default_factory=list
    )  # guard reasons, when code == guard_rejected
