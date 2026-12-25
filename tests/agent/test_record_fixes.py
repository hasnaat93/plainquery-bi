"""`plainquery record`: the run ledger, the scrub gate and the spend ledger (plan 4, AC17, AC23).

The model is a scripted driver and the tools are canned, so nothing here makes a model call. Fixes
made after a real recording went wrong are added to the end of this file with the recording that
showed the fault.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from plainquery.agent.drivers.base import StepResponse
from plainquery.agent.schemas import StepDecision
from plainquery.agent.trace import Trace, Usage
from plainquery.commands import record
from plainquery.eval_models import SpendEntry, SpendLedger
from plainquery.spend import load_ledger, record_spend
from tests.agent.scripted import (
    R1_QUESTION,
    FakeToolBox,
    ScriptedDriver,
    pickup_by_site_type,
    r1_script,
    step,
)


class Env:
    """A recordings folder and a spend ledger in tmp_path, and a way to run the command."""

    def __init__(self, tmp_path: Path) -> None:
        self.dir = tmp_path / "recordings"
        self.spend = tmp_path / "spend.json"
        self.scripts: list[list[Any]] = []
        self.drivers_made = 0
        self.lines: list[str] = []
        self.make: Callable[[], ScriptedDriver] | None = None

    def driver(self, _args: argparse.Namespace) -> ScriptedDriver:
        self.drivers_made += 1
        if self.make is not None:
            return self.make()
        script = self.scripts.pop(0) if self.scripts else r1_script()
        return ScriptedDriver(script, name="claude-code", model="test-model")

    def run(self, run_id: str = "r1", note: str | None = None) -> int:
        args = argparse.Namespace(recording=run_id, note=note, model=None)
        return record.run(
            args,
            driver_factory=self.driver,
            toolbox_factory=lambda: FakeToolBox(query_results=[pickup_by_site_type()]),
            recordings_dir=self.dir,
            spend_path=self.spend,
            out=self.lines.append,
        )

    def trace(self, run_id: str = "r1") -> Trace:
        return Trace.model_validate_json((self.dir / f"run-{run_id}.json").read_text("utf-8"))

    def attempts(self) -> dict[str, Any]:
        data: dict[str, Any] = json.loads((self.dir / "attempts.json").read_text("utf-8"))
        return data

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env(tmp_path)


def test_first_recording_is_written_with_its_counts(env: Env) -> None:
    assert env.run() == 0
    trace = env.trace()
    assert trace.header.question == R1_QUESTION
    assert trace.header.run_id == "r1"
    assert (trace.header.runs_made, trace.header.runs_discarded) == (1, 0)
    assert trace.outcome.kind == "answer"
    a = env.attempts()["r1"]
    assert (a["runs_made"], a["runs_discarded"], a["recorded"], a["notes"]) == (1, 0, True, [])
    assert not list(env.dir.glob("*.pending.json")) and not list(env.dir.glob("*.tmp"))
    assert "replay with live tools: all calls match" in env.text


def test_the_file_is_the_traces_own_serialisation(env: Env) -> None:
    env.run()
    text = (env.dir / "run-r1.json").read_text("utf-8")
    assert text == env.trace().model_dump_json(indent=2) + "\n"
    assert "\r" not in (env.dir / "run-r1.json").read_bytes().decode("utf-8")


def test_re_recording_needs_a_note_and_makes_no_model_call_without_it(env: Env) -> None:
    env.run()
    spent = load_ledger(env.spend).total()
    before = (env.dir / "run-r1.json").read_bytes()
    assert env.run() == 2
    assert env.drivers_made == 1
    assert load_ledger(env.spend).total() == spent
    assert (env.dir / "run-r1.json").read_bytes() == before
    assert "--note" in env.text


def test_re_recording_counts_the_old_one_as_discarded(env: Env) -> None:
    env.run()
    assert env.run(note="the first run showed a prompt fault") == 0
    trace = env.trace()
    assert (trace.header.runs_made, trace.header.runs_discarded) == (2, 1)
    a = env.attempts()["r1"]
    assert (a["runs_made"], a["runs_discarded"]) == (2, 1)
    [n] = a["notes"]
    assert n["note"] == "the first run showed a prompt fault"
    assert n["run"] == 1
    assert len(n["date"]) == 10


def test_a_fourth_run_is_refused(env: Env) -> None:
    assert env.run() == 0
    assert env.run(note="one") == 0
    assert env.run(note="two") == 0
    made = env.drivers_made
    assert env.run(note="three") == 2
    assert env.drivers_made == made
    assert "limit is 3" in env.text
    assert env.attempts()["r1"]["runs_made"] == 3


def test_a_driver_error_is_not_a_recording_but_still_counts(env: Env) -> None:
    env.scripts.append([])  # the scripted driver raises DriverError at once
    assert env.run() == 4
    assert not (env.dir / "run-r1.json").exists()
    a = env.attempts()["r1"]
    assert (a["runs_made"], a["runs_discarded"], a["recorded"]) == (1, 1, False)
    assert "driver error" in a["notes"][0]["note"]
    # The next run needs no note (there is no recording to discard) and counts the failed one.
    assert env.run() == 0
    trace = env.trace()
    assert (trace.header.runs_made, trace.header.runs_discarded) == (2, 1)
    assert env.attempts()["r1"]["runs_discarded"] == 1


def test_ac17_a_scrub_finding_blocks_the_write_and_keeps_the_old_recording(env: Env) -> None:
    assert env.run() == 0
    old = (env.dir / "run-r1.json").read_bytes()
    leaky = r1_script()
    leaky[0] = step(
        leaky[0].tool_calls[0],
        note="reading C:\\Users\\someone\\notes first",
    )
    env.scripts.append(leaky)
    assert env.run(note="trying again") == 4
    assert (env.dir / "run-r1.json").read_bytes() == old
    assert not list(env.dir.glob("*.pending.json"))
    a = env.attempts()["r1"]
    assert (a["runs_made"], a["runs_discarded"], a["recorded"]) == (2, 1, True)
    assert any("scrub found windows_home_path" in n["note"] for n in a["notes"])
    assert "someone" not in (env.dir / "attempts.json").read_text("utf-8")


def test_a_note_with_a_home_path_is_refused_before_any_run(env: Env) -> None:
    assert env.run() == 0
    assert env.run(note="see /home/somebody/log") == 2
    assert env.drivers_made == 1


def test_a_recording_without_a_ledger_entry_is_refused(env: Env) -> None:
    env.dir.mkdir(parents=True)
    (env.dir / "run-r1.json").write_text("{}", encoding="utf-8")
    assert env.run(note="x") == 2
    assert env.drivers_made == 0


def test_the_command_refuses_when_the_cap_cannot_cover_a_run(env: Env) -> None:
    record_spend("earlier", 100, 4.98, path=env.spend)
    assert env.run() == 3
    assert env.drivers_made == 0
    assert not env.dir.exists() or not list(env.dir.glob("run-*.json"))


def test_spend_uses_the_drivers_own_totals_when_it_has_them(env: Env) -> None:
    class Counting(ScriptedDriver):
        calls_made = 4  # one retried call that the trace's token sums do not show
        total_cost_usd = 0.2

    env.make = lambda: Counting(r1_script(), name="claude-code", model="m")
    assert env.run() == 0
    [entry] = load_ledger(env.spend).entries
    assert (entry.steps, entry.usd) == (4, 0.2)
    assert entry.purpose == "record r1 run 1"


def test_spend_is_recorded_even_when_the_run_is_not_kept(env: Env) -> None:
    usage_step = StepResponse(decision=StepDecision(note="x"), usage=Usage(cost_usd=0.05))
    env.scripts.append([usage_step])  # one costed step, then the script runs dry: driver error
    assert env.run() == 4
    ledger: SpendLedger = load_ledger(env.spend)
    assert [e.steps for e in ledger.entries] == [1]


def test_questions_are_the_three_fixed_ones() -> None:
    assert set(record.QUESTIONS) == {"r1", "r2", "r3"}
    assert record.QUESTIONS["r1"] == R1_QUESTION
    assert "last month" in record.QUESTIONS["r2"]
    assert "revenue" in record.QUESTIONS["r3"]


def test_spend_entry_model_is_what_the_command_writes(env: Env) -> None:
    env.run()
    raw = json.loads(env.spend.read_text("utf-8"))
    SpendEntry.model_validate(raw["entries"][0])
