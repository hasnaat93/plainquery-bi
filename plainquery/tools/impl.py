"""Tool implementations (the ONE implementation; MCP and API wrap it). OWNER: tools-integration
order (wave 2). Specification: plan 3.6 "Agent tools" and the policy column.

Rules:
  * run_metric: semantic.compiler.compile_query -> engine.execute_guarded(sql, AGENT) -> ResultStore.
  * run_sql: engine.execute_guarded(sql, AGENT); the per-run cap (config.MAX_RUN_SQL_CALLS) is enforced
    here as well as in the loop gate; tool error code `call_cap`.
  * The model sees at most config.MODEL_VISIBLE_ROWS rows; the store keeps all (<= 1000).
  * unit_by_column for metric results: the metric column maps to the metric unit.
  * All failures become ToolOutcome(ok=False, error=ToolErrorBody) with the guard reasons attached;
    never a traceback or a path.
"""

from __future__ import annotations

from typing import Any

from plainquery.semantic.contracts import ResolveResult
from plainquery.tools.registry import ToolOutcome, ToolSpec
from plainquery.tools.results import ResultStore


class DefaultToolBox:
    def __init__(self, arm: str = "governed") -> None:
        self.arm = arm
        self.store = ResultStore()
        raise NotImplementedError("tools-integration order")

    def tool_names(self) -> list[str]:
        raise NotImplementedError

    def specs(self) -> list[ToolSpec]:
        raise NotImplementedError

    def validate(self, name: str, raw_input: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

    def call(self, name: str, raw_input: dict[str, Any]) -> ToolOutcome:
        raise NotImplementedError

    def resolve_question(self, question: str) -> ResolveResult:
        raise NotImplementedError
