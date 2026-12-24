"""The agent loop with the REAL toolbox (compile, guard, engine, verify) and a scripted model.

Wave 1 tested the loop against FakeToolBox only. These tests run the same loop over the hosted
database: claims are verified against a real result, the ambiguity gate runs on the real resolver
output, and a recording replays through real tools (AC16) and reports a changed tool result as
`diverged`.

Expected values are read from the stored result, never copied from the canned R1 fixture: real rows
are ordered by period and then site type, which is not the canned order.
"""

from __future__ import annotations

import copy
from typing import Any

import pytest

from plainquery.agent.drivers.base import StepRequest, TextBlock
from plainquery.agent.loop import AgentRun, replay_run, run_agent
from plainquery.agent.schemas import ChartSpec, StepDecision
from plainquery.agent.trace import StopReason, Trace
from plainquery.tools.impl import DefaultToolBox
from plainquery.tools.results import ResultStore, StoredResult
from tests.agent.scripted import (
    R1_METRIC_INPUT,
    R1_QUESTION,
    ScriptedDriver,
    answer,
    call,
    cell_claim,
    claim,
    clarify,
    step,
)

pytestmark = pytest.mark.usefixtures("hosted_db_path")

R1_TEXT = "In Q3 2026 {c1} had the lowest pickup rate at {c2}, a change of {c3} from Q2."
Q2, Q3 = "2026-04-01", "2026-07-01"


def row_of(result: StoredResult, period: str, site_type: str) -> int:
    p, s = result.column_index("period"), result.column_index("site_type")
    for i, r in enumerate(result.rows):
        if r[p] == period and r[s] == site_type:
            return i
    raise AssertionError(f"no row for {period} {site_type}")


def r1_final_step(store: ResultStore) -> StepDecision:
    """The R1 answer, with row numbers taken from the live result."""
    r = store.get("r1")
    q3, q2 = row_of(r, Q3, "campus"), row_of(r, Q2, "campus")
    final = answer(
        R1_TEXT,
        [
            claim(
                "c1",
                agg={
                    "fn": "argmin",
                    "result_id": "r1",
                    "column": "pickup_rate",
                    "label_column": "site_type",
                },
            ),
            cell_claim("c2", "r1", q3, "pickup_rate"),
            claim(
                "c3",
                delta={
                    "a": {"result_id": "r1", "row": q3, "column": "pickup_rate"},
                    "b": {"result_id": "r1", "row": q2, "column": "pickup_rate"},
                    "mode": "abs",
                },
            ),
        ],
        ChartSpec(type="bar", result_id="r1", x="site_type", y="pickup_rate"),
    )
    return step(note="answer", final=final)


def r1_script(tb: DefaultToolBox) -> list[Any]:
    def last(_: StepRequest) -> StepDecision:
        return r1_final_step(tb.store)

    return [
        step(call("describe_metric", metric_id="pickup_rate"), note="read the definition"),
        step(call("run_metric", **R1_METRIC_INPUT), note="run the query"),
        last,
    ]


def run_r1() -> tuple[AgentRun, DefaultToolBox, ScriptedDriver]:
    tb = DefaultToolBox("governed")
    drv = ScriptedDriver(r1_script(tb))
    return run_agent(R1_QUESTION, driver=drv, toolbox=tb), tb, drv


# ---- R1: an answer whose claims are checked against a real result -------------------------------
def test_r1_answer_is_verified_against_the_real_result() -> None:
    run, tb, _ = run_r1()
    t = run.trace
    assert t.outcome.stop_reason is StopReason.FINAL_ANSWER, t.outcome
    assert [c.name for s in t.steps for c in s.calls] == ["describe_metric", "run_metric"]
    assert all(c.ok for s in t.steps for c in s.calls)

    r = tb.store.get("r1")
    assert r.metric_ref is not None and r.metric_ref.id == "pickup_rate"
    assert r.unit_by_column == {"pickup_rate": "ratio"}
    assert [c.name for c in r.columns] == ["period", "site_type", "pickup_rate"]
    assert r.row_count == 8  # two quarters x four site types

    q3, q2 = row_of(r, Q3, "campus"), row_of(r, Q2, "campus")
    v3, v2 = r.cell(q3, "pickup_rate"), r.cell(q2, "pickup_rate")
    assert isinstance(v3, float) and isinstance(v2, float)
    # The lowest Q3 value is campus (the planted drop), and it is the lowest of all eight rows.
    all_rates = [x for x in r.column_values("pickup_rate") if isinstance(x, float)]
    assert len(all_rates) == 8 and v3 == min(all_rates)
    assert round(v3, 4) == 0.81

    expected = (
        f"In Q3 2026 campus had the lowest pickup rate at {v3 * 100:.1f}%, "
        f"a change of {(v3 - v2) * 100:.1f} percentage points from Q2."
    )
    assert t.outcome.text == expected
    assert {c.id for c in t.outcome.claims} == {"c1", "c2", "c3"}
    assert t.outcome.result_ids == ["r1"]


def test_r1_claims_that_point_at_the_wrong_cell_are_rejected_and_repaired() -> None:
    """A model that guesses row numbers (the canned order) is caught by the real result."""
    tb = DefaultToolBox("governed")
    guess = answer(
        R1_TEXT,
        [
            claim(
                "c1",
                agg={
                    "fn": "argmin",
                    "result_id": "r1",
                    "column": "pickup_rate",
                    "label_column": "site_type",
                },
            ),
            cell_claim("c2", "r1", 99, "pickup_rate"),  # no such row
            cell_claim("c3", "r1", 0, "pickup_rate"),
        ],
    )

    def good(_: StepRequest) -> StepDecision:
        return r1_final_step(tb.store)

    drv = ScriptedDriver(
        [step(call("run_metric", **R1_METRIC_INPUT)), step(final=guess), good],
    )
    run = run_agent(R1_QUESTION, driver=drv, toolbox=tb)
    t = run.trace
    assert [s.final_status for s in t.steps if s.final] == ["rejected_verify", "accepted"]
    assert "bad_ref" in " ".join(t.steps[1].final_issues)
    assert t.outcome.stop_reason is StopReason.FINAL_ANSWER


# ---- AC12 end to end: the real resolver flags the ambiguity -------------------------------------
ACTIVE_Q = "How many lockers were active last month?"
OPTIONS = [
    ("Lockers in service", "lockers_in_service"),
    ("Lockers with deposits", "lockers_with_deposits"),
]
IN_SERVICE_INPUT: dict[str, Any] = {
    "metric_id": "lockers_in_service",
    "time_range": {"from": "2026-11-01", "to": "2026-12-01", "grain": "none"},
}


def answer_step() -> StepDecision:
    return step(
        final=answer(
            "There were {c1} active lockers.", [cell_claim("c1", "r1", 0, "lockers_in_service")]
        )
    )


def test_ac12_the_loop_flags_the_ambiguity_from_the_real_resolver_before_step_one() -> None:
    tb = DefaultToolBox("governed")
    drv = ScriptedDriver([step(final=clarify(OPTIONS))])
    t = run_agent(ACTIVE_Q, driver=drv, toolbox=tb).trace
    assert t.resolver is not None
    flagged = t.resolver.ambiguous_terms()
    assert [x.term for x in flagged] == ["active lockers"]
    assert {o.metric_id for o in flagged[0].options} == {m for _, m in OPTIONS}
    assert [h.phrase for h in t.resolver.time_hints] == ["last month"]
    first = drv.requests[0].messages[0].content[0]
    assert isinstance(first, TextBlock) and "active lockers" in first.text


def test_ac12_an_answer_is_rejected_while_the_flag_is_open_and_the_model_never_asked() -> None:
    tb = DefaultToolBox("governed")
    drv = ScriptedDriver(
        [
            step(call("run_metric", **IN_SERVICE_INPUT)),
            answer_step(),  # a real, verifiable number, but the question is ambiguous
            step(final=clarify(OPTIONS)),
        ]
    )
    t = run_agent(ACTIVE_Q, driver=drv, toolbox=tb).trace
    names = [c.name for s in t.steps for c in s.calls]
    assert names == ["run_metric"]  # resolve_terms was never called
    assert tb.store.get("r1").row_count == 1
    assert t.steps[1].final_status == "rejected_gate"
    assert "unresolved_ambiguity" in t.steps[1].final_issues[0]
    assert t.steps[2].final_status == "accepted"
    assert t.outcome.kind == "clarify" and t.outcome.stop_reason is StopReason.FINAL_CLARIFY
    assert {o.metric_id for o in t.outcome.options} == {m for _, m in OPTIONS}


def test_ac12_a_driver_that_keeps_answering_is_withheld_not_accepted() -> None:
    tb = DefaultToolBox("governed")
    drv = ScriptedDriver(
        [step(call("run_metric", **IN_SERVICE_INPUT)), answer_step(), answer_step(), answer_step()]
    )
    t = run_agent(ACTIVE_Q, driver=drv, toolbox=tb).trace
    assert t.outcome.stop_reason is StopReason.ANSWER_WITHHELD
    assert t.outcome.kind == "withheld"
    assert [s.final_status for s in t.steps if s.final] == ["rejected_gate"] * 3


def test_ac12_after_the_user_picks_an_option_the_answer_is_accepted() -> None:
    tb = DefaultToolBox("governed")
    drv = ScriptedDriver([step(call("run_metric", **IN_SERVICE_INPUT)), answer_step()])
    run = run_agent(
        "Lockers in service",
        driver=drv,
        toolbox=tb,
        prior_question=ACTIVE_Q,
        chosen_metric_ids=["lockers_in_service"],
    )
    t = run.trace
    assert t.outcome.stop_reason is StopReason.FINAL_ANSWER, t.outcome
    value = tb.store.get("r1").cell(0, "lockers_in_service")
    assert isinstance(value, int) and value > 0
    assert t.outcome.text == f"There were {value:,} active lockers."
    assert t.header.clarification_of == ACTIVE_Q
    assert t.header.chosen_metric_ids == ["lockers_in_service"]


# ---- AC16 with real tools -----------------------------------------------------------------------
def recording() -> Trace:
    run, _, _ = run_r1()
    assert run.trace.outcome.stop_reason is StopReason.FINAL_ANSWER
    return Trace.model_validate_json(run.trace.model_dump_json())  # as read back from disk


def test_ac16_replay_through_real_tools_matches_the_recording() -> None:
    trace = recording()
    result = replay_run(trace, DefaultToolBox("governed"))
    assert result.diverged is False
    live = [c.live for s in result.steps for c in s.calls]
    assert live == ["match", "match"]
    assert result.outcome.text == trace.outcome.text
    assert [v.result_id for v in result.results] == ["r1"]
    assert result.results[0].metric_ref is not None
    assert result.results[0].row_count == 8


def test_ac16_a_tampered_tool_input_is_reported_as_diverged() -> None:
    trace = recording()
    tampered = copy.deepcopy(trace)
    # Still valid input, different result: the range now ends after Q2.
    tampered.steps[1].calls[0].input["time_range"]["to"] = Q3
    result = replay_run(tampered, DefaultToolBox("governed"))
    assert result.diverged is True
    calls = [c for s in result.steps for c in s.calls]
    assert calls[0].live == "match"  # describe_metric is unchanged
    assert calls[1].name == "run_metric" and calls[1].live == "diverged"
    assert result.results[0].row_count == 4  # the tools really ran the tampered query


def test_ac16_a_tampered_recording_does_not_hide_a_changed_dimension() -> None:
    trace = recording()
    tampered = copy.deepcopy(trace)
    tampered.steps[1].calls[0].input["dimensions"] = ["region"]
    result = replay_run(tampered, DefaultToolBox("governed"))
    assert result.diverged is True
    assert [c.live for s in result.steps for c in s.calls][1] == "diverged"


def test_ac16_replay_needs_a_toolbox_for_the_same_arm() -> None:
    trace = recording()
    with pytest.raises(ValueError, match="arm"):
        replay_run(trace, DefaultToolBox("baseline"))
