"""AC15: the Anthropic driver follows the Messages API tool-use protocol.

Every test talks to tests/fixtures/fake_anthropic.py, a stdlib HTTP server on localhost, through the
real `anthropic` SDK. The fake is a hand-written copy of the protocol in the Claude API reference.
These tests prove the driver follows that protocol. They do not prove the live API behaves the same,
and the driver has not been run against the live API.

Most cases run through the repo's real loop (`run_agent`) with a FakeToolBox, so the request that
carries the tool results is built by the loop, not by the test.
"""

from __future__ import annotations

import copy
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest

from plainquery.agent.drivers.anthropic_driver import FINAL_TOOL, AnthropicDriver
from plainquery.agent.drivers.base import (
    Message,
    StepRequest,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
)
from plainquery.agent.loop import AgentRun, run_agent
from plainquery.agent.schemas import FinalOutput
from plainquery.agent.trace import StopReason
from plainquery.config import DEFAULT_MODEL
from plainquery.errors import DriverError
from plainquery.tools.registry import tool_specs
from tests.agent.scripted import (
    R1_METRIC_INPUT,
    R1_QUESTION,
    R1_RENDERED,
    FakeToolBox,
    decline,
    pickup_by_site_type,
    r1_final,
)
from tests.fixtures.fake_anthropic import (
    FakeAnthropic,
    Reply,
    error_reply,
    fake_anthropic,
    message_reply,
    text_block,
    text_reply,
    thinking_block,
    tool_use_block,
    tool_use_reply,
)


def final_use(tool_id: str, final: FinalOutput) -> dict[str, Any]:
    return tool_use_block(tool_id, FINAL_TOOL, final.model_dump(mode="json", exclude_none=True))


def r1_final_reply(tool_id: str = "toolu_final") -> Reply:
    return tool_use_reply(final_use(tool_id, r1_final()))


@contextmanager
def served(
    replies: list[Reply], **kw: Any
) -> Iterator[tuple[FakeAnthropic, AnthropicDriver, list[float]]]:
    sleeps: list[float] = []
    with fake_anthropic(replies) as fake:
        driver = AnthropicDriver(base_url=fake.url, api_key="test-key", sleep=sleeps.append, **kw)
        yield fake, driver, sleeps
        assert fake.unscripted == 0, "the driver made more requests than the test scripted"


def run_loop(
    driver: AnthropicDriver, toolbox: FakeToolBox | None = None, question: str = R1_QUESTION
) -> tuple[AgentRun, FakeToolBox]:
    tb = toolbox or FakeToolBox(query_results=[pickup_by_site_type()])
    return run_agent(question, driver=driver, toolbox=tb), tb


def simple_request(**kw: Any) -> StepRequest:
    base: dict[str, Any] = {
        "system": "You are a test agent.",
        "tools": tool_specs("governed"),
        "messages": [Message(role="user", content=[TextBlock(text="Question: hello")])],
        "step_index": 0,
        "max_tokens": 1500,
    }
    base.update(kw)
    return StepRequest(**base)


def tool_results(body_message: dict[str, Any]) -> list[dict[str, Any]]:
    return [b for b in body_message["content"] if b["type"] == "tool_result"]


# ---- the protocol, through the real loop --------------------------------------------------------
def test_ac15_parallel_tool_calls_come_back_in_one_user_message() -> None:
    replies = [
        tool_use_reply(
            tool_use_block("toolu_a", "describe_metric", {"metric_id": "pickup_rate"}),
            tool_use_block("toolu_b", "list_metrics", {}),
        ),
        tool_use_reply(tool_use_block("toolu_c", "run_metric", R1_METRIC_INPUT)),
        r1_final_reply(),
    ]
    with served(replies) as (fake, driver, _):
        run, tb = run_loop(driver)
    assert run.trace.outcome.kind == "answer"
    assert run.trace.outcome.text == R1_RENDERED
    assert len(fake.requests) == 3
    second = fake.requests[1].body["messages"]
    assert [m["role"] for m in second] == ["user", "assistant", "user"]
    assert [b["id"] for b in second[1]["content"] if b["type"] == "tool_use"] == [
        "toolu_a",
        "toolu_b",
    ]
    results = tool_results(second[2])
    assert [b["tool_use_id"] for b in results] == ["toolu_a", "toolu_b"]  # one message, call order
    assert len(second[2]["content"]) == 2
    assert [name for name, _ in tb.calls] == ["describe_metric", "list_metrics", "run_metric"]
    # the third request carries the second turn's single result, after the first user turn pair
    third = fake.requests[2].body["messages"]
    assert [m["role"] for m in third] == ["user", "assistant", "user", "assistant", "user"]
    assert [b["tool_use_id"] for b in tool_results(third[4])] == ["toolu_c"]


def test_ac15_results_follow_the_order_of_the_calls_whatever_the_loop_gives() -> None:
    assistant = Message(
        role="assistant",
        content=[
            ToolUseBlock(id="t1", name="list_metrics", input={}),
            ToolUseBlock(id="t2", name="describe_schema", input={}),
        ],
    )
    user = Message(
        role="user",
        content=[
            TextBlock(text="server note"),
            ToolResultBlock(tool_use_id="t2", content="two"),
            ToolResultBlock(tool_use_id="t1", content="one"),
        ],
    )
    request = simple_request(
        messages=[Message(role="user", content=[TextBlock(text="q")]), assistant, user]
    )
    with served([text_reply("ok")]) as (fake, driver, _):
        driver.next_step(request)
    content = fake.requests[0].body["messages"][2]["content"]
    assert [b["type"] for b in content] == ["tool_result", "tool_result", "text"]
    assert [b["tool_use_id"] for b in content[:2]] == ["t1", "t2"]


def test_ac15_thinking_block_is_resent_unchanged() -> None:
    thinking = thinking_block("sig-xyz", unknown_future_field={"kept": [1, 2]})
    redacted = {"type": "redacted_thinking", "data": "opaque-bytes"}
    replies = [
        message_reply(
            [
                thinking,
                redacted,
                text_block("looking"),
                tool_use_block("toolu_a", "list_metrics", {}),
            ],
            "tool_use",
        ),
        tool_use_reply(tool_use_block("toolu_b", "run_metric", R1_METRIC_INPUT)),
        r1_final_reply(),
    ]
    with served(replies) as (fake, driver, _):
        run, _ = run_loop(driver)
    assert run.trace.outcome.kind == "answer"
    assistant = fake.requests[1].body["messages"][1]
    assert assistant["role"] == "assistant"
    assert assistant["content"][0] == thinking  # equal, unknown field included
    assert assistant["content"][1] == redacted
    assert [b["type"] for b in assistant["content"]] == [
        "thinking",
        "redacted_thinking",
        "text",
        "tool_use",
    ]
    # still there on the third request, in the same place
    assert fake.requests[2].body["messages"][1]["content"][0] == thinking


def test_ac15_tool_error_is_sent_back_with_is_error() -> None:
    replies = [
        tool_use_reply(
            tool_use_block("toolu_ok", "list_metrics", {}),
            tool_use_block("toolu_bad", "describe_metric", {}),  # missing metric_id
        ),
        tool_use_reply(final_use("toolu_f", decline("The data has no revenue."))),
    ]
    with served(replies) as (fake, driver, _):
        run, _ = run_loop(driver)
    assert run.trace.outcome.kind == "decline"
    ok, bad = tool_results(fake.requests[1].body["messages"][2])
    assert ok["tool_use_id"] == "toolu_ok" and "is_error" not in ok
    assert bad["tool_use_id"] == "toolu_bad" and bad["is_error"] is True
    assert "metric_id" in bad["content"]


def test_ac15_refusal_stops_the_run_with_no_retry_and_runs_no_tool() -> None:
    replies = [
        message_reply(
            [text_block("I can't help with that."), tool_use_block("toolu_a", "list_metrics", {})],
            "refusal",
        )
    ]
    with served(replies) as (fake, driver, _):
        run, tb = run_loop(driver)
    assert run.trace.outcome.stop_reason is StopReason.MODEL_REFUSAL
    assert run.trace.steps[0].driver_stop == "refusal"
    assert len(fake.requests) == 1
    assert tb.calls == []  # the half-finished tool call was not run


def test_ac15_max_tokens_stops_the_run_and_is_never_read_as_an_answer() -> None:
    cut = tool_use_block("toolu_a", "run_metric", {"metric_id": "pickup_rate"})  # cut off
    replies = [message_reply([text_block("part of an"), cut], "max_tokens", output_tokens=1500)]
    with served(replies) as (fake, driver, _):
        run, tb = run_loop(driver)
    assert run.trace.outcome.stop_reason is StopReason.MAX_TOKENS
    assert run.trace.outcome.kind == "stopped"
    assert len(fake.requests) == 1
    assert tb.calls == []
    assert fake.requests[0].body["max_tokens"] == 1500  # the request's limit is what is sent


def test_ac15_two_final_schema_failures_in_a_row_stop_the_run() -> None:
    bad = tool_use_block("toolu_bad", FINAL_TOOL, {"kind": "answer", "text": "x" * 901})
    missing_kind = tool_use_block("toolu_bad2", FINAL_TOOL, {"text": "no kind"})
    replies = [
        tool_use_reply(tool_use_block("toolu_q", "run_metric", R1_METRIC_INPUT)),
        tool_use_reply(bad),
        tool_use_reply(missing_kind),
    ]
    with served(replies) as (fake, driver, _):
        run, _ = run_loop(driver)
    # each failed final is a tool error, and 2 in a row end the run (loop rule, AC14)
    assert run.trace.outcome.stop_reason is StopReason.REPEATED_TOOL_ERRORS
    (err,) = tool_results(fake.requests[2].body["messages"][4])
    assert err["tool_use_id"] == "toolu_bad" and err["is_error"] is True
    assert "final_answer input does not match the schema" in err["content"]
    assert "text" in err["content"]  # names the failing field


def test_ac15_one_schema_failure_on_the_final_is_repaired() -> None:
    bad = tool_use_block("toolu_bad", FINAL_TOOL, {"text": "no kind"})
    replies = [
        tool_use_reply(tool_use_block("toolu_q", "run_metric", R1_METRIC_INPUT)),
        tool_use_reply(bad),
        r1_final_reply("toolu_good"),
    ]
    with served(replies) as (fake, driver, _):
        run, _ = run_loop(driver)
    assert run.trace.outcome.kind == "answer" and run.trace.outcome.text == R1_RENDERED
    (err,) = tool_results(fake.requests[2].body["messages"][4])
    assert err["tool_use_id"] == "toolu_bad" and err["is_error"] is True
    assert run.trace.steps[1].calls[0].input_error is not None


def test_ac15_rejected_final_is_answered_on_the_final_tool_use_id() -> None:
    # A final the loop's checks reject (number typed into the text) comes back as is_error on the
    # id of the final_answer call, and the repaired final is accepted.
    bad = final_use("toolu_f1", FinalOutput(kind="answer", text="There were 47 sites.", claims=[]))
    replies = [
        tool_use_reply(tool_use_block("toolu_q", "run_metric", R1_METRIC_INPUT)),
        tool_use_reply(bad),
        r1_final_reply("toolu_f2"),
    ]
    with served(replies) as (fake, driver, _):
        run, _ = run_loop(driver)
    assert run.trace.outcome.kind == "answer"
    (res,) = tool_results(fake.requests[2].body["messages"][4])
    assert res["tool_use_id"] == "toolu_f1" and res["is_error"] is True
    assert "rejected" in res["content"]


def test_ac15_schema_enforcement_failed_is_a_retryable_typed_error_the_loop_retries_once() -> None:
    replies = [
        message_reply([], "schema_enforcement_failed"),
        tool_use_reply(final_use("toolu_f", decline("No revenue data."))),
    ]
    with served(replies) as (fake, driver, _):
        run, _ = run_loop(driver)
    assert run.trace.outcome.kind == "decline"
    assert len(fake.requests) == 2

    with (
        served([message_reply([], "schema_enforcement_failed")]) as (_, driver, _),
        pytest.raises(DriverError) as info,
    ):
        driver.next_step(simple_request())
    assert info.value.code == "schema_enforcement_failed" and info.value.retryable is True


def test_ac15_unexpected_stop_reason_is_a_typed_non_retryable_error() -> None:
    with (
        served([message_reply([text_block("x")], "pause_turn")]) as (_, driver, _),
        pytest.raises(DriverError) as info,
    ):
        driver.next_step(simple_request())
    assert info.value.code == "unexpected_stop_reason" and info.value.retryable is False


def test_ac15_text_only_reply_is_a_decision_with_a_note_and_no_calls() -> None:
    with served([text_reply("I think the answer is 42.")]) as (_, driver, _):
        resp = driver.next_step(simple_request())
    assert resp.decision.note == "I think the answer is 42."
    assert resp.decision.tool_calls == [] and resp.decision.final is None
    assert resp.stop_reason == "end"
    assert [type(b).__name__ for b in resp.assistant_blocks] == ["TextBlock"]


def test_ac15_text_only_replies_are_tool_errors_in_the_loop() -> None:
    replies = [text_reply("plain text"), text_reply("more plain text")]
    with served(replies) as (fake, driver, _):
        run, _ = run_loop(driver)
    assert run.trace.outcome.stop_reason is StopReason.REPEATED_TOOL_ERRORS
    feedback = fake.requests[1].body["messages"][2]["content"]
    assert feedback[0]["type"] == "text" and "no tool call" in feedback[0]["text"]


def test_ac15_final_answer_maps_to_the_decision_and_keeps_the_tool_use_id() -> None:
    reply = message_reply(
        [text_block("done"), final_use("toolu_fin", r1_final())], "tool_use", input_tokens=7
    )
    with served([reply]) as (_, driver, _):
        resp = driver.next_step(simple_request())
    d = resp.decision
    assert d.final == r1_final() and d.final_tool_use_id == "toolu_fin"
    assert d.note == "done" and d.tool_calls == []
    assert [b.type for b in resp.assistant_blocks] == ["text", "tool_use"]


def test_ac15_a_second_final_answer_in_one_step_is_an_errored_call() -> None:
    reply = tool_use_reply(final_use("toolu_1", r1_final()), final_use("toolu_2", r1_final()))
    with served([reply]) as (_, driver, _):
        d = driver.next_step(simple_request()).decision
    assert d.final_tool_use_id == "toolu_1"
    assert [(c.id, c.input_error is not None) for c in d.tool_calls] == [("toolu_2", True)]


# ---- request shape ------------------------------------------------------------------------------
def test_ac15_request_carries_cache_markers_and_no_forced_tool_choice() -> None:
    request = simple_request()
    with served([text_reply("ok")]) as (fake, driver, _):
        driver.next_step(request)
    rec = fake.requests[0]
    body = rec.body
    assert rec.path == "/v1/messages" and rec.headers["authorization"] == "Bearer test-key"
    assert "tool_choice" not in body and "thinking" not in body
    system = body["system"]
    assert isinstance(system, list) and len(system) == 1
    assert system[0]["cache_control"] == {"type": "ephemeral"}
    assert system[0]["text"].startswith(request.system)
    tools = body["tools"]
    assert [t["name"] for t in tools] == [s.name for s in request.tools] + [FINAL_TOOL]
    assert tools[-1]["cache_control"] == {"type": "ephemeral"}
    assert all("cache_control" not in t for t in tools[:-1])
    assert all("strict" not in t for t in tools)
    assert tools[-1]["input_schema"] == FinalOutput.model_json_schema()
    assert tools[0]["input_schema"] == request.tools[0].input_schema
    last = body["messages"][-1]["content"][-1]
    assert last["cache_control"] == {"type": "ephemeral"}
    assert body["max_tokens"] == 1500
    breakpoints = sum(
        "cache_control" in b
        for b in [*system, *tools, *(c for m in body["messages"] for c in m["content"])]
    )
    assert breakpoints == 3  # the API allows 4


def test_ac15_model_defaults_to_the_config_default_and_can_be_overridden() -> None:
    with served([text_reply("a"), text_reply("b")]) as (fake, driver, _):
        assert driver.model == DEFAULT_MODEL
        driver.next_step(simple_request())
        driver.model = "claude-sonnet-5-6"
        driver.next_step(simple_request())
    assert [r.body["model"] for r in fake.requests] == [DEFAULT_MODEL, "claude-sonnet-5-6"]
    with served([text_reply("a")], effort="low") as (fake, driver, _):
        driver.next_step(simple_request())
    assert fake.requests[0].body["output_config"] == {"effort": "low"}

    code = (
        "import os; os.environ.pop('PLAINQUERY_MODEL', None); "
        "from plainquery.config import DEFAULT_MODEL; print(DEFAULT_MODEL)"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    ).stdout.strip()
    assert out == "claude-opus-5-6"
    assert AnthropicDriver("claude-haiku-5-5", api_key="k").model == "claude-haiku-5-5"


def test_ac15_usage_includes_cache_read_and_write_tokens() -> None:
    reply = text_reply("ok", input_tokens=11, output_tokens=22, cache_read=33, cache_write=44)
    with served([reply]) as (_, driver, _):
        resp = driver.next_step(simple_request())
    u = resp.usage
    assert (u.input_tokens, u.output_tokens, u.cache_read_tokens, u.cache_write_tokens) == (
        11,
        22,
        33,
        44,
    )
    assert u.cost_usd is None  # no prices are invented
    assert resp.latency_ms > 0


def test_ac15_the_request_is_not_mutated_and_empty_text_is_not_sent() -> None:
    request = simple_request(
        messages=[
            Message(role="user", content=[TextBlock(text="q")]),
            Message(role="assistant", content=[TextBlock(text=""), TextBlock(text="note")]),
            Message(role="user", content=[TextBlock(text="go on")]),
        ]
    )
    before = copy.deepcopy(request)
    with served([text_reply("ok")]) as (fake, driver, _):
        driver.next_step(request)
    assert request == before
    assert fake.requests[0].body["messages"][1]["content"] == [{"type": "text", "text": "note"}]


def test_ac15_a_loop_built_final_named_final_is_sent_as_final_answer() -> None:
    request = simple_request(
        messages=[
            Message(role="user", content=[TextBlock(text="q")]),
            Message(
                role="assistant", content=[ToolUseBlock(id="toolu_f", name="final", input={"k": 1})]
            ),
            Message(
                role="user",
                content=[ToolResultBlock(tool_use_id="toolu_f", content="rejected", is_error=True)],
            ),
        ]
    )
    with served([text_reply("ok")]) as (fake, driver, _):
        driver.next_step(request)
    block = fake.requests[0].body["messages"][1]["content"][0]
    assert block["name"] == FINAL_TOOL and block["id"] == "toolu_f"


# ---- retries and typed errors -------------------------------------------------------------------
def test_ac15_429_with_retry_after_waits_then_succeeds() -> None:
    replies = [
        error_reply(429, "rate_limit_error", "slow down", {"retry-after": "2"}),
        text_reply("ok"),
    ]
    with served(replies) as (fake, driver, sleeps):
        resp = driver.next_step(simple_request())
    assert resp.decision.note == "ok"
    assert len(fake.requests) == 2 and fake.requests[0].body == fake.requests[1].body
    assert sleeps == [2.0]


def test_ac15_429_twice_is_a_typed_non_retryable_failure() -> None:
    reply = error_reply(429, "rate_limit_error", "slow down", {"retry-after": "1"})
    with (
        served([reply, reply]) as (fake, driver, sleeps),
        pytest.raises(DriverError) as info,
    ):
        driver.next_step(simple_request())
    assert info.value.code == "rate_limited" and info.value.retryable is False
    assert len(fake.requests) == 2 and sleeps == [1.0]


def test_ac15_429_asking_for_a_very_long_wait_is_not_waited_for() -> None:
    reply = error_reply(429, "rate_limit_error", "slow down", {"retry-after": "3600"})
    with (
        served([reply], max_retry_wait_s=30.0) as (fake, driver, sleeps),
        pytest.raises(DriverError) as info,
    ):
        driver.next_step(simple_request())
    assert info.value.code == "rate_limited" and info.value.retryable is False
    assert len(fake.requests) == 1 and sleeps == []


def test_ac15_529_twice_is_one_retry_then_a_typed_failure_the_loop_does_not_retry() -> None:
    reply = error_reply(529, "overloaded_error", "Overloaded")
    with served([reply, reply]) as (fake, driver, sleeps):
        run, _ = run_loop(driver)
    assert run.trace.outcome.stop_reason is StopReason.DRIVER_ERROR
    assert len(fake.requests) == 2  # exactly one retry, and the loop did not add another
    assert sleeps == [1.0]
    assert run.trace.outcome.reason is not None and "overloaded" in run.trace.outcome.reason


def test_ac15_529_then_success_and_500_then_success() -> None:
    for status, kind in ((529, "overloaded_error"), (500, "api_error"), (503, "api_error")):
        with served([error_reply(status, kind, "try later"), text_reply("ok")]) as (
            fake,
            driver,
            sleeps,
        ):
            assert driver.next_step(simple_request()).decision.note == "ok"
        assert len(fake.requests) == 2 and sleeps == [1.0]


def test_ac15_connection_failure_gets_one_retry_then_a_typed_error() -> None:
    sleeps: list[float] = []
    with fake_anthropic([]) as fake:
        url = fake.url
    driver = AnthropicDriver(base_url=url, api_key="k", sleep=sleeps.append)  # nothing listens now
    with pytest.raises(DriverError) as info:
        driver.next_step(simple_request())
    assert info.value.code == "connection_error" and info.value.retryable is False
    assert sleeps == [1.0]


@pytest.mark.parametrize(
    ("status", "kind", "code"),
    [
        (400, "invalid_request_error", "invalid_request"),
        (401, "authentication_error", "authentication_failed"),
        (403, "permission_error", "permission_denied"),
        (404, "not_found_error", "not_found"),
        (413, "request_too_large", "request_too_large"),
    ],
)
def test_ac15_client_errors_are_typed_and_never_retried(status: int, kind: str, code: str) -> None:
    reply = error_reply(status, kind, "tool_choice: type 'tool' is not supported for this model")
    with (
        served([reply]) as (fake, driver, sleeps),
        pytest.raises(DriverError) as info,
    ):
        driver.next_step(simple_request())
    e = info.value
    assert e.code == code and e.retryable is False
    assert "tool_choice" in e.message and "test-key" not in e.message
    assert len(fake.requests) == 1 and sleeps == []


def test_ac15_a_reply_that_is_not_json_is_a_typed_error() -> None:
    with (
        served([Reply(200, raw=b"<html>gateway</html>")]) as (_, driver, _),
        pytest.raises(DriverError) as info,
    ):
        driver.next_step(simple_request())
    assert info.value.code == "bad_reply" and info.value.retryable is False


def test_ac15_missing_api_key_is_a_typed_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    with pytest.raises(DriverError) as info:
        AnthropicDriver(base_url="http://127.0.0.1:9").next_step(simple_request())
    assert info.value.code == "missing_api_key"
    assert info.value.retryable is False


def test_ac15_a_tool_may_not_shadow_the_pseudo_tool() -> None:
    spec = tool_specs("governed")[0].model_copy(update={"name": FINAL_TOOL})
    with (
        served([]) as (_, driver, _),
        pytest.raises(DriverError) as info,
    ):
        driver.next_step(simple_request(tools=[spec]))
    assert info.value.code == "invalid_request"


def test_ac15_importing_the_drivers_package_loads_neither_driver_nor_the_sdk() -> None:
    code = (
        "import sys; import plainquery.agent.drivers as d; "
        "bad = [m for m in ('anthropic', 'plainquery.agent.drivers.anthropic_driver', "
        "'plainquery.agent.drivers.claude_code') if m in sys.modules]; "
        "print(bad)"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    ).stdout.strip()
    assert out == "[]"
