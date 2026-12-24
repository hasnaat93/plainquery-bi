"""`plainquery ask "<question>"`: run the agent loop once and print what came out.

    plainquery ask "Which site type had the lowest pickup rate in Q3 2026?"
    plainquery ask "..." --driver anthropic --model <id> --json
    plainquery ask --replay recordings/run-r1.json

A real driver makes real model calls, so the cost is recorded in evals/results/spend.json and the
command refuses to start when the remaining cap cannot cover about four steps. `--replay` feeds a
recording's model decisions through the loop with real tools and reports, per tool call, whether the
live result matches the recording. It makes no model call.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from plainquery.spend import LEDGER, measured_cost_per_step, record_spend, remaining_usd

if TYPE_CHECKING:
    from plainquery.agent.drivers.base import Driver
    from plainquery.agent.trace import Outcome, Trace
    from plainquery.tools.registry import Arm, ToolBox

ARMS = ("governed", "baseline", "baseline_defs")
REAL_DRIVERS = ("claude-code", "anthropic")
ASSUMED_STEPS = 4
FALLBACK_COST_PER_STEP = 0.03


def add_parser(sub: Any) -> None:
    p = sub.add_parser("ask", help="ask one question and print the outcome (real model or replay)")
    p.add_argument("question", nargs="?", help="the question (not needed with --replay)")
    p.add_argument("--driver", choices=REAL_DRIVERS, default="claude-code")
    p.add_argument("--arm", choices=ARMS, default="governed")
    p.add_argument("--model", default=None, help="model id (default: the project default)")
    p.add_argument("--json", action="store_true", help="print the full trace as JSON")
    p.add_argument("--replay", type=Path, default=None, help="replay a recording, no model call")
    p.set_defaults(command="ask")


def format_outcome(outcome: Outcome, out: Callable[[str], None]) -> None:
    out(f"outcome: {outcome.kind} ({outcome.stop_reason.value})")
    if outcome.text:
        out(f"text: {outcome.text}")
    if outcome.reason:
        out(f"reason: {outcome.reason}")
    for c in outcome.claims:
        out(f"  claim {c.id} [{c.label}] = {c.value_text}")
    for o in outcome.options:
        out(f"  option: {o.label} (metric_id {o.metric_id})")
    if outcome.chart is not None:
        out(f"chart: {outcome.chart.type} of result {outcome.chart.result_id}")


def _format_trace(trace: Trace, out: Callable[[str], None]) -> None:
    h = trace.header
    out(f"question: {h.question}")
    format_outcome(trace.outcome, out)
    t = h.tokens
    cost = "not reported" if t.cost_usd is None else f"US${t.cost_usd:.4f}"
    out(f"steps: {h.steps}")
    out(f"tokens: {t.input_tokens} in, {t.output_tokens} out, {t.cache_read_tokens} cache read")
    out(f"cost: {cost}")
    out(f"driver {h.driver}, model {h.model}, arm {h.arm}, prompt hash {h.prompt_hash}")


def _replay(
    path: Path,
    *,
    as_json: bool,
    toolbox_factory: Callable[[str], ToolBox],
    out: Callable[[str], None],
) -> int:
    from plainquery.agent.loop import replay_run
    from plainquery.agent.trace import Trace

    try:
        trace = Trace.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        out(f"ask: could not read the recording: {type(exc).__name__}")
        return 2
    result = replay_run(trace, toolbox_factory(trace.header.arm))
    if as_json:
        out(result.model_dump_json(indent=2))
        return 0
    out(f"replay of {trace.header.run_id}: {trace.header.question}")
    for s in result.steps:
        for c in s.calls:
            out(
                f"  step {s.index} {c.name}: {c.result_summary or 'no summary'} [{c.live or 'n/a'}]"
            )
        if s.final is not None:
            out(f"  step {s.index} final: {s.final.kind}")
    format_outcome(result.outcome, out)
    out(f"diverged: {'yes' if result.diverged else 'no'}")
    out(f"prompt changed since the recording: {'yes' if result.prompt_stale else 'no'}")
    out("no model call was made; the model decisions are the recorded ones")
    return 0


def _default_toolbox(arm: str) -> ToolBox:
    from plainquery.tools.registry import build_toolbox

    return build_toolbox(cast("Arm", arm))


def _default_driver(args: argparse.Namespace) -> Driver:
    from plainquery.agent.drivers import make_driver

    return make_driver(args.driver, args.model)


def run(
    args: argparse.Namespace,
    *,
    driver_factory: Callable[[argparse.Namespace], Driver] | None = None,
    toolbox_factory: Callable[[str], ToolBox] | None = None,
    spend_path: Path = LEDGER,
    out: Callable[[str], None] = print,
) -> int:
    """The keyword parameters exist for tests; the command line never sets them."""
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if reconfigure is not None:  # model text may hold characters the console code page lacks
        reconfigure(errors="replace")
    make_toolbox = toolbox_factory or _default_toolbox
    if args.replay is not None:
        return _replay(args.replay, as_json=args.json, toolbox_factory=make_toolbox, out=out)
    if not args.question:
        out("ask: give a question, or --replay <recording>")
        return 2

    from plainquery.agent.loop import run_agent

    try:
        driver = (driver_factory or _default_driver)(args)
    except NotImplementedError:
        out(f"ask: driver {args.driver} is not implemented yet")
        return 2
    real = driver.name in REAL_DRIVERS
    if real:
        per_step = measured_cost_per_step(spend_path) or FALLBACK_COST_PER_STEP
        need = round(ASSUMED_STEPS * per_step, 4)
        left = remaining_usd(spend_path)
        if need > left:
            out(
                f"ask: refused. About {ASSUMED_STEPS} steps at US${per_step:g} need US${need:.2f}; "
                f"US${left:.2f} of the cap is left."
            )
            return 3
    run_result = run_agent(
        args.question, driver=driver, toolbox=make_toolbox(args.arm), run_id="ask"
    )
    trace = run_result.trace
    if args.json:
        out(trace.model_dump_json(indent=2))
    else:
        _format_trace(trace, out)
    if real:
        cost = trace.header.tokens.cost_usd
        note = "" if cost is not None else " (cost not reported)"
        record_spend(f"ask {driver.name}{note}", trace.header.steps, cost or 0.0, path=spend_path)
        if cost is None and not args.json:
            out("the driver did not report a cost, so US$0 was recorded for these steps")
    return 0
