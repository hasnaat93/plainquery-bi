"""The model's output contract. FROZEN by the lead (plan 3.6 "Final output contract").

Every step the model (any driver) returns a StepDecision-shaped object:
    {note, tool_calls: [{name, input_json}], final}
`final` is null while the model still needs tools. The JSON schema deliberately avoids oneOf:
a claim ref is an object with exactly one of cell / agg / delta set (checked by a validator).
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from plainquery.config import MAX_FINAL_TEXT_CHARS


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CellRef(Strict):
    result_id: str
    row: int = Field(ge=0)
    column: str


class AggRef(Strict):
    fn: Literal["max", "min", "sum", "mean", "count", "argmax", "argmin"]
    result_id: str
    column: str
    label_column: str | None = (
        None  # argmax/argmin: the column whose value at the extreme row is named
    )


class DeltaRef(Strict):
    a: CellRef
    b: CellRef
    mode: Literal["abs", "pct"] = "abs"  # abs: a - b; pct: (a - b) / b


class ClaimRef(Strict):
    cell: CellRef | None = None
    agg: AggRef | None = None
    delta: DeltaRef | None = None

    @model_validator(mode="after")
    def _exactly_one(self) -> ClaimRef:
        if sum(x is not None for x in (self.cell, self.agg, self.delta)) != 1:
            raise ValueError("a claim ref needs exactly one of cell, agg, delta")
        return self


class Claim(Strict):
    id: str  # c1, c2, ...; the text uses {c1}
    ref: ClaimRef


class ChartSpec(Strict):
    type: Literal["line", "bar", "none"] = "none"
    result_id: str | None = None
    x: str | None = None
    y: str | None = None
    series: str | None = None


class Option(Strict):
    label: str
    metric_id: str
    time_range: dict[str, str] | None = None  # {"from": "2026-11-01", "to": "2026-12-01"}


class FinalOutput(Strict):
    kind: Literal["answer", "clarify", "decline"]
    text: str = Field(
        default="", max_length=MAX_FINAL_TEXT_CHARS
    )  # placeholders like {c1}; no literal digits
    claims: list[Claim] = Field(default_factory=list)
    chart: ChartSpec | None = None
    options: list[Option] = Field(default_factory=list)  # clarify only
    reason: str | None = Field(default=None, max_length=200)  # decline only


class ToolCallDecision(Strict):
    name: str
    input: dict[str, Any] = Field(default_factory=dict)
    id: str | None = None  # the loop assigns c<step>_<n> when a driver leaves it empty
    input_error: str | None = (
        None  # driver could not parse input_json: the loop reports a tool error
    )


class StepDecision(Strict):
    note: str = ""
    tool_calls: list[ToolCallDecision] = Field(default_factory=list)
    final: FinalOutput | None = None
    final_tool_use_id: str | None = (
        None  # anthropic driver: id of the pseudo-tool call that carried `final`
    )


def step_json_schema(tool_names: list[str]) -> dict[str, Any]:
    """JSON schema handed to `claude -p --json-schema`: {note, tool_calls[{name enum, input_json string}], final}.

    The claude-code driver converts input_json (a JSON string) into ToolCallDecision.input.
    """
    final_schema = FinalOutput.model_json_schema()
    defs = final_schema.pop("$defs", {})
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["note", "tool_calls", "final"],
        "properties": {
            "note": {"type": "string"},
            "tool_calls": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["name", "input_json"],
                    "properties": {
                        "name": {"type": "string", "enum": tool_names},
                        "input_json": {"type": "string"},
                    },
                },
            },
            "final": {"anyOf": [final_schema, {"type": "null"}]},
        },
        "$defs": defs,
    }
