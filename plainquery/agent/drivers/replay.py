"""Replay driver: returns the recorded model decisions of a Trace, step by step.

Only the MODEL is replayed: tools, validation, policy and gates run for real in the loop.
`plainquery.agent.loop.replay_run` compares result digests.

A tool call whose input the driver could not parse is recorded with `input_error` and replays
as such. A step the loop did not execute because the driver stopped it (refusal, max_tokens) is
replayed from `StepRecord.driver_stop`.
When the recording has no decision for a step the driver raises ReplayExhausted, a non-retryable
DriverError, so the loop stops with StopReason.DRIVER_ERROR instead of raising.
"""

from __future__ import annotations

from plainquery.agent.drivers.base import StepRequest, StepResponse
from plainquery.agent.schemas import StepDecision, ToolCallDecision
from plainquery.agent.trace import Trace
from plainquery.errors import DriverError


class ReplayExhausted(DriverError):
    """The recording has no decision for the requested step. The message is safe to show."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="replay_exhausted", retryable=False)


class ReplayDriver:
    name = "replay"

    def __init__(self, trace: Trace) -> None:
        self.model = trace.header.model
        self.trace = trace
        self.served = 0  # decisions handed out so far

    def next_step(self, request: StepRequest) -> StepResponse:
        i = request.step_index
        if not 0 <= i < len(self.trace.steps):
            raise ReplayExhausted(
                f"the recording has {len(self.trace.steps)} steps and no decision for step {i + 1}"
            )
        rec = self.trace.steps[i]
        calls: list[ToolCallDecision] = []
        for c in rec.calls:
            calls.append(
                ToolCallDecision(
                    name=c.name, input=dict(c.input), id=c.id, input_error=c.input_error
                )
            )
        self.served += 1
        return StepResponse(
            decision=StepDecision(note=rec.note, tool_calls=calls, final=rec.final),
            usage=rec.usage,
            stop_reason=rec.driver_stop,
            latency_ms=rec.latency_ms,
        )
