"""Run trace: the record of one agent run. FROZEN by the lead.

A recording (recordings/run-r1.json) is a Trace written by this repo's own loop through a real
model driver. Never hand-write or edit one. The replay driver feeds the recorded StepRecord
decisions back through the SAME loop with real tools; a tool result whose digest differs from the
recorded `result_digest` is reported as `diverged`.
"""

from __future__ import annotations

import hashlib
import json
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from plainquery.agent.schemas import ChartSpec, ClaimRef, FinalOutput, Option
from plainquery.engine import ColumnInfo, JsonValue
from plainquery.semantic.contracts import MetricRef, ResolveResult

TRACE_SCHEMA_VERSION = 1
VOLATILE_KEYS = frozenset({"elapsed_ms"})


def _strip(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _strip(v) for k, v in value.items() if k not in VOLATILE_KEYS}
    if isinstance(value, list):
        return [_strip(v) for v in value]
    return value


def tool_result_digest(output: dict[str, Any]) -> str:
    """sha256 over canonical JSON of a tool output with volatile keys (elapsed_ms) removed."""
    blob = json.dumps(_strip(output), sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


class StopReason(StrEnum):
    FINAL_ANSWER = "final_answer"
    FINAL_CLARIFY = "final_clarify"
    FINAL_DECLINE = "final_decline"
    ANSWER_WITHHELD = "answer_withheld"  # 2 failed repairs: raw table shown, numbers unverified
    MAX_STEPS = "max_steps"
    WALL_TIME = "wall_time"
    REPEATED_TOOL_ERRORS = "repeated_tool_errors"
    MODEL_REFUSAL = "model_refusal"
    MAX_TOKENS = "max_tokens"
    DRIVER_ERROR = "driver_error"


class Usage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float | None = None


class ToolCallRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    input: dict[str, Any]
    input_error: str | None = None  # set when the driver could not parse the call's input
    ok: bool
    result_id: str | None = None
    result_digest: str | None = None  # tool_result_digest(output) or of the error body
    result_summary: str = ""  # one line for the UI, e.g. "3 rows, pickup_rate by site_type"
    guard_codes: list[str] = Field(default_factory=list)  # reason codes when the guard rejected
    live: Literal["match", "diverged"] | None = None  # set only by replay


class StepRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    index: int
    note: str = ""
    calls: list[ToolCallRecord] = Field(default_factory=list)
    final: FinalOutput | None = None
    final_status: Literal["accepted", "rejected_gate", "rejected_verify"] | None = None
    final_issues: list[str] = Field(
        default_factory=list
    )  # gate or verify codes with the failing item
    usage: Usage = Field(default_factory=Usage)
    latency_ms: float = 0.0
    driver_stop: Literal["end", "refusal", "max_tokens"] = "end"


class VerifiedClaim(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    ref: ClaimRef
    label: str  # chip text, e.g. "row 3, pickup_rate"
    value_text: str  # formatted value substituted into the text


class Outcome(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["answer", "clarify", "decline", "withheld", "stopped"]
    stop_reason: StopReason
    text: str | None = (
        None  # final text with placeholders substituted (answer) or as given (others)
    )
    claims: list[VerifiedClaim] = Field(default_factory=list)
    chart: ChartSpec | None = None
    options: list[Option] = Field(default_factory=list)
    reason: str | None = None
    result_ids: list[str] = Field(default_factory=list)  # results referenced by claims or chart


class TraceHeader(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: int = TRACE_SCHEMA_VERSION
    run_id: str  # r1, r2, r3 for recordings
    question: str
    arm: Literal["governed", "baseline", "baseline_defs"] = "governed"
    driver: str  # replay | anthropic | claude-code | scripted
    model: str
    date: str  # ISO date the run was made
    prompt_hash: str  # agent.prompts.prompt_hash(arm)
    steps: int
    tokens: Usage = Field(default_factory=Usage)
    runs_made: int = 1  # runs made for this question while producing the recording
    runs_discarded: int = 0
    clarification_of: str | None = None  # earlier question when this run follows a clarify option
    chosen_metric_ids: list[str] = Field(default_factory=list)  # option(s) picked in that reply


class Trace(BaseModel):
    model_config = ConfigDict(extra="forbid")

    header: TraceHeader
    resolver: ResolveResult | None = (
        None  # server-side resolver output for the question (flags, time hints)
    )
    steps: list[StepRecord]
    outcome: Outcome


class ReplayStepResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    index: int
    note: str
    calls: list[ToolCallRecord]  # `live` set on each
    final: FinalOutput | None = None


class ResultView(BaseModel):
    """A stored result as the UI needs it to draw a chart, the SQL and a table (at most 200 rows)."""

    model_config = ConfigDict(extra="forbid")

    result_id: str
    sql: str
    columns: list[ColumnInfo]
    rows: list[list[JsonValue]]
    row_count: int
    truncated: bool
    metric_ref: MetricRef | None = None
    unit_by_column: dict[str, str] = Field(default_factory=dict)
    notes: list[str] = Field(default_factory=list)


class ReplayResult(BaseModel):
    """POST /api/runs/{id}/replay response body core."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    steps: list[ReplayStepResult]
    outcome: Outcome
    diverged: bool
    results: list[ResultView] = Field(default_factory=list)  # every stored result of the replay run
    prompt_stale: bool  # recorded prompt_hash != current prompt_hash(arm)
