"""Build fixture recordings for the API tests: real loop, real tools, scripted model.

Each recording is a Trace produced by `run_agent` with a ScriptedDriver and the real toolbox over
the hosted database, written as recordings/run-<id>.json would be. The API tests point
PLAINQUERY_RECORDINGS_DIR at the folder, so they never depend on the real recordings.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from plainquery.agent.drivers.base import StepRequest
from plainquery.agent.loop import run_agent
from plainquery.agent.schemas import ChartSpec, StepDecision
from plainquery.agent.trace import StopReason, Trace
from plainquery.tools.impl import DefaultToolBox
from tests.agent.scripted import (
    R1_METRIC_INPUT,
    R1_QUESTION,
    ScriptedDriver,
    answer,
    call,
    cell_claim,
    claim,
    clarify,
    decline,
    step,
)

R1_TEXT = "In Q3 2026 {c1} had the lowest pickup rate at {c2}, a change of {c3} from Q2."
ACTIVE_Q = "How many lockers were active last month?"
REVENUE_Q = "What was the revenue per locker last quarter?"
CARRIERS_Q = "How many carriers are there?"
SQL_CALLS = [
    "SELECT count(*) AS n FROM carriers",
    "SELECT count(*) AS n FROM carriers WHERE tier IS NOT NULL",
    "SELECT count(*) AS n FROM sites",
    "SELECT count(*) AS n FROM lockers",
]


def _row_of(rows: list[list[Any]], columns: list[str], period: str, site_type: str) -> int:
    p, s = columns.index("period"), columns.index("site_type")
    for i, r in enumerate(rows):
        if r[p] == period and r[s] == site_type:
            return i
    raise AssertionError(f"no row for {period} {site_type}")


def make_r1() -> Trace:
    tb = DefaultToolBox("governed")

    def last(_: StepRequest) -> StepDecision:
        r = tb.store.get("r1")
        cols = [c.name for c in r.columns]
        q3 = _row_of(r.rows, cols, "2026-07-01", "campus")
        q2 = _row_of(r.rows, cols, "2026-04-01", "campus")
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

    driver = ScriptedDriver(
        [
            step(call("describe_metric", metric_id="pickup_rate"), note="read the definition"),
            step(call("run_metric", **R1_METRIC_INPUT), note="run the query"),
            last,
        ]
    )
    run = run_agent(R1_QUESTION, driver=driver, toolbox=tb, run_id="r1")
    assert run.trace.outcome.stop_reason is StopReason.FINAL_ANSWER, run.trace.outcome
    return run.trace


def make_r2() -> Trace:
    options = [
        ("Lockers in service", "lockers_in_service"),
        ("Lockers with deposits", "lockers_with_deposits"),
    ]
    run = run_agent(
        ACTIVE_Q,
        driver=ScriptedDriver([step(final=clarify(options), note="ask which one")]),
        toolbox=DefaultToolBox("governed"),
        run_id="r2",
    )
    assert run.trace.outcome.stop_reason is StopReason.FINAL_CLARIFY
    return run.trace


def make_r3() -> Trace:
    run = run_agent(
        REVENUE_Q,
        driver=ScriptedDriver(
            [
                step(call("describe_schema"), note="look for revenue"),
                step(final=decline("The data has no revenue figures."), note="decline"),
            ]
        ),
        toolbox=DefaultToolBox("governed"),
        run_id="r3",
    )
    assert run.trace.outcome.stop_reason is StopReason.FINAL_DECLINE
    return run.trace


def make_sql4() -> Trace:
    """Four run_sql calls (the whole per-run cap), then an answer. Replaying it twice only matches
    twice when every request gets a fresh toolbox."""
    driver = ScriptedDriver(
        [
            step(*[call("run_sql", sql=s, purpose="count rows") for s in SQL_CALLS]),
            step(
                final=answer("There are {c1} carriers.", [cell_claim("c1", "r1", 0, "n")]),
                note="answer",
            ),
        ]
    )
    run = run_agent(CARRIERS_Q, driver=driver, toolbox=DefaultToolBox("governed"), run_id="sql4")
    assert run.trace.outcome.stop_reason is StopReason.FINAL_ANSWER, run.trace.outcome
    return run.trace


def write_trace(directory: Path, trace: Trace, name: str | None = None) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (name or f"run-{trace.header.run_id}.json")
    path.write_text(trace.model_dump_json(indent=2), encoding="utf-8")
    return path


def write_all(directory: Path) -> dict[str, Trace]:
    traces = {"r1": make_r1(), "r2": make_r2(), "r3": make_r3(), "sql4": make_sql4()}
    for t in traces.values():
        write_trace(directory, t)
    return traces
