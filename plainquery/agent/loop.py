"""The agent loop. OWNER: agent-core order (wave 1). Plan 3.6 (limits, gates) and AC11 to AC16.

The loop asks the driver for the next step, validates tool input, applies gates, runs the tool,
appends results (ONE user message for parallel calls), repeats with step, wall-time, tool-error and
repair limits from config. Every stop is a StopReason in the Trace. Before the first model step it
runs toolbox.resolve_question(question) itself and keeps the flags in RunState.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field

from plainquery.agent.drivers.base import Driver
from plainquery.agent.trace import ReplayResult, Trace
from plainquery.config import (
    MAX_ANSWER_REPAIRS,
    MAX_CONSECUTIVE_TOOL_ERRORS,
    MAX_STEPS,
    MAX_TOOL_CALLS_PER_STEP,
    MAX_WALL_S,
    STEP_MAX_TOKENS,
)
from plainquery.tools.registry import ToolBox
from plainquery.tools.results import ResultStore


@dataclass(frozen=True)
class Limits:
    max_steps: int = MAX_STEPS
    max_wall_s: float = MAX_WALL_S
    max_tool_calls_per_step: int = MAX_TOOL_CALLS_PER_STEP
    max_consecutive_tool_errors: int = MAX_CONSECUTIVE_TOOL_ERRORS
    max_repairs: int = MAX_ANSWER_REPAIRS
    step_max_tokens: int = STEP_MAX_TOKENS


@dataclass
class AgentRun:
    trace: Trace
    store: ResultStore
    notes: list[str] = field(default_factory=list)


def run_agent(
    question: str,
    *,
    driver: Driver,
    toolbox: ToolBox,
    run_id: str = "r1",
    prior_question: str | None = None,
    chosen_metric_ids: list[str] | None = None,
    runs_made: int = 1,
    runs_discarded: int = 0,
    limits: Limits | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> AgentRun:
    """Run one question to a StopReason. Never raises for model or tool misbehaviour.
    `arm` comes from toolbox.arm. A clarification reply passes prior_question and chosen_metric_ids."""
    raise NotImplementedError("agent-core order")


def replay_run(trace: Trace, toolbox: ToolBox, *, limits: Limits | None = None) -> ReplayResult:
    """Feed trace's recorded decisions through run_agent with a ReplayDriver and real tools. Each
    tool call gets live=match|diverged by comparing result_digest with the recording; `prompt_stale`
    compares trace.header.prompt_hash with prompts.prompt_hash(arm)."""
    raise NotImplementedError("agent-core order")
