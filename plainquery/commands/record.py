"""`plainquery record r1|r2|r3 [--note "why the previous recording was discarded"]`.

Runs one fixed question through the agent loop with the claude-code driver and writes the whole
Trace to recordings/run-<id>.json. The file is the Trace's own JSON serialisation and is never
edited. Before it is moved into place the text is scanned with plainquery.scrub, and a file with
findings is not written.

recordings/attempts.json is the ledger of runs per question: runs made, runs discarded and the dated
notes that say why. The trace header takes runs_made and runs_discarded from it, so the numbers a
visitor sees are the numbers this command counted. The rules the command enforces:

  * at most MAX_RUNS runs per question;
  * re-recording a question that already has a recording needs --note, and counts the old recording
    as discarded;
  * a run that is made but not kept (a driver error, a scrub finding) still counts as made and
    discarded, because it still cost model calls;
  * the cost of every run goes into evals/results/spend.json, kept or not.
"""

from __future__ import annotations

import argparse
import contextlib
import os
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field, RootModel

from plainquery.config import RECORDINGS_DIR
from plainquery.spend import LEDGER, measured_cost_per_step, record_spend, remaining_usd

if TYPE_CHECKING:
    from plainquery.agent.drivers.base import Driver
    from plainquery.agent.trace import Trace
    from plainquery.tools.registry import ToolBox

QUESTIONS: dict[str, str] = {
    "r1": "Which site type had the lowest pickup rate in Q3 2026, and how does that compare with Q2?",
    "r2": "How many lockers were active last month?",
    "r3": "What was the revenue per locker last quarter?",
}
MAX_RUNS = 3
ASSUMED_STEPS = 5
FALLBACK_COST_PER_STEP = 0.03
ATTEMPTS_NAME = "attempts.json"


class AttemptNote(BaseModel):
    model_config = ConfigDict(extra="forbid")

    date: str
    run: int  # the run (1-based) the note is about
    note: str


class QuestionAttempts(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str
    runs_made: int = 0
    runs_discarded: int = 0
    recorded: bool = False  # a recordings/run-<id>.json written by this command exists
    notes: list[AttemptNote] = Field(default_factory=list)


class Attempts(RootModel[dict[str, QuestionAttempts]]):
    """recordings/attempts.json: question id -> counts and notes."""


def attempts_path(recordings_dir: Path = RECORDINGS_DIR) -> Path:
    return recordings_dir / ATTEMPTS_NAME


def recording_path(run_id: str, recordings_dir: Path = RECORDINGS_DIR) -> Path:
    return recordings_dir / f"run-{run_id}.json"


def load_attempts(recordings_dir: Path = RECORDINGS_DIR) -> Attempts:
    path = attempts_path(recordings_dir)
    if not path.exists():
        return Attempts({})
    return Attempts.model_validate_json(path.read_text(encoding="utf-8"))


def _write_text(path: Path, text: str) -> None:
    """Write through a sibling file and replace, with LF line endings on every platform."""
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(tmp, path)


def save_attempts(attempts: Attempts, recordings_dir: Path = RECORDINGS_DIR) -> None:
    recordings_dir.mkdir(parents=True, exist_ok=True)
    _write_text(attempts_path(recordings_dir), attempts.model_dump_json(indent=2) + "\n")


def add_parser(sub: Any) -> None:
    p = sub.add_parser(
        "record",
        help="record one of the three fixed agent runs with the claude-code driver (real model calls)",
    )
    p.add_argument("recording", choices=sorted(QUESTIONS), help="r1, r2 or r3")
    p.add_argument(
        "--note",
        default=None,
        help="why the previous recording of this question was discarded (needed to re-record)",
    )
    p.add_argument("--model", default=None, help="model id (default: the project default)")
    p.set_defaults(command="record")


def _default_driver(args: argparse.Namespace) -> Driver:
    from plainquery.agent.drivers import make_driver

    return make_driver("claude-code", args.model)


def _default_toolbox() -> ToolBox:
    from plainquery.tools.registry import build_toolbox

    return build_toolbox("governed")


def _driver_totals(driver: Driver, trace: Trace) -> tuple[int, float]:
    """Steps and dollars to put in the ledger. The driver's own totals include retried calls that
    the trace's token sums leave out, so they are the better figure when the driver has them."""
    calls = getattr(driver, "calls_made", None)
    cost = getattr(driver, "total_cost_usd", None)
    steps = calls if isinstance(calls, int) else trace.header.steps
    usd = float(cost) if isinstance(cost, int | float) else (trace.header.tokens.cost_usd or 0.0)
    return steps, usd


def _not_kept_reason(trace: Trace) -> str | None:
    from plainquery.agent.trace import StopReason

    if trace.outcome.stop_reason is StopReason.DRIVER_ERROR:
        return "the run ended in a driver error, so there is no model decision to record"
    return None


def _replay_summary(trace: Trace, toolbox: ToolBox) -> tuple[bool, list[str]]:
    from plainquery.agent.loop import replay_run

    result = replay_run(trace, toolbox)
    lines = []
    for s in result.steps:
        for c in s.calls:
            lines.append(f"  replay step {s.index} {c.name}: [{c.live or 'n/a'}]")
    return result.diverged, lines


def run(
    args: argparse.Namespace,
    *,
    driver_factory: Callable[[argparse.Namespace], Driver] | None = None,
    toolbox_factory: Callable[[], ToolBox] | None = None,
    recordings_dir: Path = RECORDINGS_DIR,
    spend_path: Path = LEDGER,
    out: Callable[[str], None] = print,
) -> int:
    """The keyword parameters exist for tests; the command line never sets them."""
    import sys

    from plainquery import scrub
    from plainquery.agent.loop import run_agent

    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if reconfigure is not None:  # model text may hold characters the console code page lacks
        reconfigure(errors="replace")
    run_id = str(args.recording)
    if run_id not in QUESTIONS:
        out(f"record: unknown recording {run_id!r}; choose one of {', '.join(sorted(QUESTIONS))}")
        return 2
    question = QUESTIONS[run_id]
    note = (args.note or "").strip() or None
    make_toolbox = toolbox_factory or _default_toolbox

    if note is not None:
        bad = scrub.scan_text(note)
        if bad:
            out(f"record: refused. The note would put {bad[0].pattern} text into a repo file.")
            return 2
    path = recording_path(run_id, recordings_dir)
    attempts = load_attempts(recordings_dir)
    entry = attempts.root.get(run_id) or QuestionAttempts(question=question)
    if entry.question != question:
        out(f"record: refused. attempts.json holds a different question for {run_id}.")
        return 2
    exists = path.exists()
    if exists and entry.runs_made == 0:
        out(f"record: refused. {path.name} exists but attempts.json has no run for {run_id}.")
        return 2
    if entry.runs_made >= MAX_RUNS:
        out(
            f"record: refused. {run_id} already has {entry.runs_made} runs; the limit is {MAX_RUNS}."
        )
        return 2
    if exists and note is None:
        out(
            f"record: refused. {path.name} exists. Re-recording counts it as discarded: pass "
            '--note "why the previous recording was discarded".'
        )
        return 2

    per_step = measured_cost_per_step(spend_path) or FALLBACK_COST_PER_STEP
    need = round(ASSUMED_STEPS * per_step, 4)
    left = remaining_usd(spend_path)
    if need > left:
        out(
            f"record: refused. About {ASSUMED_STEPS} steps at US${per_step:g} need US${need:.2f}; "
            f"US${left:.2f} of the cap is left."
        )
        return 3

    try:
        driver = (driver_factory or _default_driver)(args)
    except Exception as e:  # missing CLI: say what, never a traceback
        out(f"record: the driver could not start: {getattr(e, 'message', type(e).__name__)}")
        return 2
    toolbox = make_toolbox()
    made = entry.runs_made + 1
    result = run_agent(
        question,
        driver=driver,
        toolbox=toolbox,
        run_id=run_id,
        runs_made=made,
        runs_discarded=entry.runs_made,  # if this run is kept, every earlier run was discarded
    )
    trace = result.trace
    steps, usd = _driver_totals(driver, trace)
    record_spend(f"record {run_id} run {made}", steps, usd, path=spend_path)

    today = date.today().isoformat()
    kept = False
    refusal = _not_kept_reason(trace)
    recordings_dir.mkdir(parents=True, exist_ok=True)
    if refusal is None:
        pending = path.with_name(f"run-{run_id}.pending.json")
        _write_text(pending, trace.model_dump_json(indent=2) + "\n")
        findings = scrub.scan_json_file(pending)
        if findings:
            with contextlib.suppress(OSError):
                pending.unlink()
            refusal = "the scrub found " + ", ".join(sorted({f.pattern for f in findings}))
        else:
            os.replace(pending, path)
            kept = True

    if note is not None:  # why the previous run (or recording) was discarded
        entry.notes.append(AttemptNote(date=today, run=entry.runs_made, note=note))
    entry.runs_made = made
    if kept:
        entry.runs_discarded = made - 1
        entry.recorded = True
    else:
        entry.runs_discarded += 1
        entry.notes.append(AttemptNote(date=today, run=made, note=f"run not kept: {refusal}"))
    attempts.root[run_id] = entry
    save_attempts(attempts, recordings_dir)

    from plainquery.commands.ask import format_outcome

    out(f"question: {question}")
    format_outcome(trace.outcome, out)
    t = trace.header.tokens
    out(f"steps: {trace.header.steps}, tokens: {t.input_tokens} in, {t.output_tokens} out")
    out(f"cost this run: US${usd:.4f} over {steps} driver calls (ledger updated)")
    if not kept:
        out(f"record: run {made} was NOT written: {refusal}")
        return 4
    out(f"wrote {path.name}: run {made} of {run_id}, {entry.runs_discarded} discarded")
    diverged, lines = _replay_summary(trace, make_toolbox())
    for line in lines:
        out(line)
    out(f"replay with live tools: {'DIVERGED' if diverged else 'all calls match'}")
    return 5 if diverged else 0
