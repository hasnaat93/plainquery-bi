"""Headless Claude Code driver: one `claude -p` call per model step. OWNER: drivers order (wave 2).
Exact command and caveats: RULES.md "claude-code" driver (stdin for long prompts, no shell, empty
temp dir, CLAUDECODE unset for the child, read `.structured_output`). Used for local recording and
evals only. Never imported on the hosted path.
"""

from __future__ import annotations

from plainquery.agent.drivers.base import StepRequest, StepResponse
from plainquery.config import DEFAULT_MODEL


class ClaudeCodeDriver:
    name = "claude-code"

    def __init__(
        self, model: str = DEFAULT_MODEL, *, effort: str = "low", max_budget_usd: float = 0.3
    ) -> None:
        self.model = model
        raise NotImplementedError("drivers order")

    def next_step(self, request: StepRequest) -> StepResponse:
        raise NotImplementedError("drivers order")
