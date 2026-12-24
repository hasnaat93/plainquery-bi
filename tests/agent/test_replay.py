"""AC16: the replay driver reproduces a recorded run by re-executing the tools for real."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

import pytest

from plainquery.agent.drivers.base import StepRequest, StepResponse
from plainquery.agent.drivers.replay import ReplayDriver, ReplayExhausted
from plainquery.agent.loop import Limits, replay_run, run_agent
from plainquery.agent.prompts import prompt_hash
from plainquery.agent.schemas import ToolCallDecision
from plainquery.agent.trace import ReplayResult, StopReason, Trace
from plainquery.errors import DriverError
from tests.agent.scripted import (
    R1_QUESTION,
    R1_RENDERED,
    CannedResult,
    FakeToolBox,
    ScriptedDriver,
    ambiguous_resolve,
    answer,
    call,
    cell_claim,
    clarify,
    decline,
    pickup_by_site_type,
    r1_script,
    step,
)


@pytest.fixture(autouse=True)
def _definitions_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    f = tmp_path / "baseline_definitions.md"
    f.write_text("Definitions.\n", encoding="utf-8")
    monkeypatch.setattr("plainquery.agent.prompts.BASELINE_DEFINITIONS_MD", f)


def record(
    steps: list[Any], toolbox: FakeToolBox | None = None, question: str = R1_QUESTION, **kw: Any
) -> Trace:
    """Make a recording with the real loop and a scripted model, then round-trip it through JSON
    like a file on disk."""
    tb = toolbox or FakeToolBox(query_results=[pickup_by_site_type()])
    run = run_agent(question, driver=ScriptedDriver(steps), toolbox=tb, **kw)
    return Trace.model_validate_json(run.trace.model_dump_json())


def fresh(**kw: Any) -> FakeToolBox:
    return FakeToolBox(query_results=[pickup_by_site_type()], **kw)


# ---- the driver on its own ----------------------------------------------------------------------
def req(i: int) -> StepRequest:
    return StepRequest(system="", tools=[], messages=[], step_index=i, max_tokens=1)


def test_ac16_driver_returns_the_recorded_decision_of_each_step() -> None:
    trace = record(r1_script())
    drv = ReplayDriver(trace)
    assert (drv.name, drv.model) == ("replay", "scripted-model")
    r0 = drv.next_step(req(0))
    assert [(c.name, c.id) for c in r0.decision.tool_calls] == [("describe_metric", "c1_1")]
    assert r0.decision.note == "read the definition" and r0.stop_reason == "end"
    drv.next_step(req(1))
    r2 = drv.next_step(req(2))
    assert r2.decision.final is not None and r2.decision.final.kind == "answer"
    assert drv.served == 3


def test_ac16_driver_raises_a_non_retryable_driver_error_when_the_recording_runs_out() -> None:
    drv = ReplayDriver(record(r1_script()))
    with pytest.raises(ReplayExhausted) as e:
        drv.next_step(req(3))
    assert isinstance(e.value, DriverError) and not e.value.retryable
    assert e.value.code == "replay_exhausted" and "3 steps" in e.value.message


# ---- replay through the loop --------------------------------------------------------------------
def test_ac16_a_faithful_replay_matches() -> None:
    trace = record(r1_script())
    original = trace.model_dump_json()
    res = replay_run(trace, fresh())
    assert not res.diverged and not res.prompt_stale
    assert res.run_id == "r1"
    assert res.outcome.text == R1_RENDERED and res.outcome.stop_reason is StopReason.FINAL_ANSWER
    assert [c.live for s in res.steps for c in s.calls] == ["match", "match"]
    assert [s.index for s in res.steps] == [0, 1, 2] and res.steps[2].final is not None
    assert res.steps[1].calls[0].result_id == "r1"
    assert trace.model_dump_json() == original  # the recording is never modified
    assert all(c.live is None for s in trace.steps for c in s.calls)
    assert ReplayResult.model_validate_json(res.model_dump_json()) == res


def test_ac16_results_hold_the_stored_result_for_the_ui() -> None:
    res = replay_run(record(r1_script()), fresh())
    [view] = res.results
    assert view.result_id == "r1" and view.row_count == 8 and not view.truncated
    assert [c.name for c in view.columns] == ["period", "site_type", "pickup_rate"]
    assert view.unit_by_column == {"pickup_rate": "ratio"}
    assert view.metric_ref is not None and view.metric_ref.id == "pickup_rate"
    assert view.sql.startswith("SELECT")


def test_ac16_result_views_are_capped_at_200_rows() -> None:
    big = CannedResult(columns=[("n", "BIGINT")], rows=[[i] for i in range(300)])
    steps = [step(call("run_sql", sql="SELECT n FROM t", purpose="p")), step(final=decline("x"))]
    trace = record(steps, FakeToolBox(query_results=[big]))
    res = replay_run(trace, FakeToolBox(query_results=[big]))
    assert len(res.results[0].rows) == 200 and res.results[0].truncated
    assert res.results[0].row_count == 300


def test_ac16_tampered_recorded_digest_is_reported_as_diverged() -> None:
    trace = record(r1_script())
    trace.steps[1].calls[0].result_digest = "0" * 64
    res = replay_run(trace, fresh())
    assert res.diverged
    assert [c.live for s in res.steps for c in s.calls] == ["match", "diverged"]


def test_ac16_changed_tool_data_is_reported_and_the_outcome_follows_the_new_data() -> None:
    trace = record(r1_script())
    changed = pickup_by_site_type()
    changed.rows[6][2] = 0.95  # campus Q3 is no longer the lowest
    res = replay_run(trace, FakeToolBox(query_results=[changed]))
    assert res.diverged
    assert res.steps[1].calls[0].live == "diverged" and res.steps[0].calls[0].live == "match"
    assert res.outcome.text != trace.outcome.text  # tools and verification run for real


def test_ac16_a_tool_that_now_fails_does_not_crash_the_replay() -> None:
    trace = record(r1_script())
    tb = fresh()
    tb.queue_error("run_metric", "semantic_error", "Unknown metric.")
    res = replay_run(trace, tb)
    assert res.diverged and res.steps[1].calls[0].live == "diverged"
    assert res.outcome.kind in ("stopped", "withheld")


def test_ac16_a_recording_that_runs_out_early_stops_cleanly() -> None:
    trace = record(r1_script())
    trace.steps = trace.steps[:2]  # the final step is missing
    res = replay_run(trace, fresh())
    o = res.outcome
    assert o.stop_reason is StopReason.DRIVER_ERROR and o.kind == "stopped"
    assert "2 steps" in (o.reason or "") and "step 3" in (o.reason or "")
    assert res.diverged  # fewer steps and another stop reason than the recording says


def test_ac16_stale_prompt_hash_is_flagged() -> None:
    trace = record(r1_script())
    assert trace.header.prompt_hash == prompt_hash("governed")
    trace.header.prompt_hash = "f" * 16
    res = replay_run(trace, fresh())
    assert res.prompt_stale and not res.diverged  # a stale prompt is not a divergence


def test_ac16_toolbox_arm_must_match_the_recording() -> None:
    with pytest.raises(ValueError, match="arm"):
        replay_run(record(r1_script()), FakeToolBox("baseline"))


# ---- every kind of recorded stop replays the same way -------------------------------------------
def same(trace: Trace, toolbox: FakeToolBox) -> ReplayResult:
    res = replay_run(trace, toolbox)
    assert not res.diverged, res.outcome
    assert res.outcome.stop_reason is trace.outcome.stop_reason
    assert res.outcome.model_dump() == trace.outcome.model_dump()
    return res


def test_ac16_clarify_recording_replays() -> None:
    q = "How many lockers were active last month?"
    opts = [("In service", "lockers_in_service"), ("With deposits", "lockers_with_deposits")]
    tb = FakeToolBox(resolver=ambiguous_resolve())
    trace = record([step(call("list_metrics"), note="look"), step(final=clarify(opts))], tb, q)
    res = same(trace, FakeToolBox(resolver=ambiguous_resolve()))
    assert res.outcome.kind == "clarify" and trace.resolver is not None


def test_ac16_decline_recording_with_a_dropped_query_replays() -> None:
    steps = [step(call("run_sql", sql="SELECT 1", purpose="x"), final=decline("No revenue data."))]
    trace = record(steps)
    assert not trace.steps[0].calls[0].ok
    tb = fresh()
    same(trace, tb)
    assert tb.calls == []  # the replay did not run the query either


def test_ac16_rejected_then_repaired_recording_replays() -> None:
    bad = step(
        final=answer("There were 47 sites, rate {c1}.", [cell_claim("c1", "r1", 0, "pickup_rate")])
    )
    trace = record([*r1_script()[:2], bad, r1_script()[2]])
    assert [s.final_status for s in trace.steps[2:]] == ["rejected_verify", "accepted"]
    res = same(trace, fresh())
    assert [s.final_status for s in trace.steps[2:]] == ["rejected_verify", "accepted"]
    assert res.steps[2].final is not None


def test_ac16_withheld_recording_replays() -> None:
    bad = step(
        final=answer("There were 47 sites, rate {c1}.", [cell_claim("c1", "r1", 0, "pickup_rate")])
    )
    trace = record([*r1_script()[:2], bad, bad, bad])
    assert trace.outcome.kind == "withheld"
    same(trace, fresh())


@pytest.mark.parametrize("why", ["refusal", "max_tokens"])
def test_ac16_driver_stops_replay_from_the_recorded_step(
    why: Literal["refusal", "max_tokens"],
) -> None:
    resp = StepResponse(decision=step(note="no"), stop_reason=why)
    trace = record([step(call("list_metrics")), resp])
    assert trace.steps[1].driver_stop == why
    res = same(trace, fresh())
    assert res.outcome.stop_reason in (StopReason.MODEL_REFUSAL, StopReason.MAX_TOKENS)


def test_ac16_recorded_input_error_replays_as_a_match() -> None:
    bad = ToolCallDecision(name="run_sql", input={}, input_error="invalid JSON at column 3")
    trace = record([step(bad), step(final=decline("x"))])
    assert trace.steps[0].calls[0].input_error == "invalid JSON at column 3"
    res = same(trace, fresh())
    assert res.steps[0].calls[0].live == "match"


def test_ac16_invalid_input_recording_replays_as_a_match() -> None:
    trace = record([step(call("run_sql", sql="SELECT 1")), step(final=decline("x"))])  # no purpose
    same(trace, fresh())


def test_ac16_limit_stops_replay_without_asking_the_driver_again() -> None:
    trace = record([step(call("list_metrics")) for _ in range(9)])
    assert trace.outcome.stop_reason is StopReason.MAX_STEPS
    same(trace, fresh())
    trace = record([step(call("describe_metric")), step(call("describe_metric")), step()])
    assert trace.outcome.stop_reason is StopReason.REPEATED_TOOL_ERRORS
    same(trace, fresh())


def test_ac16_wall_time_recording_replays_on_a_virtual_clock() -> None:
    now = [0.0]

    def slow(_: StepRequest) -> Any:
        now[0] += 100.0
        return step(call("list_metrics"))

    run = run_agent(
        "q",
        driver=ScriptedDriver([slow, step(final=decline("x"))]),
        toolbox=fresh(),
        clock=lambda: now[0],
    )
    trace = Trace.model_validate_json(run.trace.model_dump_json())
    assert trace.outcome.stop_reason is StopReason.WALL_TIME
    same(trace, fresh())


def test_ac16_driver_error_recording_replays_to_the_same_stop_reason() -> None:
    trace = record([step(call("list_metrics")), DriverError("boom", code="x")])
    assert trace.outcome.stop_reason is StopReason.DRIVER_ERROR
    res = replay_run(trace, fresh())
    assert res.outcome.stop_reason is StopReason.DRIVER_ERROR and not res.diverged


def test_ac16_clarification_reply_recording_replays() -> None:
    q = "How many lockers were active last month?"
    steps = [
        step(call("run_sql", sql="SELECT 1", purpose="p")),
        step(final=answer("Count {c1}.", [cell_claim("c1", "r1", 0, "pickup_rate")])),
    ]
    tb = FakeToolBox(resolver=ambiguous_resolve(), query_results=[pickup_by_site_type()])
    trace = record(
        steps, tb, "Lockers in service", prior_question=q, chosen_metric_ids=["lockers_in_service"]
    )
    assert (
        trace.outcome.stop_reason is StopReason.FINAL_ANSWER and trace.header.clarification_of == q
    )
    assert trace.header.chosen_metric_ids == ["lockers_in_service"]
    res = same(
        trace, FakeToolBox(resolver=ambiguous_resolve(), query_results=[pickup_by_site_type()])
    )
    assert res.outcome.kind == "answer"


def test_ac16_replay_uses_the_limits_given() -> None:
    trace = record(r1_script())
    res = replay_run(trace, fresh(), limits=Limits(max_steps=2))
    assert res.outcome.stop_reason is StopReason.MAX_STEPS and res.diverged
