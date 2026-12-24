"""Replay driver: returns the recorded model decisions of a Trace, step by step.
OWNER: agent-core order (wave 1). Only the MODEL is replayed: tools, validation, policy and gates
run for real in the loop. `plainquery.agent.loop.replay_run` compares result digests.
"""

from __future__ import annotations

from plainquery.agent.drivers.base import StepRequest, StepResponse
from plainquery.agent.trace import Trace


class ReplayDriver:
    name = "replay"

    def __init__(self, trace: Trace) -> None:
        self.model = trace.header.model
        self.trace = trace

    def next_step(self, request: StepRequest) -> StepResponse:
        raise NotImplementedError("agent-core order")
