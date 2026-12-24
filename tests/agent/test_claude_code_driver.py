"""The claude-code driver: argument list, stdin transcript, child environment, parsing, errors.

The real `claude` is replaced by a small Python script passed through the driver's `command`
parameter. The stub records what it was given (arguments, stdin, environment flag, working
directory) in a JSON-lines file and prints a canned envelope. Only the test marked `model` makes a
real call, and only when run with `-m model`.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any

import pytest

from plainquery.agent.drivers.base import (
    Message,
    StepRequest,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
)
from plainquery.agent.drivers.claude_code import (
    MAX_COMMAND_CHARS,
    ClaudeCodeDriver,
    build_system,
    find_claude,
)
from plainquery.agent.loop import run_agent
from plainquery.agent.prompts import build_system_prompt
from plainquery.agent.schemas import step_json_schema
from plainquery.agent.trace import StopReason
from plainquery.config import DEFAULT_MODEL
from plainquery.errors import DriverError
from plainquery.tools.registry import tool_specs
from tests.agent.scripted import (
    R1_METRIC_INPUT,
    R1_QUESTION,
    R1_RENDERED,
    FakeToolBox,
    pickup_by_site_type,
    r1_final,
)

STUB = textwrap.dedent(
    """
    import json, os, sys, time

    record = {
        "argv": sys.argv[1:],
        "stdin": sys.stdin.read(),
        "claudecode_in_env": "CLAUDECODE" in os.environ,
        "cwd": os.getcwd(),
        "cwd_entries": os.listdir("."),
    }
    with open(os.environ["STUB_LOG"], "a", encoding="utf-8") as f:
        f.write(json.dumps(record) + "\\n")
    time.sleep(float(os.environ.get("STUB_SLEEP", "0")))
    seq = os.environ.get("STUB_SEQ")
    if seq:
        with open(seq, encoding="utf-8") as f:
            items = json.load(f)
        n = sum(1 for _ in open(os.environ["STUB_LOG"], encoding="utf-8")) - 1
        out = items[n]
    else:
        out = open(os.environ["STUB_OUT"], encoding="utf-8").read()
    sys.stdout.write(out if isinstance(out, str) else json.dumps(out))
    sys.exit(int(os.environ.get("STUB_EXIT", "0")))
    """
)


def envelope(structured: Any = None, **over: Any) -> dict[str, Any]:
    """A result envelope shaped like `claude -p --output-format json`."""
    env: dict[str, Any] = {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "duration_ms": 4321,
        "result": "",
        "stop_reason": "end_turn",
        "total_cost_usd": 0.0123,
        "usage": {
            "input_tokens": 12,
            "output_tokens": 34,
            "cache_read_input_tokens": 56,
            "cache_creation_input_tokens": 78,
        },
        "structured_output": structured,
    }
    env.update(over)
    return env


def decision(note: str = "n", calls: list[tuple[str, str]] | None = None, final: Any = None) -> Any:
    return {
        "note": note,
        "tool_calls": [{"name": n, "input_json": j} for n, j in (calls or [])],
        "final": final,
    }


class Stub:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.script = tmp_path / "claude_stub.py"
        self.script.write_text(STUB, encoding="utf-8")
        self.log = tmp_path / "stub.log"
        self.out = tmp_path / "stub_out.txt"
        self.seq = tmp_path / "stub_seq.json"
        monkeypatch.setenv("STUB_LOG", str(self.log))
        monkeypatch.setenv("STUB_OUT", str(self.out))
        monkeypatch.setenv("STUB_SEQ", "")
        self.monkeypatch = monkeypatch

    def reply(self, out: Any) -> None:
        self.out.write_text(out if isinstance(out, str) else json.dumps(out), encoding="utf-8")

    def sequence(self, items: list[Any]) -> None:
        self.seq.write_text(json.dumps(items), encoding="utf-8")
        self.monkeypatch.setenv("STUB_SEQ", str(self.seq))

    def driver(self, **kw: Any) -> ClaudeCodeDriver:
        return ClaudeCodeDriver(command=[sys.executable, str(self.script)], **kw)

    def calls(self) -> list[dict[str, Any]]:
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]


@pytest.fixture
def stub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Stub:
    return Stub(tmp_path, monkeypatch)


def request_with(**kw: Any) -> StepRequest:
    base: dict[str, Any] = {
        "system": "You are a test agent.",
        "tools": tool_specs("governed"),
        "messages": [Message(role="user", content=[TextBlock(text="Question: hello")])],
        "step_index": 0,
        "max_tokens": 1500,
    }
    base.update(kw)
    return StepRequest(**base)


# ---- the command that is run --------------------------------------------------------------------
def test_ac15_command_is_an_argument_list_with_exactly_the_planned_flags(stub: Stub) -> None:
    stub.reply(envelope(decision()))
    request = request_with()
    stub.driver().next_step(request)
    (rec,) = stub.calls()
    argv = rec["argv"]
    names = [t.name for t in request.tools]
    system_value = argv[argv.index("--system-prompt") + 1]
    schema_value = argv[argv.index("--json-schema") + 1]
    expected = [
        "-p",
        "--model", DEFAULT_MODEL,
        "--effort", "low",
        "--tools", "",
        "--setting-sources", "",
        "--strict-mcp-config",
        "--disable-slash-commands",
        "--no-session-persistence",
        "--system-prompt", system_value,
        "--json-schema", schema_value,
        "--max-budget-usd", "0.3",
        "--output-format", "json",
    ]  # fmt: skip
    assert argv == expected
    assert system_value.startswith("You are a test agent.")
    assert json.loads(schema_value) == step_json_schema(names)
    assert "Question: hello" not in " ".join(argv)  # the prompt goes through stdin, not argv


def test_ac15_model_effort_and_budget_can_be_set(stub: Stub) -> None:
    stub.reply(envelope(decision()))
    stub.driver(effort="medium", max_budget_usd=0.05).next_step(request_with())
    argv = stub.calls()[0]["argv"]
    assert argv[argv.index("--effort") + 1] == "medium"
    assert argv[argv.index("--max-budget-usd") + 1] == "0.05"
    assert argv[argv.index("--model") + 1] == DEFAULT_MODEL
    d = ClaudeCodeDriver("claude-sonnet-5-6", command=[sys.executable, str(stub.script)])
    d.next_step(request_with())
    argv = stub.calls()[1]["argv"]
    assert argv[argv.index("--model") + 1] == "claude-sonnet-5-6" == d.model


def test_ac15_the_child_is_spawned_without_a_shell(
    stub: Stub, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub.reply(envelope(decision()))
    seen: dict[str, Any] = {}
    real = subprocess.run

    def spy(args: Any, **kw: Any) -> Any:
        seen["args"], seen["kw"] = args, kw
        return real(args, **kw)

    monkeypatch.setattr(subprocess, "run", spy)
    stub.driver().next_step(request_with())
    assert isinstance(seen["args"], list) and seen["kw"]["shell"] is False
    assert seen["kw"]["encoding"] == "utf-8" and seen["kw"]["timeout"] == 120.0


def test_ac15_stdin_carries_the_transcript_ending_with_the_instruction(stub: Stub) -> None:
    stub.reply(envelope(decision()))
    messages = [
        Message(role="user", content=[TextBlock(text="Question: how many lockers?")]),
        Message(
            role="assistant",
            content=[
                TextBlock(text="reading the definition"),
                ToolUseBlock(id="c1_1", name="describe_metric", input={"metric_id": "pickup_rate"}),
                ToolUseBlock(id="c1_2", name="run_sql", input={"sql": "SELECT 1", "purpose": "x"}),
            ],
        ),
        Message(
            role="user",
            content=[
                ToolResultBlock(tool_use_id="c1_1", content="DEFINITION-TEXT"),
                ToolResultBlock(tool_use_id="c1_2", content="GUARD-REASONS", is_error=True),
            ],
        ),
    ]
    stub.driver().next_step(request_with(messages=messages))
    stdin = stub.calls()[0]["stdin"]
    assert "Question: how many lockers?" in stdin
    assert "reading the definition" in stdin
    assert 'call c1_1 describe_metric {"metric_id":"pickup_rate"}' in stdin
    assert "[result of c1_1 describe_metric: ok]\nDEFINITION-TEXT" in stdin
    assert "[result of c1_2 run_sql: ERROR]\nGUARD-REASONS" in stdin
    assert stdin.index("reading the definition") < stdin.index("DEFINITION-TEXT")
    assert stdin.rstrip().endswith("Decide the next step.")


def test_ac15_claudecode_is_removed_from_the_child_environment_only(
    stub: Stub, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUDECODE", "1")
    stub.reply(envelope(decision()))
    stub.driver().next_step(request_with())
    assert stub.calls()[0]["claudecode_in_env"] is False
    assert os.environ["CLAUDECODE"] == "1"  # the parent is untouched


def test_ac15_the_child_runs_in_an_empty_temp_directory_that_is_removed(stub: Stub) -> None:
    stub.reply(envelope(decision()))
    stub.driver().next_step(request_with())
    rec = stub.calls()[0]
    assert rec["cwd_entries"] == []
    assert Path(rec["cwd"]).resolve() != Path.cwd().resolve()
    assert not Path(rec["cwd"]).exists()


def test_ac15_stdin_is_not_the_only_place_a_long_prompt_could_go(stub: Stub) -> None:
    # a transcript far longer than a Windows command line still works because it is on stdin
    stub.reply(envelope(decision()))
    long_text = "x" * 200_000
    msg = Message(role="user", content=[TextBlock(text=long_text)])
    stub.driver().next_step(request_with(messages=[msg]))
    assert long_text in stub.calls()[0]["stdin"]


def test_ac15_an_oversized_command_line_is_a_typed_error_and_nothing_is_spawned(
    stub: Stub,
) -> None:
    stub.reply(envelope(decision()))
    with pytest.raises(DriverError) as info:
        stub.driver().next_step(request_with(system="s" * MAX_COMMAND_CHARS))
    assert info.value.code == "command_too_long" and info.value.retryable is False
    assert not stub.log.exists()


# ---- reading the reply --------------------------------------------------------------------------
def test_ac15_structured_output_becomes_a_decision_with_usage_and_cost(stub: Stub) -> None:
    out = decision(
        "two calls",
        [
            ("describe_metric", '{"metric_id": "pickup_rate"}'),
            ("list_metrics", "{}"),
            ("describe_schema", ""),
        ],
    )
    stub.reply(envelope(out))
    resp = stub.driver().next_step(request_with())
    d = resp.decision
    assert d.note == "two calls" and d.final is None
    assert [(c.name, c.input, c.input_error) for c in d.tool_calls] == [
        ("describe_metric", {"metric_id": "pickup_rate"}, None),
        ("list_metrics", {}, None),
        ("describe_schema", {}, None),
    ]
    assert all(c.id is None for c in d.tool_calls)  # the loop assigns c<step>_<n>
    u = resp.usage
    assert (u.input_tokens, u.output_tokens, u.cache_read_tokens, u.cache_write_tokens) == (
        12,
        34,
        56,
        78,
    )
    assert u.cost_usd == pytest.approx(0.0123)
    assert resp.stop_reason == "end" and resp.latency_ms > 0


def test_ac15_a_valid_final_is_parsed_and_checked_against_the_contract(stub: Stub) -> None:
    final = r1_final().model_dump(mode="json", exclude_none=True)
    stub.reply(envelope(decision("done", final=final)))
    resp = stub.driver().next_step(request_with())
    assert resp.decision.final == r1_final() and resp.decision.tool_calls == []


def test_ac15_invalid_input_json_sets_input_error_and_does_not_raise(stub: Stub) -> None:
    stub.reply(
        envelope(
            decision(
                calls=[
                    ("run_metric", '{"metric_id": "pickup_rate",'),
                    ("run_sql", "[1, 2]"),
                    ("list_metrics", "{}"),
                ]
            )
        )
    )
    calls = stub.driver().next_step(request_with()).decision.tool_calls
    assert calls[0].input == {} and calls[0].input_error is not None
    assert calls[0].input_error.startswith("input_json is not valid JSON")
    assert calls[1].input == {} and calls[1].input_error == "input_json must be a JSON object"
    assert calls[2].input_error is None


def test_ac15_a_final_that_breaks_the_schema_is_a_retryable_schema_validation_error(
    stub: Stub,
) -> None:
    stub.reply(envelope(decision(final={"kind": "answer", "text": "x" * 901})))
    with pytest.raises(DriverError) as info:
        stub.driver().next_step(request_with())
    assert info.value.code == "schema_validation" and info.value.retryable is True
    assert "text" in info.value.message and "xxxx" not in info.value.message


def test_ac15_missing_structured_output_is_a_retryable_error(stub: Stub) -> None:
    stub.reply(envelope(None, result="some prose"))
    with pytest.raises(DriverError) as info:
        stub.driver().next_step(request_with())
    assert info.value.code == "no_structured_output" and info.value.retryable is True


def test_ac15_an_error_envelope_is_a_typed_error(stub: Stub) -> None:
    stub.reply(envelope(None, is_error=True, subtype="error_max_budget_usd", total_cost_usd=0.31))
    d = stub.driver()
    with pytest.raises(DriverError) as info:
        d.next_step(request_with())
    assert info.value.code == "cli_error_max_budget_usd" and info.value.retryable is False
    assert d.total_cost_usd == pytest.approx(0.31)  # a failed call still cost money

    stub.reply(envelope(None, is_error=True, subtype="success", api_error_status=529))
    with pytest.raises(DriverError) as again:
        stub.driver().next_step(request_with())
    assert again.value.retryable is True


def test_ac15_a_refusal_with_no_output_is_a_refusal_step(stub: Stub) -> None:
    stub.reply(envelope(None, stop_reason="refusal"))
    resp = stub.driver().next_step(request_with())
    assert resp.stop_reason == "refusal" and resp.decision.tool_calls == []


def test_ac15_exit_code_and_garbage_output_are_typed_errors_without_paths(
    stub: Stub, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("STUB_EXIT", "3")
    stub.reply("")
    with pytest.raises(DriverError) as failed:
        stub.driver().next_step(request_with())
    assert failed.value.code == "cli_failed" and failed.value.retryable is True
    assert "3" in failed.value.message

    monkeypatch.setenv("STUB_EXIT", "0")
    stub.reply("Welcome to a CLI that prints prose")
    with pytest.raises(DriverError) as garbage:
        stub.driver().next_step(request_with())
    assert garbage.value.code == "bad_reply" and garbage.value.retryable is True
    for e in (failed.value, garbage.value):
        assert sys.executable not in e.message and "pq-cc-" not in e.message
        assert "Welcome" not in e.message


def test_ac15_a_hanging_child_is_stopped_at_the_timeout(
    stub: Stub, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("STUB_SLEEP", "30")
    stub.reply(envelope(decision()))
    with pytest.raises(DriverError) as info:
        stub.driver(timeout_s=1.0).next_step(request_with())
    assert info.value.code == "timeout" and info.value.retryable is False
    assert "1 s" in info.value.message


def test_ac15_a_missing_executable_is_a_typed_error(tmp_path: Path) -> None:
    d = ClaudeCodeDriver(command=[str(tmp_path / "no-such-claude")])
    with pytest.raises(DriverError) as info:
        d.next_step(request_with())
    assert info.value.code == "spawn_failed"
    assert str(tmp_path) not in info.value.message


# ---- system prompt and executable lookup --------------------------------------------------------
def test_ac15_tool_specs_are_added_only_when_the_system_prompt_lacks_them() -> None:
    specs = tool_specs("governed")
    full = build_system_prompt("governed", specs)
    assert build_system(full, specs).count("input_schema:") == full.count("input_schema:")
    bare = build_system("You are a test agent.", specs)
    assert all(f"- {s.name}: " in bare for s in specs)
    assert "Tools you may name in tool_calls:" in bare
    assert "input_json" in bare


def test_ac15_find_claude_prefers_a_real_exe_to_a_cmd_shim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shim, exe = tmp_path / "claude.cmd", tmp_path / "claude.exe"
    shim.write_text("@echo off", encoding="utf-8")
    exe.write_bytes(b"MZ")
    monkeypatch.setattr(shutil, "which", lambda name: str(shim) if name == "claude" else None)
    assert find_claude() == [str(exe)]  # found next to the shim
    exe.unlink()
    assert find_claude() == [str(shim)]  # nothing better exists
    monkeypatch.setattr(shutil, "which", lambda name: None)
    assert find_claude() is None
    with pytest.raises(DriverError) as info:
        ClaudeCodeDriver()
    assert info.value.code == "missing_cli"


# ---- through the loop ---------------------------------------------------------------------------
def test_ac15_the_loop_runs_r1_through_the_driver_and_each_call_sees_the_transcript(
    stub: Stub,
) -> None:
    final = r1_final().model_dump(mode="json", exclude_none=True)
    stub.sequence(
        [
            envelope(decision("definition", [("describe_metric", '{"metric_id":"pickup_rate"}')])),
            envelope(decision("query", [("run_metric", json.dumps(R1_METRIC_INPUT))])),
            envelope(decision("answer", final=final)),
        ]
    )
    d = stub.driver()
    run = run_agent(
        R1_QUESTION,
        driver=d,
        toolbox=FakeToolBox(query_results=[pickup_by_site_type()]),
    )
    assert run.trace.outcome.kind == "answer" and run.trace.outcome.text == R1_RENDERED
    assert run.trace.header.driver == "claude-code" and run.trace.header.steps == 3
    calls = stub.calls()
    assert len(calls) == 3 and d.calls_made == 3
    assert R1_QUESTION in calls[0]["stdin"] and "[result" not in calls[0]["stdin"]
    assert "[result of c1_1 describe_metric: ok]" in calls[1]["stdin"]
    assert "[result of c2_1 run_metric: ok]" in calls[2]["stdin"]
    assert "call c2_1 run_metric" in calls[2]["stdin"]
    assert d.total_cost_usd == pytest.approx(3 * 0.0123)
    assert [s.usage.cost_usd for s in run.trace.steps] == [pytest.approx(0.0123)] * 3


def test_ac15_an_input_error_reaches_the_loop_as_a_tool_error(stub: Stub) -> None:
    stub.sequence(
        [
            envelope(decision(calls=[("describe_metric", "{not json")])),
            envelope(decision(calls=[("describe_metric", "{still not")])),
        ]
    )
    run = run_agent("q", driver=stub.driver(), toolbox=FakeToolBox())
    assert run.trace.outcome.stop_reason is StopReason.REPEATED_TOOL_ERRORS
    rec = run.trace.steps[0].calls[0]
    assert rec.ok is False and rec.input_error is not None


# ---- the one real call --------------------------------------------------------------------------
@pytest.mark.model
def test_model_one_real_claude_code_step(request: pytest.FixtureRequest) -> None:
    """ONE real `claude -p` call on a trivial request. Skipped unless run with `-m model`. Records
    its cost in evals/results/spend.json. Set PQ_SMOKE_DUMP to a file path to keep the envelope."""
    markexpr = str(request.config.getoption("markexpr") or "")
    if "model" not in markexpr or "not model" in markexpr:
        pytest.skip("makes a real model call: run with -m model")
    from plainquery.spend import record_spend

    specs = [s for s in tool_specs("governed") if s.name in ("list_metrics", "describe_schema")]
    system = (
        "You are a test agent for a parcel-locker analytics service. Today is 2026-12-01. "
        "Use the tools to look things up. Do not give a final output until a tool result "
        "has been returned."
    )
    msg = Message(
        role="user",
        content=[TextBlock(text="Question: What governed business metrics exist? Look them up.")],
    )
    driver = ClaudeCodeDriver()
    try:
        resp = driver.next_step(
            StepRequest(system=system, tools=specs, messages=[msg], step_index=0, max_tokens=1500)
        )
    finally:
        record_spend("drivers smoke", driver.calls_made, driver.total_cost_usd)
        dump = os.environ.get("PQ_SMOKE_DUMP")
        if dump and driver.last_envelope is not None:
            Path(dump).write_text(json.dumps(driver.last_envelope, indent=2), encoding="utf-8")
    assert resp.stop_reason == "end"
    assert resp.usage.cost_usd is not None and resp.usage.cost_usd > 0
    assert resp.usage.output_tokens > 0
    d = resp.decision
    assert d.final is not None or [c.name for c in d.tool_calls]
    assert all(c.name in ("list_metrics", "describe_schema") for c in d.tool_calls)
    assert all(c.input_error is None for c in d.tool_calls)
