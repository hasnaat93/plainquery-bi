"""Prompts. OWNER: agent-core order (wave 1); the recordings order (wave 3) may tune them, and every
change changes `prompt_hash`. Plan 3.6 "System prompt outline" is the specification: AS_OF date,
rules in priority order, untrusted tool data, placeholder rule, JSON-only output; the baseline arms
use the same prompt minus rules 1 and 2 and minus the metric tools and say "write DuckDB SQL over the
schema"; arm baseline_defs appends evals/baseline_definitions.md verbatim.
"""

from __future__ import annotations

from plainquery.semantic.contracts import ResolveResult
from plainquery.tools.registry import ToolOutcome, ToolSpec


def build_system_prompt(arm: str, tools: list[ToolSpec]) -> str:
    raise NotImplementedError("agent-core order")


def prompt_hash(arm: str) -> str:
    """sha256 hex (first 16 chars) of the system prompt text plus tool specs for the arm."""
    raise NotImplementedError("agent-core order")


def render_first_message(
    question: str, resolved: ResolveResult, prior_question: str | None = None
) -> str:
    """The first user message: the question, the server-side resolver output, and for a clarification
    reply the earlier question with the chosen option."""
    raise NotImplementedError("agent-core order")


def render_tool_result(outcome: ToolOutcome) -> str:
    """Tool result as text for the model: JSON wrapped and labelled as untrusted data, capped at
    config.MODEL_VISIBLE_CHARS."""
    raise NotImplementedError("agent-core order")
