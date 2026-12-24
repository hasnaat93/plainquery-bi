"""Messages API driver: one model step per call, the repo's loop owns the loop.

The protocol points below come from the Claude API reference (tool-use.md, tool-use-concepts.md,
prompt-caching.md, python README). They are the only evidence for them: this driver was tested
against tests/fixtures/fake_anthropic.py and has NEVER been run against the live API.

  * Tools are the ToolSpecs plus one pseudo-tool, `final_answer`, whose input schema is
    FinalOutput. The model gives its final output by calling it. No `tool_choice` is sent (forced
    tool use is a 400 on claude-opus-5-6), no `strict`, no `thinking` parameter (thinking is always
    on for that model).
  * Results of parallel tool calls from one assistant turn go in ONE user message. Their order
    follows the tool_use order of that turn. The tool_result blocks come first in the message.
  * Thinking blocks (and any block type this driver does not know) are kept as the raw JSON the API
    sent and are sent back unchanged. The response body is read as raw JSON, not through SDK models,
    so a field the SDK types do not know is not lost.
  * `is_error: true` marks a failed tool result.
  * Stop reasons: `tool_use` and `end_turn` are decisions. `refusal` and `max_tokens` are returned
    as such with no calls (a cut-off tool input is never run). `schema_enforcement_failed` is a
    retryable DriverError. `pause_turn` and anything else is a non-retryable DriverError.
  * Retries: the SDK's own retries are off. 429 (waits `retry-after`), 529, other 5xx and network
    errors get ONE retry here, then DriverError(retryable=False). The loop retries a retryable
    DriverError once more, so this driver never does the second retry for a transport failure.
  * `cache_control` is on the system block, on the last tool and on the last block of the last
    message (three of the four allowed breakpoints).

A `final_answer` call whose input does not match FinalOutput is returned as a tool call with
`input_error` set. The loop answers its id with an is_error result, and the model can repair it.

Lazy-imports `anthropic`.
"""

from __future__ import annotations

import copy
import time
from collections.abc import Callable
from typing import Any

from pydantic import ValidationError

from plainquery.agent.drivers.base import (
    Block,
    Message,
    OpaqueBlock,
    StepRequest,
    StepResponse,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
)
from plainquery.agent.schemas import FinalOutput, StepDecision, ToolCallDecision
from plainquery.agent.trace import Usage
from plainquery.config import DEFAULT_MODEL
from plainquery.errors import DriverError
from plainquery.tools.registry import ToolSpec

FINAL_TOOL = "final_answer"

_FINAL_DESCRIPTION = (
    "Give your final output. Call this exactly once, as the last thing you do, when you have what "
    "you need to answer, to ask one clarifying question, or to decline. Do not call any other tool "
    "in the same step, and do not write the final output as plain text."
)
_SYSTEM_NOTE = (
    "Driver note: this session has no JSON reply format. Call tools to do the work. Give the "
    "final output by calling the tool `final_answer`, whose input is the final object described "
    "under 'Final output contract'. Do not reply in plain text."
)
_CACHE = {"type": "ephemeral"}
_MAX_ERROR_CHARS = 300
_CLIENT_ERROR_CODES = {
    400: "invalid_request",
    401: "authentication_failed",
    403: "permission_denied",
    404: "not_found",
    413: "request_too_large",
    422: "invalid_request",
}


class AnthropicDriver:
    name = "anthropic"

    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        effort: str | None = None,
        timeout_s: float = 60.0,
        max_retry_wait_s: float = 60.0,
        retry_backoff_s: float = 1.0,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        import anthropic

        self.model = model
        self.effort = effort
        self._max_retry_wait_s = max_retry_wait_s
        self._retry_backoff_s = retry_backoff_s
        self._sleep = sleep
        try:
            self._client = anthropic.Anthropic(
                api_key=api_key, base_url=base_url, max_retries=0, timeout=timeout_s
            )
        except anthropic.AnthropicError:
            raise DriverError(
                "no API key: set ANTHROPIC_API_KEY or pass api_key",
                code="missing_api_key",
                retryable=False,
            ) from None

    # ---- Driver protocol ------------------------------------------------------------------------
    def next_step(self, request: StepRequest) -> StepResponse:
        body = self._build_body(request)
        t0 = time.perf_counter()
        data = self._post(body)
        latency_ms = (time.perf_counter() - t0) * 1000.0
        response = _parse_response(data)
        response.latency_ms = round(latency_ms, 1)
        return response

    # ---- request --------------------------------------------------------------------------------
    def _build_body(self, request: StepRequest) -> dict[str, Any]:
        if any(t.name == FINAL_TOOL for t in request.tools):
            raise DriverError(
                f"a tool may not be named {FINAL_TOOL!r}", code="invalid_request", retryable=False
            )
        tools = [_tool_param(t) for t in request.tools]
        tools.append(
            {
                "name": FINAL_TOOL,
                "description": _FINAL_DESCRIPTION,
                "input_schema": FinalOutput.model_json_schema(),
            }
        )
        tools[-1]["cache_control"] = dict(_CACHE)
        messages = _to_api_messages(request.messages)
        if messages:
            messages[-1]["content"][-1]["cache_control"] = dict(_CACHE)
        body: dict[str, Any] = {
            "model": self.model,
            "max_tokens": request.max_tokens,
            "system": [
                {
                    "type": "text",
                    "text": f"{request.system}\n\n{_SYSTEM_NOTE}",
                    "cache_control": dict(_CACHE),
                }
            ],
            "tools": tools,
            "messages": messages,
        }
        if self.effort:
            body["output_config"] = {"effort": self.effort}
        return body

    # ---- transport with one retry ---------------------------------------------------------------
    def _post(self, body: dict[str, Any]) -> dict[str, Any]:
        import anthropic

        attempt = 0
        while True:
            wait: float | None
            try:
                raw = self._client.messages.with_raw_response.create(**body)
                data = raw.http_response.json()
            except anthropic.APIStatusError as e:
                wait, why = _classify_status(e, self._max_retry_wait_s, self._retry_backoff_s)
                if wait is None or attempt >= 1:
                    raise _status_error(e, why, retried=wait is not None) from None
            except (anthropic.APIConnectionError, anthropic.APITimeoutError):
                if attempt >= 1:
                    raise DriverError(
                        "the Messages API could not be reached after one retry",
                        code="connection_error",
                        retryable=False,
                    ) from None
                wait = self._retry_backoff_s
            except ValueError:
                raise DriverError(
                    "the Messages API reply was not JSON", code="bad_reply", retryable=False
                ) from None
            except TypeError as e:
                # the SDK raises a TypeError at request time when no credentials are set
                if "authentication" not in str(e).lower():
                    raise
                raise DriverError(
                    "no API key: set ANTHROPIC_API_KEY or pass api_key",
                    code="missing_api_key",
                    retryable=False,
                ) from None
            except anthropic.AnthropicError as e:
                raise DriverError(
                    f"the Messages API client failed: {type(e).__name__}",
                    code="driver_failed",
                    retryable=False,
                ) from None
            else:
                if not isinstance(data, dict):
                    raise DriverError(
                        "the Messages API reply was not a JSON object",
                        code="bad_reply",
                        retryable=False,
                    )
                return data
            attempt += 1
            self._sleep(wait)


def _tool_param(spec: ToolSpec) -> dict[str, Any]:
    return {
        "name": spec.name,
        "description": spec.description,
        "input_schema": copy.deepcopy(spec.input_schema),
    }


def _retry_after_s(e: Any) -> float | None:
    value = e.response.headers.get("retry-after")
    if value is None:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        return None  # an HTTP date: not supported, treated as absent


def _classify_status(e: Any, max_wait: float, backoff: float) -> tuple[float | None, str]:
    """(seconds to wait before the one retry, or None when the status is not retried; label)."""
    status = int(e.status_code)
    if status == 429:
        after = _retry_after_s(e)
        if after is None:
            return backoff, "rate_limited"
        if after > max_wait:
            return None, "rate_limited"  # asked to wait longer than the driver is willing to
        return after, "rate_limited"
    if status == 529:
        return backoff, "overloaded"
    if status >= 500:
        return backoff, "api_unavailable"
    return None, "client_error"


def _api_message(e: Any) -> str:
    body = getattr(e, "body", None)
    msg = ""
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict):
            msg = str(err.get("message", ""))
    return " ".join(msg.split())[:_MAX_ERROR_CHARS]


def _status_error(e: Any, why: str, *, retried: bool) -> DriverError:
    status = int(e.status_code)
    detail = _api_message(e)
    suffix = f": {detail}" if detail else ""
    if why == "client_error":
        return DriverError(
            f"the Messages API rejected the request (HTTP {status}){suffix}",
            code=_CLIENT_ERROR_CODES.get(status, f"api_error_{status}"),
            retryable=False,
        )
    tail = " after one retry" if retried else " (its retry-after is longer than the driver waits)"
    return DriverError(
        f"the Messages API answered HTTP {status}{tail}{suffix}", code=why, retryable=False
    )


# ---- messages to the API ------------------------------------------------------------------------
def _block_to_api(block: Block) -> dict[str, Any] | None:
    if isinstance(block, TextBlock):
        return {"type": "text", "text": block.text} if block.text else None  # API: no empty text
    if isinstance(block, ToolUseBlock):
        # The loop's fallback rebuilds a final as a tool named "final"; the API only knows the
        # pseudo-tool's real name.
        name = FINAL_TOOL if block.name == "final" else block.name
        return {"type": "tool_use", "id": block.id, "name": name, "input": dict(block.input)}
    if isinstance(block, ToolResultBlock):
        out: dict[str, Any] = {
            "type": "tool_result",
            "tool_use_id": block.tool_use_id,
            "content": block.content,
        }
        if block.is_error:
            out["is_error"] = True
        return out
    return copy.deepcopy(block.raw)  # OpaqueBlock, sent back as received


def _to_api_messages(messages: list[Message]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    previous_ids: list[str] = []
    for m in messages:
        blocks = [b for b in (_block_to_api(x) for x in m.content) if b is not None]
        if m.role == "assistant":
            previous_ids = [x.id for x in m.content if isinstance(x, ToolUseBlock)]
        else:
            # one user message, tool_result blocks first and in the order of the calls
            order = {tid: i for i, tid in enumerate(previous_ids)}
            results = sorted(
                (b for b in blocks if b["type"] == "tool_result"),
                key=lambda b: order.get(b["tool_use_id"], len(order)),
            )
            blocks = results + [b for b in blocks if b["type"] != "tool_result"]
            previous_ids = []
        if not blocks:
            raise DriverError(
                "a message has no content the API accepts", code="invalid_request", retryable=False
            )
        out.append({"role": m.role, "content": blocks})
    return out


# ---- response from the API ----------------------------------------------------------------------
def _int(value: Any) -> int:
    return value if isinstance(value, int) else 0


def _usage(data: dict[str, Any]) -> Usage:
    raw = data.get("usage")
    u: dict[str, Any] = raw if isinstance(raw, dict) else {}
    return Usage(
        input_tokens=_int(u.get("input_tokens")),
        output_tokens=_int(u.get("output_tokens")),
        cache_read_tokens=_int(u.get("cache_read_input_tokens")),
        cache_write_tokens=_int(u.get("cache_creation_input_tokens")),
        cost_usd=None,  # no price table here, so no invented cost
    )


def _problems(e: ValidationError) -> str:
    items = [f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in e.errors()[:5]]
    return "; ".join(items)


def _parse_response(data: dict[str, Any]) -> StepResponse:
    stop = data.get("stop_reason")
    usage = _usage(data)
    raw_content = data.get("content")
    content: list[Any] = raw_content if isinstance(raw_content, list) else []

    if stop == "schema_enforcement_failed":
        raise DriverError(
            "the model output never matched the schema (schema_enforcement_failed)",
            code="schema_enforcement_failed",
            retryable=True,
        )
    if stop not in ("end_turn", "tool_use", "stop_sequence", "refusal", "max_tokens"):
        raise DriverError(
            f"the model stopped with stop_reason {stop!r}",
            code="unexpected_stop_reason",
            retryable=False,
        )

    texts = [
        str(b["text"])
        for b in content
        if isinstance(b, dict) and b.get("type") == "text" and b.get("text")
    ]
    note = "\n".join(texts).strip()
    if stop in ("refusal", "max_tokens"):
        # never run tools or read a final from a refused or cut-off turn
        return StepResponse(
            decision=StepDecision(note=note),
            usage=usage,
            stop_reason="refusal" if stop == "refusal" else "max_tokens",
        )

    blocks: list[Block] = []
    calls: list[ToolCallDecision] = []
    final: FinalOutput | None = None
    final_id: str | None = None
    for raw in content:
        if not isinstance(raw, dict):
            continue
        kind = raw.get("type")
        if kind == "text":
            if raw.get("text"):
                blocks.append(TextBlock(text=str(raw["text"])))
        elif kind == "tool_use":
            tool_id, name = str(raw.get("id", "")), str(raw.get("name", ""))
            raw_input = raw.get("input")
            tool_input: dict[str, Any] = raw_input if isinstance(raw_input, dict) else {}
            blocks.append(ToolUseBlock(id=tool_id, name=name, input=tool_input))
            if name != FINAL_TOOL:
                calls.append(ToolCallDecision(name=name, input=tool_input, id=tool_id))
            elif final is None and final_id is None:
                try:
                    final = FinalOutput.model_validate(tool_input)
                    final_id = tool_id
                except ValidationError as e:
                    calls.append(
                        ToolCallDecision(
                            name=name,
                            input=tool_input,
                            id=tool_id,
                            input_error=(
                                f"final_answer input does not match the schema: {_problems(e)}"
                            ),
                        )
                    )
            else:
                calls.append(
                    ToolCallDecision(
                        name=name,
                        input=tool_input,
                        id=tool_id,
                        input_error="only one final_answer call is allowed in a step",
                    )
                )
        else:
            blocks.append(OpaqueBlock(raw=copy.deepcopy(raw)))  # thinking and unknown types

    return StepResponse(
        decision=StepDecision(note=note, tool_calls=calls, final=final, final_tool_use_id=final_id),
        usage=usage,
        stop_reason="end",
        assistant_blocks=blocks,
    )
