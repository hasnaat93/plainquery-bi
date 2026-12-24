"""Gates between the model and the world. OWNER: agent-core order (wave 1). Plan 3.6 "Ambiguity and
policy gate" is the specification. Pure functions over RunState; no I/O.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from plainquery.agent.schemas import FinalOutput
from plainquery.semantic.contracts import ClarifyOption, ResolveResult


@dataclass
class AmbiguityFlag:
    term: str
    options: list[ClarifyOption]
    resolved: bool = False


@dataclass
class RunState:
    question: str
    flags: list[AmbiguityFlag] = field(default_factory=list)
    run_sql_calls: int = 0
    successful_result_ids: list[str] = field(default_factory=list)
    consecutive_tool_errors: int = 0
    repairs: int = 0
    step: int = 0


@dataclass(frozen=True)
class GateIssue:
    code: str  # unresolved_ambiguity, no_result_referenced, missing_options, missing_reason,
    #            run_sql_cap, tool_not_available
    message: str  # shown to the model as a tool error


def init_state(
    question: str, resolved: ResolveResult, chosen_metric_ids: list[str] | None = None
) -> RunState:
    """Build state from the server-side resolver output. A flag whose options contain a chosen
    metric id starts resolved (clarification reply)."""
    raise NotImplementedError("agent-core order")


def gate_tool_call(state: RunState, tool_name: str, allowed_tools: list[str]) -> GateIssue | None:
    """(d): tool not in the arm's list, or run_sql over its cap."""
    raise NotImplementedError("agent-core order")


def gate_final(state: RunState, final: FinalOutput) -> list[GateIssue]:
    """(a) answer rejected while a flag is unresolved; (b) answer needs a referenced successful
    result; (c) clarify needs >= 2 options, decline needs a reason."""
    raise NotImplementedError("agent-core order")
