"""Tool implementations: the ONE implementation that the agent loop, the MCP server and the API wrap.
Specification: plan 3.6 "Agent tools" and the policy column.

  * run_metric: semantic.compiler.compile_query, then engine.execute_guarded(sql, AGENT), then the
    ResultStore.
  * run_sql: engine.execute_guarded(sql, AGENT). The per-run cap (config.MAX_RUN_SQL_CALLS) is
    enforced here as well as in the loop gate (tool error code `call_cap`). Every validated call
    counts, rejected ones too, so this counter and the loop's counter agree.
  * The model sees at most config.MODEL_VISIBLE_ROWS rows; the store keeps all (<= 1000).
  * Failures become ToolOutcome(ok=False, error=ToolErrorBody) with the guard reasons attached.
    A message never holds a traceback or a file path: engine messages are already scrubbed, input
    errors are built from pydantic's `loc` and `msg` only, and an unexpected exception is replaced
    by a fixed sentence (the details go to the `plainquery.tools` logger).

The database handle is looked up per call (`engine.get_database()`), never at construction, so
specs(), validate() and the resolver work with no database file.
"""

from __future__ import annotations

import logging
from typing import Any

from pydantic import BaseModel, ValidationError

from plainquery.config import AGENT, MAX_RUN_SQL_CALLS, MODEL_VISIBLE_ROWS, Profile
from plainquery.data.schema import schema_doc
from plainquery.engine import Database, ExecutionResult, execute_guarded
from plainquery.errors import (
    GuardRejected,
    PlainqueryError,
    SemanticError,
    ToolInputError,
)
from plainquery.semantic import resolver
from plainquery.semantic.compiler import compile_query
from plainquery.semantic.contracts import CompiledQuery, MetricQuery, ResolveResult
from plainquery.semantic.loader import describe_metric, list_metric_summaries, semantic
from plainquery.tools import schemas as s
from plainquery.tools.registry import (
    BASELINE_TOOLS,
    GOVERNED_TOOLS,
    ToolOutcome,
    ToolSpec,
    tool_specs,
)
from plainquery.tools.results import ResultStore, StoredResult

log = logging.getLogger("plainquery.tools")

_INPUT_MODELS: dict[str, type[BaseModel]] = {
    "describe_schema": s.DescribeSchemaInput,
    "list_metrics": s.ListMetricsInput,
    "describe_metric": s.DescribeMetricInput,
    "resolve_terms": s.ResolveTermsInput,
    "run_metric": MetricQuery,
    "run_sql": s.RunSqlInput,
}

_MAX_MESSAGE_CHARS = 500
_MAX_ISSUES_SHOWN = 6


def _clip(text: str, limit: int = _MAX_MESSAGE_CHARS) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 3] + "..."


def run_metric_query(
    query: MetricQuery, profile: Profile, *, db: Database | None = None
) -> tuple[CompiledQuery, ExecutionResult, list[str]]:
    """Compile and run one governed query. The compiler's LIMIT is part of the query, so a result
    with exactly `query.limit` rows may have been cut by it and the engine cannot tell. In that
    case the same query is run once more with one extra row of limit; if a row comes back the result
    is marked truncated and a note says so. A probe that fails counts as a cut (never as complete).
    The returned SQL and rows are those of the first run."""
    compiled = compile_query(query)
    executed = execute_guarded(compiled.sql, profile, db=db)
    notes: list[str] = []
    result = executed.result
    if result.row_count == query.limit and not result.truncated:
        try:
            probe = execute_guarded(compile_query(query, probe=True).sql, profile, db=db)
            cut = probe.result.row_count > query.limit or probe.result.truncated
        except PlainqueryError:
            cut = True
        if cut:
            notes.append(
                f"The query limit of {query.limit} rows cut this result: more groups exist than "
                "are shown. Totals over it would be wrong. Narrow the time range or the "
                "dimensions, or ask for the total as its own run_metric call."
            )
            executed = executed.model_copy(
                update={"result": result.model_copy(update={"truncated": True})}
            )
    return compiled, executed, notes


def _error(code: str, message: str, reasons: list[dict[str, Any]] | None = None) -> ToolOutcome:
    body = s.ToolErrorBody(code=code, message=_clip(message), reasons=reasons or [])
    return ToolOutcome(ok=False, error=body.model_dump(mode="json"))


def _input_problems(name: str, exc: ValidationError) -> str:
    """Only `loc` and `msg`: the rejected value is never echoed back."""
    errors = exc.errors()
    problems = [
        f"{'.'.join(str(p) for p in err['loc']) or 'input'}: {err['msg']}"
        for err in errors[:_MAX_ISSUES_SHOWN]
    ]
    more = len(errors) - len(problems)
    tail = f" (and {more} more)" if more > 0 else ""
    return f"invalid input for {name}: " + "; ".join(problems) + tail


class DefaultToolBox:
    """One per agent run. It owns the ResultStore and the run_sql call counter.

    arm governed: the six tools. arm baseline and baseline_defs: describe_schema and run_sql (the
    arms differ in the prompt, not in the tools).
    `db` is for tests that need their own Database; the default is the cached process-wide one.
    `profile` is the guard profile every query runs under (default: the agent profile). The model
    eval passes the eval profile. It is a plain attribute, so it can also be set after construction.
    The run_sql counter lives as long as the toolbox: use one toolbox per run or per request.
    """

    def __init__(
        self, arm: str = "governed", *, db: Database | None = None, profile: Profile = AGENT
    ) -> None:
        if arm not in ("governed", "baseline", "baseline_defs"):
            raise ValueError(f"unknown arm {arm!r}")
        self.arm = arm
        self.store = ResultStore()
        self._db = db
        self.profile = profile
        self._run_sql_calls = 0

    # ---- the protocol -------------------------------------------------------------------------
    def tool_names(self) -> list[str]:
        return list(GOVERNED_TOOLS if self.arm == "governed" else BASELINE_TOOLS)

    def specs(self) -> list[ToolSpec]:
        return tool_specs(self.arm)

    def validate(self, name: str, raw_input: dict[str, Any]) -> dict[str, Any]:
        if name not in self.tool_names() or name not in _INPUT_MODELS:
            raise ToolInputError(
                f"unknown tool {_clip(repr(name), 80)}. Available tools: "
                f"{', '.join(self.tool_names())}.",
                code="unknown_tool",
            )
        try:
            model = _INPUT_MODELS[name].model_validate(raw_input)
        except ValidationError as e:
            raise ToolInputError(_input_problems(name, e)) from None
        return model.model_dump(mode="json")

    def call(self, name: str, raw_input: dict[str, Any]) -> ToolOutcome:
        try:
            clean = self.validate(name, raw_input)
        except ToolInputError as e:
            return _error(e.code, e.message)
        try:
            return self._dispatch(name, clean)
        except GuardRejected as e:
            reasons = [r for r in e.detail.get("reasons", []) if isinstance(r, dict)]
            return _error("guard_rejected", e.message, reasons)
        except SemanticError as e:
            return _error("semantic_error", e.message)
        except PlainqueryError as e:
            # timeout, memory_limit, timestamptz_result, database_error: the message only.
            return _error(e.code, e.message)
        except Exception as e:  # a bug here must not reach the model as a traceback or a path
            log.exception("tool %s failed unexpectedly (%s)", name, type(e).__name__)
            return _error("tool_failed", "The tool failed unexpectedly.")

    def resolve_question(self, question: str) -> ResolveResult:
        return resolver.resolve_question(question)

    # ---- tools --------------------------------------------------------------------------------
    def _dispatch(self, name: str, tool_input: dict[str, Any]) -> ToolOutcome:
        if name == "describe_schema":
            return self._describe_schema(tool_input.get("table"))
        if name == "list_metrics":
            return self._list_metrics()
        if name == "describe_metric":
            detail = describe_metric(tool_input["metric_id"])
            return ToolOutcome(ok=True, output=detail.model_dump(mode="json"))
        if name == "resolve_terms":
            found = resolver.resolve_terms(list(tool_input["terms"]))
            return ToolOutcome(ok=True, output=found.model_dump(mode="json"))
        if name == "run_metric":
            return self._run_metric(MetricQuery.model_validate(tool_input))
        if name == "run_sql":
            return self._run_sql(tool_input["sql"])
        raise ToolInputError(f"unknown tool {name!r}", code="unknown_tool")  # unreachable

    def _describe_schema(self, table: str | None) -> ToolOutcome:
        doc = schema_doc()
        wanted = table.strip().lower() if table else None
        if wanted is not None and wanted not in doc.tables:
            return _error(
                "unknown_table",
                f"There is no table {_clip(repr(table), 80)}. Tables: {', '.join(doc.tables)}.",
            )
        tables = [
            s.SchemaTable(
                name=tname,
                description=t.description,
                columns=[
                    s.SchemaColumn(name=cname, type=c.type, description=c.description)
                    for cname, c in t.columns.items()
                    if c.policy == "allow" and c.in_hosted
                ],
            )
            for tname, t in doc.tables.items()
            if wanted is None or tname == wanted
        ]
        return ToolOutcome(ok=True, output=s.DescribeSchemaOutput(tables=tables).model_dump())

    def _list_metrics(self) -> ToolOutcome:
        model = semantic()
        out = s.ListMetricsOutput(
            metrics=list_metric_summaries(model), as_of=model.as_of.isoformat()
        )
        return ToolOutcome(ok=True, output=out.model_dump(mode="json"))

    def _run_metric(self, query: MetricQuery) -> ToolOutcome:
        compiled, executed, cut_notes = run_metric_query(query, self.profile, db=self._db)
        unit_by_column: dict[str, str] = {
            c.name: c.unit for c in compiled.columns if c.role == "metric" and c.unit
        }
        stored = self.store.add(
            executed.result,
            sql=executed.guard.normalized_sql or compiled.sql,
            metric_ref=compiled.metric_ref,
            unit_by_column=unit_by_column,
            notes=[*compiled.notes, *cut_notes],
        )
        return self._query_outcome(stored, executed)

    def _run_sql(self, sql: str) -> ToolOutcome:
        if self._run_sql_calls >= MAX_RUN_SQL_CALLS:
            return _error(
                "call_cap",
                f"run_sql is limited to {MAX_RUN_SQL_CALLS} calls per run and the limit is used up.",
            )
        self._run_sql_calls += 1
        executed = execute_guarded(sql, self.profile, db=self._db)
        stored = self.store.add(executed.result, sql=executed.guard.normalized_sql or sql)
        return self._query_outcome(stored, executed)

    def _query_outcome(self, stored: StoredResult, executed: ExecutionResult) -> ToolOutcome:
        shown = stored.rows[:MODEL_VISIBLE_ROWS]
        notes = list(stored.notes)
        if len(shown) < stored.row_count:
            notes.append(
                f"Showing the first {len(shown)} of {stored.row_count} rows. "
                "The full result is kept server-side under this result_id."
            )
        if stored.truncated:
            notes.append(
                "More rows exist than the row limit allows. The result was cut at the limit."
            )
        out = s.QueryOutput(
            result_id=stored.result_id,
            sql=stored.sql,
            columns=stored.columns,
            rows=shown,
            row_count=stored.row_count,
            rows_shown=len(shown),
            truncated=stored.truncated,
            metric_ref=stored.metric_ref,
            notes=notes,
            limit_note=executed.guard.limit_note,
            elapsed_ms=executed.result.elapsed_ms,
        )
        return ToolOutcome(ok=True, output=out.model_dump(mode="json"), result_id=stored.result_id)
