"""Headless Claude Code driver: one `claude -p` call per model step.

Used for local recording and evals only, never imported on the hosted path. Each call is
stateless: the whole transcript is rendered as text on stdin, the system prompt and the tool specs
go in `--system-prompt`, and the answer is read from `.structured_output` of the JSON envelope. The
output schema is `step_json_schema(tool names)`: {note, tool_calls[{name, input_json}], final}.

The child gets no tools, no settings, no MCP servers, no skills and no session file, runs in an
empty temporary directory, and is spawned without a shell as an argument list. The environment is a
copy without CLAUDECODE (a nested session refuses to start otherwise).

Not honoured: `StepRequest.max_tokens` (the CLI has no flag for it).
Error messages never carry the executable path, the temp directory, stdout or stderr: the loop
copies them into trace notes. The last envelope and stderr stay in memory on the instance
(`last_envelope`, `last_stderr`) for debugging.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import ValidationError

from plainquery.agent.drivers.base import (
    Message,
    StepRequest,
    StepResponse,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
)
from plainquery.agent.schemas import FinalOutput, StepDecision, ToolCallDecision, step_json_schema
from plainquery.agent.trace import Usage
from plainquery.config import DEFAULT_MODEL
from plainquery.errors import DriverError
from plainquery.tools.registry import ToolSpec

# Windows allows about 32,767 characters on a command line.
MAX_COMMAND_CHARS = 30_000

_DRIVER_NOTE = (
    "Reply with the JSON object defined by the output schema: note, tool_calls and final.\n"
    "- To use tools, set tool_calls to a list of {name, input_json} (at most 4) and final to null. "
    "input_json is the tool's input object written as a JSON string, for example "
    '"{\\"metric_id\\": \\"pickup_rate\\"}"; use "{}" when the tool takes no input.\n'
    "- To finish, set final to the final output object and tool_calls to an empty list.\n"
    "Each call sees the whole conversation so far as text; tool results are marked with the "
    "id of the call they answer."
)


def find_claude() -> list[str] | None:
    """The argv prefix that starts Claude Code, or None. Prefers a real .exe over a .cmd shim."""
    found = shutil.which("claude")
    if found is None:
        return None
    if found.lower().endswith((".cmd", ".bat", ".ps1")):
        exe = shutil.which("claude.exe")
        if exe is None:
            sibling = os.path.join(os.path.dirname(found), "claude.exe")
            exe = sibling if os.path.isfile(sibling) else None
        if exe is not None:
            return [exe]
    return [found]


class ClaudeCodeDriver:
    name = "claude-code"

    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        *,
        effort: str = "low",
        max_budget_usd: float = 0.3,
        command: Sequence[str] | None = None,
        timeout_s: float = 120.0,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self.model = model
        self.effort = effort
        self.max_budget_usd = max_budget_usd
        self.timeout_s = timeout_s
        if command is not None:
            self._command = list(command)
        else:
            found = find_claude()
            if found is None:
                raise DriverError(
                    "the `claude` command was not found on PATH",
                    code="missing_cli",
                    retryable=False,
                )
            self._command = found
        self._base_env = dict(env) if env is not None else None
        self.calls_made = 0
        self.total_cost_usd = 0.0
        self.last_envelope: dict[str, Any] | None = None
        self.last_stderr: str = ""

    # ---- Driver protocol ------------------------------------------------------------------------
    def next_step(self, request: StepRequest) -> StepResponse:
        names = [t.name for t in request.tools]
        argv = self._argv(request.system, request.tools, names)
        prompt = render_transcript(request.messages)
        if sum(len(a) + 1 for a in argv) > MAX_COMMAND_CHARS:
            raise DriverError(
                "the system prompt and schema are too long for one command line",
                code="command_too_long",
                retryable=False,
            )
        t0 = time.perf_counter()
        stdout = self._run(argv, prompt)
        latency_ms = (time.perf_counter() - t0) * 1000.0
        envelope = _parse_envelope(stdout)
        self.last_envelope = envelope
        self.calls_made += 1
        cost = envelope.get("total_cost_usd")
        if isinstance(cost, int | float):
            self.total_cost_usd += float(cost)
        _raise_for_error(envelope)
        response = _to_response(envelope)
        response.latency_ms = round(latency_ms, 1)
        return response

    # ---- subprocess -----------------------------------------------------------------------------
    def _argv(self, system: str, tools: list[ToolSpec], names: list[str]) -> list[str]:
        return [
            *self._command,
            "-p",
            "--model",
            self.model,
            "--effort",
            self.effort,
            "--tools",
            "",
            "--setting-sources",
            "",
            "--strict-mcp-config",
            "--disable-slash-commands",
            "--no-session-persistence",
            "--system-prompt",
            build_system(system, tools),
            "--json-schema",
            json.dumps(step_json_schema(names), separators=(",", ":")),
            "--max-budget-usd",
            f"{self.max_budget_usd:g}",
            "--output-format",
            "json",
        ]

    def _child_env(self) -> dict[str, str]:
        env = dict(self._base_env if self._base_env is not None else os.environ)
        env.pop("CLAUDECODE", None)
        return env

    def _run(self, argv: list[str], prompt: str) -> str:
        with tempfile.TemporaryDirectory(prefix="pq-cc-", ignore_cleanup_errors=True) as cwd:
            try:
                proc = subprocess.run(
                    argv,
                    input=prompt,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    cwd=cwd,
                    env=self._child_env(),
                    timeout=self.timeout_s,
                    shell=False,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                raise DriverError(
                    f"the claude call took longer than {self.timeout_s:g} s and was stopped",
                    code="timeout",
                    retryable=False,
                ) from None
            except OSError as e:
                raise DriverError(
                    f"the claude command could not be started ({type(e).__name__})",
                    code="spawn_failed",
                    retryable=False,
                ) from None
        self.last_stderr = proc.stderr or ""
        if proc.returncode != 0 and not proc.stdout.strip():
            raise DriverError(
                f"claude exited with code {proc.returncode} and printed no result",
                code="cli_failed",
                retryable=True,
            )
        return proc.stdout


# ---- prompt rendering ---------------------------------------------------------------------------
def _render_specs(tools: list[ToolSpec]) -> str:
    return "\n".join(
        f"- {t.name}: {t.description}\n  input_schema: "
        f"{json.dumps(t.input_schema, sort_keys=True, separators=(',', ':'))}"
        for t in tools
    )


def build_system(system: str, tools: list[ToolSpec]) -> str:
    """The loop's system prompt, plus the tool specs unless it already lists every tool, plus the
    fixed note on the reply format. The added text does not change from step to step."""
    parts = [system]
    if tools and not all(f"- {t.name}: " in system for t in tools):
        parts.append(f"Tools you may name in tool_calls:\n{_render_specs(tools)}")
    parts.append(_DRIVER_NOTE)
    return "\n\n".join(parts)


def render_transcript(messages: list[Message]) -> str:
    """Plain text of the conversation so far, ending with the instruction to decide."""
    names: dict[str, str] = {}
    lines: list[str] = []
    step = 0
    for m in messages:
        if m.role == "assistant":
            step += 1
            lines.append(f"[assistant, step {step}]")
            for b in m.content:
                if isinstance(b, TextBlock):
                    lines.append(b.text)
                elif isinstance(b, ToolUseBlock):
                    names[b.id] = b.name
                    payload = json.dumps(b.input, separators=(",", ":"), ensure_ascii=False)
                    verb = "final output" if b.name == "final" else f"call {b.id} {b.name}"
                    lines.append(f"{verb} {payload}")
        else:
            lines.append("[user]" if step == 0 else "[tool results and server messages]")
            for b in m.content:
                if isinstance(b, TextBlock):
                    lines.append(b.text)
                elif isinstance(b, ToolResultBlock):
                    label = names.get(b.tool_use_id, "tool")
                    flag = "ERROR" if b.is_error else "ok"
                    lines.append(f"[result of {b.tool_use_id} {label}: {flag}]\n{b.content}")
        lines.append("")
    lines.append("Decide the next step.")
    return "\n".join(lines)


# ---- reply parsing ------------------------------------------------------------------------------
def _parse_envelope(stdout: str) -> dict[str, Any]:
    try:
        data = json.loads(stdout)
    except ValueError:
        raise DriverError(
            "claude printed output that is not JSON", code="bad_reply", retryable=True
        ) from None
    if isinstance(data, list):  # some versions print the event list
        data = next(
            (e for e in reversed(data) if isinstance(e, dict) and e.get("type") == "result"), None
        )
    if not isinstance(data, dict):
        raise DriverError("claude printed no result object", code="bad_reply", retryable=True)
    return data


def _raise_for_error(envelope: dict[str, Any]) -> None:
    if envelope.get("is_error") is True:
        subtype = str(envelope.get("subtype") or "error")
        status = envelope.get("api_error_status")
        transient = isinstance(status, int) and (status == 429 or status >= 500)
        raise DriverError(
            f"claude reported an error ({subtype})"
            + (f", API status {status}" if isinstance(status, int) else ""),
            code=f"cli_{subtype}",
            retryable=transient,
        )


def _problems(e: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in e.errors()[:5]
    )


def _int(value: Any) -> int:
    return value if isinstance(value, int) else 0


def _usage(envelope: dict[str, Any]) -> Usage:
    raw = envelope.get("usage")
    u: dict[str, Any] = raw if isinstance(raw, dict) else {}
    cost = envelope.get("total_cost_usd")
    return Usage(
        input_tokens=_int(u.get("input_tokens")),
        output_tokens=_int(u.get("output_tokens")),
        cache_read_tokens=_int(u.get("cache_read_input_tokens")),
        cache_write_tokens=_int(u.get("cache_creation_input_tokens")),
        cost_usd=float(cost) if isinstance(cost, int | float) else None,
    )


def _parse_input_json(raw: Any) -> tuple[dict[str, Any], str | None]:
    if not isinstance(raw, str):
        return {}, "input_json must be a string holding a JSON object"
    if not raw.strip():
        return {}, None
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as e:
        return {}, f"input_json is not valid JSON: {e.msg} at position {e.pos}"
    if not isinstance(value, dict):
        return {}, "input_json must be a JSON object"
    return value, None


def _to_response(envelope: dict[str, Any]) -> StepResponse:
    usage = _usage(envelope)
    stop = envelope.get("stop_reason")
    out = envelope.get("structured_output")
    if stop in ("refusal", "max_tokens") and not isinstance(out, dict):
        return StepResponse(
            decision=StepDecision(),
            usage=usage,
            stop_reason="refusal" if stop == "refusal" else "max_tokens",
        )
    if not isinstance(out, dict):
        raise DriverError(
            "claude returned no structured output", code="no_structured_output", retryable=True
        )

    note = out.get("note", "")
    raw_calls = out.get("tool_calls", [])
    if not isinstance(note, str) or not isinstance(raw_calls, list):
        raise DriverError(
            "structured output has the wrong shape", code="schema_validation", retryable=True
        )
    calls: list[ToolCallDecision] = []
    for item in raw_calls:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            raise DriverError(
                "a tool call in the structured output has the wrong shape",
                code="schema_validation",
                retryable=True,
            )
        parsed, error = _parse_input_json(item.get("input_json", ""))
        calls.append(ToolCallDecision(name=item["name"], input=parsed, input_error=error))

    final: FinalOutput | None = None
    raw_final = out.get("final")
    if raw_final is not None:
        try:
            final = FinalOutput.model_validate(raw_final)
        except ValidationError as e:
            raise DriverError(
                f"final output does not match the schema: {_problems(e)}",
                code="schema_validation",
                retryable=True,
            ) from None
    return StepResponse(
        decision=StepDecision(note=note, tool_calls=calls, final=final), usage=usage
    )
