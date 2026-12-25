"""AC13 (scripted part) and AC14: the loop, every stop reason and limit, with scripted drivers."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from plainquery.agent.drivers.base import (
    Message,
    OpaqueBlock,
    StepRequest,
    StepResponse,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
)
from plainquery.agent.loop import AgentRun, Limits, run_agent
from plainquery.agent.prompts import prompt_hash
from plainquery.agent.schemas import StepDecision, ToolCallDecision
from plainquery.agent.trace import StopReason, Trace, Usage, tool_result_digest
from plainquery.errors import DriverError
from plainquery.semantic.contracts import ResolveResult
from tests.agent.scripted import (
    R1_METRIC_INPUT,
    R1_QUESTION,
    R1_RENDERED,
    CannedResult,
    FakeToolBox,
    ScriptedDriver,
    answer,
    call,
    cell_claim,
    clarify,
    decline,
    pickup_by_site_type,
    r1_final,
    r1_script,
    step,
)


@pytest.fixture(autouse=True)
def _definitions_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Arm baseline_defs reads evals/baseline_definitions.md, which is not part of the unit under test."""
    f = tmp_path / "baseline_definitions.md"
    f.write_text("Pickup rate is the share of resolved parcels collected.\n", encoding="utf-8")
    monkeypatch.setattr("plainquery.agent.prompts.BASELINE_DEFINITIONS_MD", f)


def go(
    steps: list[Any],
    toolbox: FakeToolBox | None = None,
    question: str = R1_QUESTION,
    **kw: Any,
) -> tuple[AgentRun, ScriptedDriver, FakeToolBox]:
    tb = toolbox or FakeToolBox(query_results=[pickup_by_site_type()])
    drv = ScriptedDriver(steps)
    return run_agent(question, driver=drv, toolbox=tb, **kw), drv, tb


def results_in(msg: Message) -> list[ToolResultBlock]:
    return [b for b in msg.content if isinstance(b, ToolResultBlock)]


def bad_number_answer() -> StepDecision:
    return step(
        final=answer("There were 47 sites, rate {c1}.", [cell_claim("c1", "r1", 6, "pickup_rate")])
    )


# ---- happy path ---------------------------------------------------------------------------------
def test_ac14_happy_path_builds_the_trace() -> None:
    run, _drv, tb = go(r1_script())
    t = run.trace
    assert t.outcome.kind == "answer" and t.outcome.stop_reason is StopReason.FINAL_ANSWER
    assert t.outcome.text == R1_RENDERED
    assert [c.label for c in t.outcome.claims] == [
        "argmin of pickup_rate",
        "row 7, pickup_rate",
        "delta of pickup_rate",
    ]
    assert t.outcome.result_ids == ["r1"] and t.outcome.chart is not None
    h = t.header
    assert (h.driver, h.model, h.arm, h.steps, h.runs_made, h.runs_discarded) == (
        "scripted", "scripted-model", "governed", 3, 1, 0,
    )  # fmt: skip
    assert h.prompt_hash == prompt_hash("governed") and h.clarification_of is None
    assert t.resolver is not None and tb.resolved_questions == [R1_QUESTION]
    s0, s1, s2 = t.steps
    assert [c.id for c in s0.calls] == ["c1_1"] and [c.id for c in s1.calls] == ["c2_1"]
    assert s1.calls[0].ok and s1.calls[0].result_id == "r1"
    assert (
        s1.calls[0].result_summary == "pickup_rate: 8 rows, columns period, site_type, pickup_rate"
    )
    assert s0.calls[0].result_summary == "definition of pickup_rate version 3"
    fresh = FakeToolBox(query_results=[pickup_by_site_type()]).call("run_metric", R1_METRIC_INPUT)
    assert s1.calls[0].result_digest == tool_result_digest(fresh.output)
    assert s2.final is not None and s2.final_status == "accepted" and s2.note == "answer"
    # The run is a valid Trace that survives JSON.
    assert Trace.model_validate_json(t.model_dump_json()) == t


def test_ac14_requests_carry_system_tools_and_a_growing_transcript() -> None:
    run, drv, _ = go(r1_script())
    assert [r.step_index for r in drv.requests] == [0, 1, 2]
    assert all(r.max_tokens == 1500 and r.arm == "governed" for r in drv.requests)
    first = drv.requests[0]
    assert "Larkbox" in first.system and "2026-12-01" in first.system
    assert [t.name for t in first.tools][:2] == ["describe_schema", "list_metrics"]
    assert [len(r.messages) for r in drv.requests] == [1, 3, 5]
    text = first.messages[0].content[0]
    assert isinstance(text, TextBlock) and R1_QUESTION in text.text
    # roles alternate, and the call ids the loop assigned match their results
    last = drv.requests[2].messages
    assert [m.role for m in last] == ["user", "assistant", "user", "assistant", "user"]
    use = next(b for b in last[1].content if isinstance(b, ToolUseBlock))
    assert use.id == "c1_1" and results_in(last[2])[0].tool_use_id == "c1_1"
    assert run.trace.header.tokens == Usage()


def test_ac14_tokens_are_summed_and_missing_costs_are_ignored() -> None:
    def r(i: int, cost: float | None) -> StepResponse:
        return StepResponse(
            decision=step(call("describe_schema")),
            usage=Usage(input_tokens=10 * i, output_tokens=i, cache_read_tokens=5, cost_usd=cost),
        )

    last = StepResponse(
        decision=step(final=decline("no data")), usage=Usage(input_tokens=7, output_tokens=1)
    )
    run, _, _ = go([r(1, 0.01), r(2, None), last])
    tok = run.trace.header.tokens
    assert (tok.input_tokens, tok.output_tokens, tok.cache_read_tokens) == (37, 4, 10)
    assert tok.cost_usd == pytest.approx(0.01)
    run2, _, _ = go([StepResponse(decision=step(final=decline("no data")))])
    assert run2.trace.header.tokens.cost_usd is None


# ---- parallel calls and the per-step cap --------------------------------------------------------
def test_ac14_parallel_results_return_in_one_message_in_call_order() -> None:
    steps = [
        step(
            call("list_metrics"),
            call("describe_schema"),
            call("describe_metric", metric_id="pickup_rate"),
        ),
        step(final=decline("no data")),
    ]
    run, drv, tb = go(steps)
    msgs = drv.requests[1].messages
    assert [m.role for m in msgs] == ["user", "assistant", "user"]
    assert [b.tool_use_id for b in results_in(msgs[2])] == ["c1_1", "c1_2", "c1_3"]
    assert [n for n, _ in tb.calls] == ["list_metrics", "describe_schema", "describe_metric"]
    assert [c.id for c in run.trace.steps[0].calls] == ["c1_1", "c1_2", "c1_3"]


def test_ac14_at_most_four_tool_calls_per_step_extra_calls_are_not_executed() -> None:
    steps = [step(*[call("describe_schema") for _ in range(6)]), step(final=decline("no data"))]
    run, drv, tb = go(steps)
    assert len(tb.calls) == 4
    res = results_in(drv.requests[1].messages[2])
    assert len(res) == 6 and [r.is_error for r in res] == [False] * 4 + [True] * 2
    assert "at most 4" in res[4].content and "too_many_tool_calls" in res[4].content
    assert [c.ok for c in run.trace.steps[0].calls] == [True] * 4 + [False] * 2
    # the over-cap calls count as one tool error, so the run goes on
    assert run.trace.outcome.stop_reason is StopReason.FINAL_DECLINE


# ---- schema, gate and tool errors ---------------------------------------------------------------
def test_ac14_schema_failure_happens_before_execution() -> None:
    steps = [step(call("run_sql", sql="SELECT 1")), step(final=decline("x"))]  # no purpose
    run, drv, tb = go(steps)
    assert tb.calls == []  # never executed
    assert tb.validated[0][0] == "run_sql"
    res = results_in(drv.requests[1].messages[2])[0]
    assert res.is_error and "purpose" in res.content
    rec = run.trace.steps[0].calls[0]
    assert not rec.ok and rec.result_digest is not None
    assert run.trace.outcome.stop_reason is StopReason.FINAL_DECLINE


def test_ac14_extra_field_in_input_is_a_schema_failure() -> None:
    run, _, tb = go(
        [step(call("describe_metric", metric_id="x", sneaky=1)), step(final=decline("x"))]
    )
    assert tb.calls == [] and not run.trace.steps[0].calls[0].ok


def test_ac14_unknown_tool_and_tool_outside_the_arm_are_not_executed() -> None:
    steps = [
        step(call("drop_tables"), call("run_metric", metric_id="pickup_rate")),
        step(final=decline("x")),
    ]
    tb = FakeToolBox("baseline")
    run, drv, _ = go(steps, tb)
    assert tb.calls == []
    summaries = [c.result_summary for c in run.trace.steps[0].calls]
    assert len(summaries) == 2 and all("tool_not_available" in x for x in summaries)
    assert [t.name for t in drv.requests[0].tools] == ["describe_schema", "run_sql"]
    assert run.trace.header.arm == "baseline"


def test_ac14_run_sql_is_capped_at_four_calls_per_run() -> None:
    def sql(n: int) -> ToolCallDecision:
        return call("run_sql", sql=f"SELECT {n}", purpose="probe")

    steps = [step(sql(1), sql(2), sql(3), sql(4)), step(sql(5)), step(final=decline("x"))]
    run, drv, tb = go(steps)
    assert len(tb.calls) == 4
    err = results_in(drv.requests[2].messages[4])[0]
    assert err.is_error and "run_sql_cap" in err.content
    assert [c.ok for c in run.trace.steps[0].calls] == [True] * 4
    assert run.trace.steps[1].calls[0].ok is False


def test_ac14_tool_error_is_reported_with_guard_codes() -> None:
    tb = FakeToolBox()
    tb.queue_error(
        "run_sql",
        reasons=[
            {"code": "restricted_column", "message": "m"},
            {"code": "table_as_value", "message": "m"},
        ],
    )
    steps = [
        step(call("run_sql", sql="SELECT recipient_hash FROM parcels", purpose="x")),
        step(final=decline("x")),
    ]
    run, drv, _ = go(steps, tb)
    rec = run.trace.steps[0].calls[0]
    assert rec.guard_codes == ["restricted_column", "table_as_value"] and not rec.ok
    assert rec.result_summary == "guard rejected: restricted_column, table_as_value"
    assert rec.result_digest == tool_result_digest(
        {
            "code": "guard_rejected",
            "message": "The guard rejected this SQL.",
            "reasons": [
                {"code": "restricted_column", "message": "m"},
                {"code": "table_as_value", "message": "m"},
            ],
        }
    )
    blk = results_in(drv.requests[1].messages[2])[0]
    assert blk.is_error and "untrusted" in blk.content and "restricted_column" in blk.content


def test_ac14_two_consecutive_tool_errors_stop_the_run() -> None:
    steps = [step(call("describe_metric")), step(call("describe_metric")), step(final=decline("x"))]
    run, drv, _ = go(steps)
    assert run.trace.outcome.stop_reason is StopReason.REPEATED_TOOL_ERRORS
    assert run.trace.outcome.kind == "stopped" and len(drv.requests) == 2
    assert "tool errors in a row" in (run.trace.outcome.reason or "")


def test_ac14_a_success_resets_the_error_count() -> None:
    bad = step(call("describe_metric"))
    steps = [
        bad,
        step(call("list_metrics")),
        bad,
        step(call("list_metrics")),
        step(final=decline("x")),
    ]
    run, _, _ = go(steps)
    assert run.trace.outcome.stop_reason is StopReason.FINAL_DECLINE


def test_ac14_tool_crash_becomes_an_error_result_not_a_traceback() -> None:
    class Boom(FakeToolBox):
        def call(self, name: str, raw_input: dict[str, Any]) -> Any:
            raise RuntimeError("secret detail")

    run, drv, _ = go([step(call("list_metrics")), step(final=decline("x"))], Boom())
    blk = results_in(drv.requests[1].messages[2])[0]
    assert blk.is_error and "failed unexpectedly" in blk.content and "secret" not in blk.content
    assert any("RuntimeError" in n for n in run.notes)


def test_ac14_unparsed_tool_input_is_a_tool_error() -> None:
    bad = ToolCallDecision(name="run_sql", input={}, input_error="invalid JSON at column 3")
    run, drv, tb = go([step(bad), step(final=decline("x"))])
    assert tb.calls == []
    assert "invalid JSON" in results_in(drv.requests[1].messages[2])[0].content
    assert run.trace.steps[0].calls[0].input_error == "invalid JSON at column 3"


# ---- empty decisions ----------------------------------------------------------------------------
def test_ac14_empty_decision_counts_as_a_tool_error() -> None:
    run, drv, _ = go([step(note="hmm"), step(final=decline("x"))])
    last = drv.requests[1].messages[-1]
    assert last.role == "user" and "no tool call and no final" in last.content[0].text  # type: ignore[union-attr]
    assert run.trace.outcome.stop_reason is StopReason.FINAL_DECLINE  # one error does not stop


def test_ac14_two_empty_decisions_stop_with_repeated_tool_errors() -> None:
    run, drv, _ = go([step(), step(), step(final=decline("x"))])
    assert run.trace.outcome.stop_reason is StopReason.REPEATED_TOOL_ERRORS
    assert len(drv.requests) == 2
    # assistant content is never empty, which providers reject
    assert drv.requests[1].messages[1].content


# ---- step, wall and driver limits ---------------------------------------------------------------
def test_ac14_max_steps() -> None:
    run, drv, _ = go([step(call("list_metrics")) for _ in range(12)])
    assert run.trace.outcome.stop_reason is StopReason.MAX_STEPS
    assert len(drv.requests) == 8 and run.trace.header.steps == 8


def test_ac14_limits_can_be_lowered() -> None:
    run, drv, _ = go([step(call("list_metrics")) for _ in range(5)], limits=Limits(max_steps=2))
    assert run.trace.outcome.stop_reason is StopReason.MAX_STEPS and len(drv.requests) == 2


def test_ac14_wall_time_uses_the_injected_clock() -> None:
    now = [0.0]

    def slow(_: Any) -> StepDecision:
        now[0] += 91.0
        return step(call("list_metrics"))

    run, drv, tb = go([slow, step(final=decline("x"))], clock=lambda: now[0])
    assert run.trace.outcome.stop_reason is StopReason.WALL_TIME
    assert len(drv.requests) == 1 and len(tb.calls) == 1  # the step that ran was finished


def test_ac14_wall_time_just_inside_the_limit_continues() -> None:
    now = [0.0]

    def slow(_: Any) -> StepDecision:
        now[0] += 90.0
        return step(call("list_metrics"))

    run, _, _ = go([slow, step(final=decline("x"))], clock=lambda: now[0])
    assert run.trace.outcome.stop_reason is StopReason.FINAL_DECLINE


def test_ac14_driver_error_stops_and_never_leaks_the_message() -> None:
    run, drv, _ = go([DriverError("path C:/x/y leaked", code="bad_key")])
    o = run.trace.outcome
    assert o.stop_reason is StopReason.DRIVER_ERROR and o.kind == "stopped"
    assert o.reason == "driver error: bad_key" and "leaked" not in (o.reason or "")
    assert any("leaked" in n for n in run.notes) and len(drv.requests) == 1


def test_ac14_retryable_driver_error_is_retried_once() -> None:
    err = DriverError("429", code="rate_limited", retryable=True)
    run, drv, _ = go([err, step(final=decline("x"))])
    assert run.trace.outcome.stop_reason is StopReason.FINAL_DECLINE
    assert len(drv.requests) == 2 and [r.step_index for r in drv.requests] == [0, 0]
    assert run.trace.header.steps == 1


def test_ac14_second_retryable_failure_stops() -> None:
    err = DriverError("529", code="overloaded", retryable=True)
    run, drv, _ = go([err, err, step(final=decline("x"))])
    assert run.trace.outcome.stop_reason is StopReason.DRIVER_ERROR and len(drv.requests) == 2
    assert run.trace.steps == []


def test_ac14_non_retryable_error_is_not_retried_and_odd_exceptions_are_contained() -> None:
    run, drv, _ = go([DriverError("no", retryable=False), step(final=decline("x"))])
    assert len(drv.requests) == 1 and run.trace.outcome.stop_reason is StopReason.DRIVER_ERROR
    run, _, _ = go([ValueError("bug in the driver")])
    assert run.trace.outcome.stop_reason is StopReason.DRIVER_ERROR
    assert run.trace.outcome.reason == "driver error: driver_failed"


def test_ac14_refusal_stops_before_looking_at_the_decision() -> None:
    resp = StepResponse(
        decision=step(call("list_metrics"), final=decline("x")), stop_reason="refusal"
    )
    run, drv, tb = go([resp, step(final=decline("x"))])
    assert run.trace.outcome.stop_reason is StopReason.MODEL_REFUSAL
    assert tb.calls == [] and len(drv.requests) == 1
    assert run.trace.steps[0].driver_stop == "refusal" and run.trace.steps[0].calls == []


def test_ac14_max_tokens_is_never_parsed_as_an_answer() -> None:
    steps = r1_script()[:2]
    resp = StepResponse(decision=step(final=r1_final()), stop_reason="max_tokens")
    run, _, _ = go([*steps, resp])
    assert run.trace.outcome.stop_reason is StopReason.MAX_TOKENS
    assert run.trace.outcome.kind == "stopped" and run.trace.outcome.text is None
    assert run.trace.steps[-1].driver_stop == "max_tokens"


# ---- finals: repair, withhold -------------------------------------------------------------------
def test_ac11_rejected_answer_gets_a_repair_message_naming_the_item() -> None:
    steps = [*r1_script()[:2], bad_number_answer(), step(final=r1_final())]
    run, drv, _ = go(steps)
    assert run.trace.outcome.stop_reason is StopReason.FINAL_ANSWER
    s = run.trace.steps[2]
    assert s.final_status == "rejected_verify"
    assert s.final_issues and s.final_issues[0].startswith("unbound_number: digit run '47'")
    assert run.trace.steps[3].final_status == "accepted"
    msg = drv.requests[3].messages[-1]
    assert msg.role == "user"
    text = msg.content[0]
    assert isinstance(text, TextBlock)
    assert "repair 1 of 2" in text.text and "'47'" in text.text and "unbound_number" in text.text


def test_ac11_two_repairs_are_allowed_the_third_rejection_withholds() -> None:
    steps = [*r1_script()[:2], bad_number_answer(), bad_number_answer(), step(final=r1_final())]
    run, _, _ = go(steps)
    assert run.trace.outcome.stop_reason is StopReason.FINAL_ANSWER  # repair 2 succeeded
    steps = [
        *r1_script()[:2],
        bad_number_answer(),
        bad_number_answer(),
        bad_number_answer(),
        step(final=r1_final()),
    ]
    run, drv, _ = go(steps)
    o = run.trace.outcome
    assert (o.kind, o.stop_reason) == ("withheld", StopReason.ANSWER_WITHHELD)
    assert o.text is None and o.claims == [] and o.result_ids == ["r1"]
    assert "numbers could not be verified" in (o.reason or "") and "unbound_number" in (
        o.reason or ""
    )
    assert len(drv.requests) == 5 and run.trace.header.steps == 5
    assert [s.final_status for s in run.trace.steps[2:]] == ["rejected_verify"] * 3


def test_ac11_withheld_lists_all_results_when_none_is_referenced_correctly() -> None:
    bad = step(final=answer("There were 47 sites."))
    run, _, _ = go([*r1_script()[:2], bad, bad, bad])
    assert run.trace.outcome.result_ids == ["r1"]  # falls back to the successful results


def test_ac11_rejected_final_answers_a_tool_use_id_when_the_driver_gave_one() -> None:
    bad = step(
        final=answer("There were 47 sites, rate {c1}.", [cell_claim("c1", "r1", 0, "pickup_rate")]),
        final_tool_use_id="toolu_final",
    )
    _run, drv, _ = go([*r1_script()[:2], bad, step(final=r1_final())])
    last = drv.requests[3].messages[-1]
    blocks = results_in(last)
    assert [(b.tool_use_id, b.is_error) for b in blocks] == [("toolu_final", True)]
    assert not any(isinstance(b, TextBlock) for b in last.content)
    # the assistant message carries the pseudo tool call so the id has a partner
    uses = [b for b in drv.requests[3].messages[-2].content if isinstance(b, ToolUseBlock)]
    assert [u.id for u in uses] == ["toolu_final"]


def test_ac11_final_without_note_or_tool_use_id_still_builds_assistant_content() -> None:
    bad = step(
        final=answer("There were 47 sites, rate {c1}.", [cell_claim("c1", "r1", 0, "pickup_rate")])
    )
    _, drv, _ = go([*r1_script()[:2], bad, step(final=r1_final())])
    content = drv.requests[3].messages[-2].content
    assert content and isinstance(content[0], TextBlock) and "47 sites" in content[0].text


def test_ac14_driver_supplied_assistant_blocks_are_passed_back_unchanged() -> None:
    thinking = OpaqueBlock(raw={"type": "thinking", "thinking": "hmm", "signature": "sig"})
    use = ToolUseBlock(id="toolu_1", name="list_metrics", input={})
    resp = StepResponse(
        decision=step(ToolCallDecision(name="list_metrics", id="toolu_1")),
        assistant_blocks=[thinking, use],
    )
    _, drv, _ = go([resp, step(final=decline("x"))])
    assert drv.requests[1].messages[1].content == [thinking, use]
    assert results_in(drv.requests[1].messages[2])[0].tool_use_id == "toolu_1"


# ---- decline and clarify never query ------------------------------------------------------------
def test_ac13_decline_never_runs_a_query() -> None:
    q = "What was the revenue per locker last quarter?"
    run, _drv, tb = go(
        [step(call("list_metrics")), step(final=decline("The data has no revenue."))], question=q
    )
    o = run.trace.outcome
    assert (o.kind, o.stop_reason, o.reason) == (
        "decline",
        StopReason.FINAL_DECLINE,
        "The data has no revenue.",
    )
    assert [n for n, _ in tb.calls] == ["list_metrics"] and len(tb.store) == 0


def test_ac13_decline_in_the_same_step_as_a_query_does_not_run_the_query() -> None:
    steps = [
        step(call("run_sql", sql="SELECT 1", purpose="try"), final=decline("No revenue data."))
    ]
    run, _drv, tb = go(steps)
    assert tb.calls == [] and len(tb.store) == 0
    assert run.trace.outcome.stop_reason is StopReason.FINAL_DECLINE
    rec = run.trace.steps[0].calls[0]
    assert not rec.ok and "must not call tools" in rec.result_summary


def test_ac13_decline_without_a_reason_is_rejected() -> None:
    run, _drv, _ = go([step(final=decline(reason="  ")), step(final=decline("No revenue."))])
    assert run.trace.steps[0].final_status == "rejected_gate"
    assert run.trace.steps[0].final_issues[0].startswith("missing_reason")
    assert run.trace.outcome.stop_reason is StopReason.FINAL_DECLINE


def test_ac14_a_rejected_final_with_calls_returns_everything_in_one_message() -> None:
    steps = [
        step(call("list_metrics"), final=decline(reason="")),
        step(final=decline("No data.")),
    ]
    _, drv, tb = go(steps)
    last = drv.requests[1].messages[-1]
    assert tb.calls == []
    assert len(results_in(last)) == 1 and isinstance(last.content[-1], TextBlock)
    assert "missing_reason" in last.content[-1].text


def test_ac14_clarify_is_accepted_with_two_options_and_never_queries() -> None:
    run, _, tb = go(
        [
            step(
                final=clarify(
                    [
                        ("In service", "lockers_in_service"),
                        ("With deposits", "lockers_with_deposits"),
                    ]
                )
            )
        ]
    )
    o = run.trace.outcome
    assert (o.kind, o.stop_reason) == ("clarify", StopReason.FINAL_CLARIFY)
    assert [x.metric_id for x in o.options] == ["lockers_in_service", "lockers_with_deposits"]
    assert tb.calls == []


def test_ac14_clarify_with_one_option_is_rejected() -> None:
    one = clarify([("In service", "lockers_in_service")])
    run, _, _ = go([step(final=one), step(final=decline("x"))])
    assert run.trace.steps[0].final_issues[0].startswith("missing_options")


def test_ac14_gate_rejections_that_never_get_fixed_end_withheld() -> None:
    one = step(final=clarify([("In service", "lockers_in_service")]))
    run, _, _ = go([one, one, one])
    o = run.trace.outcome
    assert o.kind == "withheld" and "missing_options" in (o.reason or "")
    assert "numbers could not be verified" not in (o.reason or "")


# ---- trusted text and trace details -------------------------------------------------------------
def test_ac11_definition_text_the_model_read_can_justify_a_year() -> None:
    final = answer("Counting since 2025 it was {c1}.", [cell_claim("c1", "r1", 6, "pickup_rate")])
    steps = [*r1_script()[:2], step(final=final)]
    tb = FakeToolBox(
        query_results=[pickup_by_site_type()],
        outputs={"describe_metric": {"description": "Counts parcels since 2025-01-01."}},
    )
    run, _, _ = go(steps, tb, question="How is pickup going?")
    assert run.trace.outcome.stop_reason is StopReason.FINAL_ANSWER
    # without describe_metric having been read the same text is rejected
    no_def = [r1_script()[1], step(final=final), step(final=decline("x"))]
    run2, _, _ = go(
        no_def, FakeToolBox(query_results=[pickup_by_site_type()]), question="How is pickup going?"
    )
    assert run2.trace.steps[1].final_issues[0].startswith("unbound_year_or_quarter")


def test_ac14_the_run_resolves_before_the_first_step_and_records_it() -> None:
    order: list[str] = []

    class Logging(FakeToolBox):
        def resolve_question(self, question: str) -> ResolveResult:
            order.append("resolve")
            return super().resolve_question(question)

    def first_step(_: StepRequest) -> StepDecision:
        order.append("step")
        return step(final=decline("x"))

    run_agent("q", driver=ScriptedDriver([first_step]), toolbox=Logging())
    assert order == ["resolve", "step"]


def test_ac14_trace_header_carries_run_counts_and_arm() -> None:
    run, _, _ = go(
        [step(final=decline("x"))],
        FakeToolBox("baseline_defs"),
        runs_made=3,
        runs_discarded=2,
        run_id="r2",
    )
    h = run.trace.header
    assert (h.run_id, h.runs_made, h.runs_discarded, h.arm) == ("r2", 3, 2, "baseline_defs")
    assert len(h.date) == 10 and h.date[4] == "-"


def test_ac14_digest_of_loop_made_errors_is_deterministic() -> None:
    steps = [step(call("describe_metric"), call("run_sql", sql="x")), step(final=decline("x"))]
    a, _, _ = go(steps)
    b, _, _ = go(steps)
    assert [c.result_digest for c in a.trace.steps[0].calls] == [
        c.result_digest for c in b.trace.steps[0].calls
    ]


def test_ac14_unknown_arm_is_a_programming_error() -> None:
    with pytest.raises(ValueError, match="arm"):
        go([step(final=decline("x"))], FakeToolBox("weird"))


def test_ac14_canned_result_with_more_than_fifty_rows_is_cut_for_the_model_only() -> None:
    rows: list[list[Any]] = [[i, float(i)] for i in range(120)]
    big = CannedResult(columns=[("n", "BIGINT"), ("v", "DOUBLE")], rows=rows)
    tb = FakeToolBox(query_results=[big])
    steps = [step(call("run_sql", sql="SELECT n, v FROM x", purpose="p")), step(final=decline("x"))]
    run, _drv, _ = go(steps, tb)
    assert len(tb.store.get("r1").rows) == 120
    assert run.trace.steps[0].calls[0].result_summary == "120 rows, columns n, v"
