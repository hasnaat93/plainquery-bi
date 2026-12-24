"""Model driver interface and transcript types. FROZEN by the lead.

A driver turns (system prompt, tool specs, transcript) into ONE model decision. The loop owns
everything else: validation, policy, tool execution, limits, appending results. Drivers must not
execute tools. Drivers: replay (recorded decisions), anthropic (Messages API), claude-code
(headless `claude -p`, one call per step). See RULES in the plan for each.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from plainquery.agent.schemas import StepDecision
from plainquery.agent.trace import Usage
from plainquery.tools.registry import ToolSpec


class TextBlock(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["text"] = "text"
    text: str


class ToolUseBlock(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["tool_use"] = "tool_use"
    id: str
    name: str
    input: dict[str, Any]


class ToolResultBlock(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["tool_result"] = "tool_result"
    tool_use_id: str
    content: str
    is_error: bool = False


class OpaqueBlock(BaseModel):
    """A provider block the loop must pass back unchanged (for example a thinking block)."""

    model_config = ConfigDict(extra="forbid")
    type: Literal["opaque"] = "opaque"
    raw: dict[str, Any]


Block = Annotated[
    TextBlock | ToolUseBlock | ToolResultBlock | OpaqueBlock, Field(discriminator="type")
]


class Message(BaseModel):
    """Loop rules: results of parallel tool calls from one assistant turn go in ONE user Message,
    in call order. A rejected final (gate or verify failure) is answered with a user Message holding
    a ToolResultBlock(is_error=True) for `final_tool_use_id` when the driver supplied one, else a
    TextBlock."""

    model_config = ConfigDict(extra="forbid")
    role: Literal["user", "assistant"]
    content: list[Block]


class StepRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    system: str
    tools: list[ToolSpec]
    messages: list[Message]  # first message is the user question (with resolver output)
    step_index: int
    max_tokens: int
    arm: str = "governed"


class StepResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: StepDecision
    usage: Usage = Field(default_factory=Usage)
    stop_reason: Literal["end", "refusal", "max_tokens"] = "end"
    # Blocks to append as the assistant message verbatim (thinking blocks included). When empty the
    # loop builds them from the decision.
    assistant_blocks: list[Block] = Field(default_factory=list)
    latency_ms: float = 0.0


class Driver(Protocol):
    name: str  # "replay" | "anthropic" | "claude-code" | "scripted"
    model: str

    def next_step(self, request: StepRequest) -> StepResponse:
        """Raise plainquery.errors.DriverError(retryable=...) on failure. The loop retries once
        when retryable. Never mutate the request."""
        ...
