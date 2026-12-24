"""Gates between the model and the world. Plan 3.6 "Ambiguity and policy gate" is the specification.
Pure functions over RunState; no I/O.

The gates do not depend on which tools the model called: the loop runs the term resolver itself
before the first step and keeps the flags here, so an `answer` to an ambiguous question is rejected
even when the model never called resolve_terms.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from plainquery.agent.schemas import FinalOutput
from plainquery.agent.verify import referenced_result_ids
from plainquery.config import MAX_RUN_SQL_CALLS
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
    chosen = set(chosen_metric_ids or [])
    flags = [
        AmbiguityFlag(
            term=t.term,
            options=list(t.options),
            resolved=any(o.metric_id in chosen for o in t.options),
        )
        for t in resolved.ambiguous_terms()
    ]
    return RunState(question=question, flags=flags)


def gate_tool_call(state: RunState, tool_name: str, allowed_tools: list[str]) -> GateIssue | None:
    """(d): tool not in the arm's list, or run_sql over its cap."""
    if tool_name not in allowed_tools:
        return GateIssue(
            code="tool_not_available",
            message=f"Tool {tool_name!r} is not available. Available tools: {', '.join(allowed_tools)}.",
        )
    if tool_name == "run_sql" and state.run_sql_calls >= MAX_RUN_SQL_CALLS:
        return GateIssue(
            code="run_sql_cap",
            message=f"run_sql is limited to {MAX_RUN_SQL_CALLS} calls per run and the limit is used up.",
        )
    return None


def _option_text(flag: AmbiguityFlag) -> str:
    return "; ".join(f"{o.label} (metric_id {o.metric_id})" for o in flag.options)


def gate_final(state: RunState, final: FinalOutput) -> list[GateIssue]:
    """(a) answer rejected while a flag is unresolved; (b) answer needs a referenced successful
    result; (c) clarify needs >= 2 options, decline needs a reason.

    A result counts as referenced when a claim or the chart names it, even a chart of type none,
    so an answer that has no numbers can still point at the result it rests on."""
    issues: list[GateIssue] = []
    if final.kind == "answer":
        for flag in state.flags:
            if not flag.resolved:
                issues.append(
                    GateIssue(
                        code="unresolved_ambiguity",
                        message=(
                            f"The term {flag.term!r} has more than one meaning, and the user has not "
                            f"chosen one. Do not answer. Ask one clarifying question (kind clarify) "
                            f"with these options: {_option_text(flag)}."
                        ),
                    )
                )
        referenced = referenced_result_ids(final)
        good = [r for r in referenced if r in state.successful_result_ids]
        if not good:
            if referenced:
                what = f"None of the referenced results ({', '.join(referenced)}) came from a successful query."
            else:
                what = "The answer references no result."
            issues.append(
                GateIssue(
                    code="no_result_referenced",
                    message=(
                        f"{what} An answer must rest on a successful query result: run a query, "
                        "then cite its result_id in a claim or in chart.result_id."
                    ),
                )
            )
    elif final.kind == "clarify":
        if len(final.options) < 2:
            issues.append(
                GateIssue(
                    code="missing_options",
                    message="A clarifying question needs at least 2 options, each with a label and a metric_id.",
                )
            )
    elif not (final.reason or "").strip():
        issues.append(
            GateIssue(
                code="missing_reason",
                message="A decline needs a short reason saying why the question cannot be answered.",
            )
        )
    return issues
