"""Driver factory. Heavy drivers are imported lazily so the hosted path never loads them."""

from __future__ import annotations

from plainquery.agent.drivers.base import Driver


def make_driver(name: str, model: str | None = None) -> Driver:
    from plainquery.config import DEFAULT_MODEL

    m = model or DEFAULT_MODEL
    if name == "anthropic":
        from plainquery.agent.drivers.anthropic_driver import AnthropicDriver

        return AnthropicDriver(m)
    if name == "claude-code":
        from plainquery.agent.drivers.claude_code import ClaudeCodeDriver

        return ClaudeCodeDriver(m)
    raise ValueError(f"unknown driver {name!r} (replay drivers are built from a Trace)")
