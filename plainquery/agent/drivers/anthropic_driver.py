"""Messages API driver. OWNER: drivers order (wave 2). Plan AC15, section 6 "Contract test of the
Anthropic driver" and RULES.md (read the claude-api skill files first). Lazy-imports `anthropic`.
Not run against the live API; tested against tests/fixtures/fake_anthropic.py only.
"""

from __future__ import annotations

from plainquery.agent.drivers.base import StepRequest, StepResponse
from plainquery.config import DEFAULT_MODEL


class AnthropicDriver:
    name = "anthropic"

    def __init__(
        self, model: str = DEFAULT_MODEL, *, base_url: str | None = None, api_key: str | None = None
    ) -> None:
        self.model = model
        raise NotImplementedError("drivers order")

    def next_step(self, request: StepRequest) -> StepResponse:
        raise NotImplementedError("drivers order")
