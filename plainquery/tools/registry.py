"""Tool registry and the ToolBox the agent loop talks to. Interface FROZEN by the lead;
implementation is in impl.py (OWNER: tools-integration order, wave 2).
"""

from __future__ import annotations

from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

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


def build_toolbox(arm: Arm = "governed") -> ToolBox:
    """Fresh ToolBox for one run. arm governed: all six tools. baseline and baseline_defs:
    describe_schema and run_sql only (the same toolbox; the arms differ in the prompt)."""
    from plainquery.tools.impl import DefaultToolBox

    return DefaultToolBox(arm)
