"""Tool registry and the ToolBox the agent loop talks to. Interface FROZEN by the lead;
implementation is in impl.py (OWNER: tools-integration order, wave 2).
"""

from __future__ import annotations

from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from plainquery.config import Profile
from plainquery.semantic.contracts import ResolveResult
from plainquery.tools.results import ResultStore

Arm = Literal["governed", "baseline", "baseline_defs"]

GOVERNED_TOOLS = [
    "describe_schema",
    "list_metrics",
    "describe_metric",
    "resolve_terms",
    "run_metric",
    "run_sql",
]
BASELINE_TOOLS = ["describe_schema", "run_sql"]


class ToolSpec(BaseModel):
    """What a driver shows the model: name, description and a JSON schema for the input."""

    model_config = ConfigDict(extra="forbid")

    name: str
    description: str
    input_schema: dict[str, Any]


class ToolOutcome(BaseModel):
    """Result of one tool call. `output` is JSON-able and is what gets digested and shown (trimmed)
    to the model; `error` is set instead when ok is False."""

    model_config = ConfigDict(extra="forbid")

    ok: bool
    output: dict[str, Any] = Field(default_factory=dict)
    error: dict[str, Any] | None = None  # ToolErrorBody as dict
    result_id: str | None = None  # set when the call stored a result set


class ToolBox(Protocol):
    """One per agent run (it owns the ResultStore). Never raises for bad model input."""

    arm: str
    store: ResultStore

    def tool_names(self) -> list[str]: ...

    def specs(self) -> list[ToolSpec]: ...

    def validate(self, name: str, raw_input: dict[str, Any]) -> dict[str, Any]:
        """Schema-check raw_input for tool `name`. Returns the normalised input dict, or raises
        ToolInputError (unknown tool: code `unknown_tool`)."""
        ...

    def call(self, name: str, raw_input: dict[str, Any]) -> ToolOutcome:
        """validate + execute. Guard rejections, semantic errors, timeouts become ok=False outcomes."""
        ...

    def resolve_question(self, question: str) -> ResolveResult:
        """The server-side resolver the loop runs before the first model step."""
        ...


_DESCRIPTIONS = {
    "describe_schema": "List the tables and columns you may query, with types and factual descriptions. Optional `table` filter. Restricted columns are not listed and cannot be queried.",
    "list_metrics": "List the governed business metrics: id, name, one-line description and allowed dimensions.",
    "describe_metric": "Full definition of one governed metric: owner, grain, expression, default filters with reasons, caveats, version and definition hash.",
    "resolve_terms": "Look up up to 8 business terms against governed metrics and dimensions. Reports ambiguity (a term that maps to several metrics) and the as-of date.",
    "run_metric": "Run a governed metric query: metric_id, dimensions, filters, time_range {from, to, grain} where `to` is exclusive, order_by, limit. Compiles, checks and executes it. Prefer this over run_sql.",
    "run_sql": "Run ONE read-only DuckDB SELECT over the allowed tables, only when no governed metric fits. Give a short `purpose`. At most 4 calls per run. A rejection comes back as an error that lists every reason.",
}


def tool_specs(arm: str = "governed") -> list[ToolSpec]:
    """ToolSpecs for an arm, built from the pydantic input models (no database or YAML needed)."""
    from plainquery.tools import schemas as s

    models: dict[str, type[BaseModel]] = {
        "describe_schema": s.DescribeSchemaInput,
        "list_metrics": s.ListMetricsInput,
        "describe_metric": s.DescribeMetricInput,
        "resolve_terms": s.ResolveTermsInput,
        "run_metric": s.RunMetricInput,
        "run_sql": s.RunSqlInput,
    }
    names = GOVERNED_TOOLS if arm == "governed" else BASELINE_TOOLS
    return [
        ToolSpec(
            name=n,
            description=_DESCRIPTIONS[n],
            input_schema=models[n].model_json_schema(by_alias=True),
        )
        for n in names
    ]


def build_toolbox(arm: Arm = "governed", profile: Profile | None = None) -> ToolBox:
    """Fresh ToolBox for one run. arm governed: all six tools. baseline and baseline_defs:
    describe_schema and run_sql only (the same toolbox; the arms differ in the prompt)."""
    from plainquery.tools.impl import DefaultToolBox

    return DefaultToolBox(arm) if profile is None else DefaultToolBox(arm, profile=profile)
