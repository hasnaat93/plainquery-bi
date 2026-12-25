"""Test doubles for the agent loop. Shared by the agent tests.

ScriptedDriver(steps)  a Driver that returns the given decisions in order and records every request.
FakeToolBox(...)       a ToolBox with canned results, a real ResultStore, configurable errors, a
                       settable resolver result and per-arm tool names. It never touches a database.
Builders               call, step, claim, answer, clarify, decline, plain_resolve, ambiguous_resolve,
                       pickup_by_site_type (a canned pickup-rate result).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from pydantic import BaseModel, ValidationError

from plainquery.agent.drivers.base import StepRequest, StepResponse
from plainquery.agent.schemas import (
    ChartSpec,
    Claim,
    ClaimRef,
    FinalOutput,
    Option,
    StepDecision,
    ToolCallDecision,
)
from plainquery.config import AS_OF, MODEL_VISIBLE_ROWS
from plainquery.engine import ColumnInfo, JsonValue, ResultSet
from plainquery.errors import DriverError, ToolInputError
from plainquery.semantic.contracts import (
    ClarifyOption,
    MetricQuery,
    MetricRef,
    ResolveResult,
    TermMatch,
    TermResolution,
    TimeHint,
)
from plainquery.tools import schemas as tool_schemas
from plainquery.tools.registry import (
    BASELINE_TOOLS,
    GOVERNED_TOOLS,
    ToolOutcome,
    ToolSpec,
    tool_specs,
)
from plainquery.tools.results import ResultStore

ScriptItem = (
    StepDecision
    | StepResponse
    | Exception
    | Callable[[StepRequest], StepDecision | StepResponse | Exception]
)


class ScriptedDriver:
    """A Driver that returns scripted steps in order.

    Each item of `steps` is a StepDecision or StepResponse (returned), an Exception (raised, for
    example DriverError(retryable=True)), or a callable that receives the StepRequest and returns
    one of those. `requests` holds every StepRequest received, in order, including retries. When the
    script runs out the driver raises a non-retryable DriverError (code scripted_exhausted), so a
    test that needs more steps than it scripted ends with DRIVER_ERROR instead of hanging.
    """

    def __init__(
        self, steps: Sequence[ScriptItem], *, name: str = "scripted", model: str = "scripted-model"
    ) -> None:
        self.name = name
        self.model = model
        self._steps = list(steps)
        self.requests: list[StepRequest] = []

    def next_step(self, request: StepRequest) -> StepResponse:
        self.requests.append(request)
        if not self._steps:
            raise DriverError("scripted driver has no more steps", code="scripted_exhausted")
        item = self._steps.pop(0)
        if callable(item) and not isinstance(item, StepDecision | StepResponse | Exception):
            item = item(request)
        if isinstance(item, Exception):
            raise item
        if isinstance(item, StepDecision):
            return StepResponse(decision=item)
        return item


# ---- builders -----------------------------------------------------------------------------------
def call(name: str, call_id: str | None = None, **tool_input: Any) -> ToolCallDecision:
    return ToolCallDecision(name=name, input=tool_input, id=call_id)


def step(
    *calls: ToolCallDecision,
    note: str = "",
    final: FinalOutput | None = None,
    final_tool_use_id: str | None = None,
) -> StepDecision:
    return StepDecision(
        note=note, tool_calls=list(calls), final=final, final_tool_use_id=final_tool_use_id
    )


def claim(claim_id: str, **ref: Any) -> Claim:
    """claim("c1", cell={"result_id": "r1", "row": 0, "column": "pickup_rate"})"""
    return Claim(id=claim_id, ref=ClaimRef.model_validate(ref))


def cell_claim(claim_id: str, result_id: str, row: int, column: str) -> Claim:
    return claim(claim_id, cell={"result_id": result_id, "row": row, "column": column})


def answer(
    text: str, claims: list[Claim] | None = None, chart: ChartSpec | None = None
) -> FinalOutput:
    return FinalOutput(kind="answer", text=text, claims=claims or [], chart=chart)


def clarify(options: list[tuple[str, str]], text: str = "Which one do you mean?") -> FinalOutput:
    return FinalOutput(
        kind="clarify", text=text, options=[Option(label=lab, metric_id=m) for lab, m in options]
    )


def decline(reason: str = "The data has no revenue.", text: str = "") -> FinalOutput:
    return FinalOutput(kind="decline", text=text, reason=reason)


def plain_resolve(
    terms: list[tuple[str, str]] | None = None, time_hints: list[TimeHint] | None = None
) -> ResolveResult:
    """A resolver result with no ambiguity. terms: (term, metric_id) pairs."""
    return ResolveResult(
        as_of=AS_OF,
        terms=[
            TermResolution(
                term=t, matches=[TermMatch(kind="metric", id=m, name=m.replace("_", " ").title())]
            )
            for t, m in (terms or [])
        ],
        time_hints=time_hints or [],
    )


def ambiguous_resolve(term: str = "active lockers") -> ResolveResult:
    """The resolver result for the trap-T7 question: one ambiguous term with two options."""
    opts = [
        ClarifyOption(label="Lockers in service", metric_id="lockers_in_service"),
        ClarifyOption(label="Lockers with deposits", metric_id="lockers_with_deposits"),
    ]
    return ResolveResult(
        as_of=AS_OF,
        terms=[TermResolution(term=term, matches=[], ambiguous=True, options=opts)],
        time_hints=[
            TimeHint.model_validate(
                {"phrase": "last month", "from": "2026-11-01", "to": "2026-12-01"}
            )
        ],
    )


# ---- canned results -----------------------------------------------------------------------------
@dataclass
class CannedResult:
    """What a query tool returns once. columns: (name, duckdb type)."""

    columns: list[tuple[str, str]]
    rows: list[list[JsonValue]]
    unit_by_column: dict[str, str] = field(default_factory=dict)
    sql: str = "SELECT 1"
    metric_ref: MetricRef | None = None
    truncated: bool = False
    notes: list[str] = field(default_factory=list)


def pickup_by_site_type() -> CannedResult:
    """Two quarters x four site types, pickup-rate shaped: columns period, site_type, pickup_rate (ratio).
    Row order: Q2 rows 0-3, Q3 rows 4-7 (transit, supermarket, campus, residential). Campus is
    lowest in Q3."""
    q2, q3 = "2026-04-01", "2026-07-01"
    rows: list[list[JsonValue]] = [
        [q2, "transit", 0.9125],
        [q2, "supermarket", 0.9031],
        [q2, "campus", 0.8654],
        [q2, "residential", 0.9202],
        [q3, "transit", 0.9118],
        [q3, "supermarket", 0.9044],
        [q3, "campus", 0.7312],
        [q3, "residential", 0.9187],
    ]
    return CannedResult(
        columns=[("period", "DATE"), ("site_type", "VARCHAR"), ("pickup_rate", "DOUBLE")],
        rows=rows,
        unit_by_column={"pickup_rate": "ratio"},
        sql="SELECT period, site_type, pickup_rate FROM fake",
        metric_ref=MetricRef(
            id="pickup_rate",
            name="Pickup rate",
            version=3,
            owner="Network Operations",
            unit="ratio",
            definition_hash="0123456789abcdef" * 4,
        ),
    )


def counts_result() -> CannedResult:
    """A run_sql style result without units: site, parcels (int), mean_hours (float)."""
    return CannedResult(
        columns=[("site", "VARCHAR"), ("parcels", "BIGINT"), ("mean_hours", "DOUBLE")],
        rows=[["North 1", 12345, 40.126], ["Coast 2", 987, 55.5]],
        sql="SELECT site, parcels, mean_hours FROM fake",
    )


# ---- the fake toolbox ---------------------------------------------------------------------------
_INPUT_MODELS: dict[str, type[BaseModel]] = {
    "describe_schema": tool_schemas.DescribeSchemaInput,
    "list_metrics": tool_schemas.ListMetricsInput,
    "describe_metric": tool_schemas.DescribeMetricInput,
    "resolve_terms": tool_schemas.ResolveTermsInput,
    "run_metric": MetricQuery,
    "run_sql": tool_schemas.RunSqlInput,
}
_QUERY_TOOLS = ("run_metric", "run_sql")


class FakeToolBox:
    """A ToolBox with no database.

    arm            governed | baseline | baseline_defs; picks the default tool names.
    resolver       the ResolveResult resolve_question returns (default: no terms).
    query_results  CannedResult objects handed out in order to run_metric and run_sql calls; when
                   they run out a small default result is returned.
    outputs        tool name -> output dict overriding the default output of a non-query tool.
    names          override tool_names().
    on_call        called with (tool name, input) before each executed call (tests use it to
                   advance a fake clock).

    Inputs are validated with the real pydantic input models, so a missing or extra field is a real
    schema failure before execution. Public records: `calls` (executed (name, input) pairs),
    `resolved_questions`, `validated` (every validate() call). Use queue_error() to make a tool fail.
    """

    def __init__(
        self,
        arm: str = "governed",
        *,
        resolver: ResolveResult | None = None,
        query_results: list[CannedResult] | None = None,
        outputs: dict[str, dict[str, Any]] | None = None,
        names: list[str] | None = None,
        on_call: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> None:
        self.arm = arm
        self.store = ResultStore()
        self.resolver = resolver if resolver is not None else plain_resolve()
        self.query_results = list(query_results or [])
        self.outputs = dict(outputs or {})
        self._names = names
        self.on_call = on_call
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.resolved_questions: list[str] = []
        self.validated: list[tuple[str, dict[str, Any]]] = []
        self._errors: dict[str, list[tuple[ToolOutcome, int | None]]] = {}

    # -- ToolBox protocol
    def tool_names(self) -> list[str]:
        if self._names is not None:
            return list(self._names)
        return list(GOVERNED_TOOLS if self.arm == "governed" else BASELINE_TOOLS)

    def specs(self) -> list[ToolSpec]:
        names = set(self.tool_names())
        return [s for s in tool_specs(self.arm) if s.name in names]

    def validate(self, name: str, raw_input: dict[str, Any]) -> dict[str, Any]:
        self.validated.append((name, raw_input))
        if name not in self.tool_names() or name not in _INPUT_MODELS:
            raise ToolInputError(f"unknown tool {name!r}", code="unknown_tool")
        try:
            model = _INPUT_MODELS[name].model_validate(raw_input)
        except ValidationError as e:
            problems = "; ".join(
                f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in e.errors()
            )
            raise ToolInputError(f"invalid input for {name}: {problems}") from None
        return model.model_dump(mode="json", by_alias=True)

    def call(self, name: str, raw_input: dict[str, Any]) -> ToolOutcome:
        try:
            clean = self.validate(name, raw_input)
        except ToolInputError as e:
            return ToolOutcome(ok=False, error=e.to_dict())
        self.calls.append((name, raw_input))
        if self.on_call is not None:
            self.on_call(name, clean)
        queue = self._errors.get(name)
        if queue:
            outcome, left = queue[0]
            if left is not None:
                if left <= 1:
                    queue.pop(0)
                else:
                    queue[0] = (outcome, left - 1)
            return outcome
        if name in _QUERY_TOOLS:
            return self._query(name)
        return ToolOutcome(ok=True, output=self.outputs.get(name) or self._default_output(name))

    def resolve_question(self, question: str) -> ResolveResult:
        self.resolved_questions.append(question)
        return self.resolver

    # -- test controls
    def queue_error(
        self,
        name: str,
        code: str = "guard_rejected",
        message: str = "The guard rejected this SQL.",
        *,
        reasons: list[dict[str, Any]] | None = None,
        times: int | None = 1,
    ) -> None:
        """Make the next `times` calls of tool `name` fail (None: every call fails)."""
        err: dict[str, Any] = {"code": code, "message": message}
        if reasons is not None:
            err["reasons"] = reasons
        self._errors.setdefault(name, []).append((ToolOutcome(ok=False, error=err), times))

    # -- internals
    def _query(self, name: str) -> ToolOutcome:
        canned = self.query_results.pop(0) if self.query_results else counts_result()
        rs = ResultSet(
            columns=[ColumnInfo(name=n, type=t) for n, t in canned.columns],
            rows=canned.rows,
            row_count=len(canned.rows),
            truncated=canned.truncated,
        )
        stored = self.store.add(
            rs,
            sql=canned.sql,
            metric_ref=canned.metric_ref if name == "run_metric" else None,
            unit_by_column=canned.unit_by_column,
            notes=canned.notes,
        )
        shown = stored.rows[:MODEL_VISIBLE_ROWS]
        out = tool_schemas.QueryOutput(
            result_id=stored.result_id,
            sql=stored.sql,
            columns=stored.columns,
            rows=shown,
            row_count=stored.row_count,
            rows_shown=len(shown),
            truncated=stored.truncated,
            metric_ref=stored.metric_ref,
            notes=stored.notes,
        )
        return ToolOutcome(ok=True, output=out.model_dump(mode="json"), result_id=stored.result_id)

    def _default_output(self, name: str) -> dict[str, Any]:
        if name == "describe_schema":
            return {
                "tables": [
                    {
                        "name": "parcels",
                        "description": "One row per parcel.",
                        "columns": [
                            {"name": "parcel_id", "type": "BIGINT", "description": "Primary key."}
                        ],
                    }
                ],
                "note": "Restricted columns are not listed and cannot be queried.",
            }
        if name == "list_metrics":
            return {
                "metrics": [
                    {
                        "id": "pickup_rate",
                        "name": "Pickup rate",
                        "description": "Share of resolved parcels picked up before the hold window ended.",
                        "unit": "ratio",
                        "dimensions": ["site_type", "region"],
                    }
                ],
                "as_of": date(2026, 12, 1).isoformat(),
            }
        if name == "describe_metric":
            return {
                "ref": {
                    "id": "pickup_rate",
                    "name": "Pickup rate",
                    "version": 3,
                    "owner": "Network Operations",
                    "unit": "ratio",
                    "definition_hash": "0123456789abcdef" * 4,
                },
                "description": "Share of resolved parcels picked up before the hold window ended.",
                "grain": "parcel",
                "caveats": ["Parcels whose hold window has not ended are excluded"],
            }
        return self.resolver.model_dump(mode="json", by_alias=True)


# ---- the pickup-rate scenario ----------------------------------------------------------------------------
R1_QUESTION = (
    "Which site type had the lowest pickup rate in Q3 2026, and how does that compare with Q2?"
)
R1_TEXT = "In Q3 2026 {c1} had the lowest pickup rate at {c2}, a change of {c3} from Q2."
R1_RENDERED = "In Q3 2026 campus had the lowest pickup rate at 73.1%, a change of -13.4 percentage points from Q2."


def r1_final() -> FinalOutput:
    """The accepted answer to the pickup-rate question over pickup_by_site_type() stored as result r1."""
    return answer(
        R1_TEXT,
        [
            claim(
                "c1",
                agg={
                    "fn": "argmin",
                    "result_id": "r1",
                    "column": "pickup_rate",
                    "label_column": "site_type",
                },
            ),
            cell_claim("c2", "r1", 6, "pickup_rate"),
            claim(
                "c3",
                delta={
                    "a": {"result_id": "r1", "row": 6, "column": "pickup_rate"},
                    "b": {"result_id": "r1", "row": 2, "column": "pickup_rate"},
                    "mode": "abs",
                },
            ),
        ],
        ChartSpec(type="bar", result_id="r1", x="site_type", y="pickup_rate"),
    )


R1_METRIC_INPUT: dict[str, Any] = {
    "metric_id": "pickup_rate",
    "dimensions": ["site_type"],
    "time_range": {"from": "2026-04-01", "to": "2026-10-01", "grain": "quarter"},
}


def r1_script() -> list[StepDecision]:
    """describe_metric, run_metric, then the accepted answer. Pair with
    FakeToolBox(query_results=[pickup_by_site_type()])."""
    return [
        step(call("describe_metric", metric_id="pickup_rate"), note="read the definition"),
        step(call("run_metric", **R1_METRIC_INPUT), note="run the query"),
        step(note="answer", final=r1_final()),
    ]
