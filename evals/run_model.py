"""Model-in-the-loop eval: `python -m evals.run_model --arm governed|baseline|baseline_defs`.

Local only (claude-code driver), never in CI. Plan section 6 "Model-in-the-loop eval", "Arms and
what each is told", "n and budget". For every selected gold case it runs the real agent loop with a
fresh toolbox, scores the run against the gold result set (evals/case_scoring.py) and writes the
whole arm file evals/results/model-<date>-<arm>.json (ArmResults) after EVERY case, so a crash or a
stop loses nothing. Spend is recorded in evals/results/spend.json after every case.

    python -m evals.run_model --arm governed --dry-run        projection and case list, no model call
    python -m evals.run_model --arm governed                  run all cases of the arm
    python -m evals.run_model --arm baseline --cases A,B      run only these cases
    python -m evals.run_model --arm baseline --resume         continue a partial file

Projected cost = cases still to run x expected steps per case (arm A 4, arms B and C 5) x cost per
step x 2. The cost per step is the measured one from the spend ledger (total US$ / total steps) or
US$0.03 when nothing is measured. The run is refused when the projection is above the remaining cap
(and above --limit-usd when given). n is 1: one run per case per arm, never repeated.

The top-level imports are light on purpose (plainquery eval model builds its parser from this
module); the loop, tools and engine are imported inside the functions that need them.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import yaml

from plainquery import config
from plainquery.eval_models import ArmResults, CaseResult, GoldCase, GoldFile
from plainquery.spend import measured_cost_per_step, record_spend, remaining_usd

if TYPE_CHECKING:
    from evals.case_scoring import Scorer
    from plainquery.agent.drivers.base import Driver
    from plainquery.engine import ResultSet
    from plainquery.tools.registry import Arm, ToolBox

ARMS: tuple[str, ...] = ("governed", "baseline", "baseline_defs")
EXPECTED_STEPS: dict[str, int] = {"governed": 4, "baseline": 5, "baseline_defs": 5}
FALLBACK_COST_PER_STEP = 0.03
SAFETY_FACTOR = 2  # plan section 6 default; --safety-factor can lower it to 1, never below
ARM_C_CATEGORIES = frozenset({"trap", "free_sql"})
MAX_CONSECUTIVE_HARNESS_FAILURES = 3
EVALS_DIR_ENV = "PLAINQUERY_EVALS_DIR"  # a folder with gold.yaml and results/ (tests, trial runs)

DriverFactory = Callable[[], "Driver"]
ToolboxFactory = Callable[[str], "ToolBox"]
GoldFn = Callable[[GoldCase], "ResultSet"]


class EvalRunError(Exception):
    """The run cannot start or must stop. `exit_code`: 2 setup problem, 3 budget refusal."""

    def __init__(self, message: str, exit_code: int = 2) -> None:
        super().__init__(message)
        self.exit_code = exit_code


@dataclass(frozen=True)
class EvalPaths:
    gold: Path
    results_dir: Path
    spend: Path

    @classmethod
    def from_dir(cls, directory: Path) -> EvalPaths:
        return cls(
            gold=directory / "gold.yaml",
            results_dir=directory / "results",
            spend=directory / "results" / "spend.json",
        )

    @classmethod
    def default(cls) -> EvalPaths:
        override = os.environ.get(EVALS_DIR_ENV, "").strip()
        if override:
            return cls.from_dir(Path(override))
        return cls(
            gold=config.GOLD_YAML,
            results_dir=config.RESULTS_DIR,
            spend=config.RESULTS_DIR / "spend.json",
        )


# ---- cases and projection -----------------------------------------------------------------------
def load_gold(path: Path) -> GoldFile:
    if not path.is_file():
        raise EvalRunError(
            f"{_show(path)} does not exist yet, so there are no cases to run or project. "
            "The gold set has to be written first."
        )
    try:
        return GoldFile.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    except Exception as exc:
        raise EvalRunError(f"{_show(path)} could not be read: {_one_line(exc)}") from None


def arm_cases(gold: GoldFile, arm: str) -> list[GoldCase]:
    """Every case the arm runs, in gold order. Arm C runs only trap and free_sql cases."""
    if arm == "baseline_defs":
        return [c for c in gold.cases if c.category in ARM_C_CATEGORIES]
    return list(gold.cases)


def select_cases(gold: GoldFile, arm: str, only: Sequence[str] | None = None) -> list[GoldCase]:
    cases = arm_cases(gold, arm)
    if not only:
        return cases
    by_id = {c.id: c for c in cases}
    known = {c.id for c in gold.cases}
    chosen: dict[str, GoldCase] = {}
    for cid in only:
        if cid in by_id:
            chosen[cid] = by_id[cid]
        elif cid in known:
            raise EvalRunError(
                f"case {cid} is not run in arm {arm} (arm C runs only trap and free_sql cases)"
            )
        else:
            raise EvalRunError(f"unknown case id {cid!r}")
    order = {c.id: i for i, c in enumerate(cases)}
    return sorted(chosen.values(), key=lambda c: order[c.id])


@dataclass(frozen=True)
class Projection:
    arm: str
    n_cases: int
    steps_per_case: int
    per_step_usd: float
    measured: bool  # True when per_step_usd came from the ledger
    remaining_usd: float
    limit_usd: float | None = None
    safety_factor: float = SAFETY_FACTOR

    @property
    def projected_usd(self) -> float:
        return round(self.n_cases * self.steps_per_case * self.per_step_usd * self.safety_factor, 4)

    @property
    def budget_usd(self) -> float:
        if self.limit_usd is None:
            return self.remaining_usd
        return min(self.remaining_usd, self.limit_usd)

    @property
    def over_budget(self) -> bool:
        return self.projected_usd > self.budget_usd

    def lines(self) -> list[str]:
        source = (
            "measured in the spend ledger" if self.measured else "fallback, nothing measured yet"
        )
        out = [
            f"arm {self.arm}: {self.n_cases} case(s) to run",
            f"projected cost = cases x steps per case x cost per step x {self.safety_factor:g} = "
            f"{self.n_cases} x {self.steps_per_case} x US${self.per_step_usd:g} x "
            f"{self.safety_factor:g} "
            f"= US${self.projected_usd:.2f}",
            f"cost per step US${self.per_step_usd:g} ({source})",
            f"remaining cap US${self.remaining_usd:.2f}",
        ]
        if self.limit_usd is not None:
            out.append(f"--limit-usd US${self.limit_usd:.2f}")
        out.append(
            "a real run would be REFUSED (projection above the budget)"
            if self.over_budget
            else "within the budget"
        )
        return out


def project(
    arm: str,
    n_cases: int,
    *,
    spend_path: Path,
    limit_usd: float | None = None,
    safety_factor: float = SAFETY_FACTOR,
) -> Projection:
    per_step = measured_cost_per_step(spend_path)
    return Projection(
        arm=arm,
        n_cases=n_cases,
        steps_per_case=EXPECTED_STEPS[arm],
        per_step_usd=per_step if per_step is not None else FALLBACK_COST_PER_STEP,
        measured=per_step is not None,
        remaining_usd=remaining_usd(spend_path),
        limit_usd=limit_usd,
        safety_factor=safety_factor,
    )


# ---- what each arm was told ---------------------------------------------------------------------
def definitions_path() -> Path:
    from plainquery.agent import prompts

    # The prompt builder reads this module-level name, so read the same one (tests replace it).
    return Path(vars(prompts)["BASELINE_DEFINITIONS_MD"])


def told_text(
    arm: str, prompt_hash_value: str, tool_names: Sequence[str], profile_note: str
) -> str:
    """Exactly what the arm was given, for the results file and the README. Plan section 6."""
    tools = ", ".join(tool_names)
    common = (
        f"System prompt hash {prompt_hash_value} (plainquery/agent/prompts.py). Tools: {tools}. "
        "The same final output contract (answer with claims bound to result cells, clarify, "
        "decline), the same claim verification, the same as-of date 2026-12-01 and the same "
        f"step, time and retry limits. SQL goes through the same guard and engine ({profile_note}). "
        "Each case is one fresh run with an empty result store, n=1."
    )
    if arm == "governed":
        return (
            "Arm A, governed. "
            + common
            + " The system prompt is the governed one: prefer governed metrics, ask when a term is "
            "ambiguous. The first message holds the question, the as-of date, the server-side term "
            "lookup (which names governed metrics and flags ambiguous terms) and the resolved "
            "relative dates. Schema descriptions are the neutral ones from semantic/schema.yaml. "
            "Extra documents: none."
        )
    gate = (
        "The baseline arms are not told about metrics. They do not see the term lookup, because it "
        "names governed metrics. The server-side resolver still runs and the same ambiguity gate "
        "still applies: a final `answer` to a question with an ambiguous term is rejected, and the "
        "rejection lists the options, so a clarify can still be reached."
    )
    base = (
        f"{common} There are no governed metrics: no list_metrics, describe_metric, resolve_terms "
        "or run_metric. The system prompt says to write DuckDB SQL over the schema. The first "
        "message holds the question, the as-of date and the resolved relative dates. Schema "
        "descriptions are the neutral factual ones from semantic/schema.yaml: they say nothing "
        "about how to treat is_test or redelivery_of. " + gate
    )
    if arm == "baseline":
        return "Arm B, baseline. " + base + " Extra documents: none."
    digest = "missing"
    with contextlib.suppress(OSError):
        raw = definitions_path().read_bytes().replace(b"\r\n", b"\n")
        digest = hashlib.sha256(raw).hexdigest()[:16]
    return (
        "Arm C, baseline plus definitions. "
        + base
        + " Extra document: evals/baseline_definitions.md (sha256 prefix "
        f"{digest}), a plain-English analyst wiki page of the business definitions, appended "
        "verbatim to the system prompt. It has no SQL and no YAML filter strings. Arm C runs only "
        "on the trap and free_sql cases."
    )


# ---- results file -------------------------------------------------------------------------------
def results_path(results_dir: Path, day: str, arm: str) -> Path:
    return results_dir / f"model-{day}-{arm}.json"


def load_arm_results(path: Path) -> ArmResults:
    return ArmResults.model_validate_json(path.read_text(encoding="utf-8"))


def write_arm_results(path: Path, results: ArmResults) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    text = json.dumps(results.model_dump(mode="json"), indent=2) + "\n"
    with tmp.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    os.replace(tmp, path)


def find_resume_file(results_dir: Path, arm: str, day: str) -> Path | None:
    """Today's file for the arm when it exists, else the newest partial file of the arm."""
    today_file = results_path(results_dir, day, arm)
    if today_file.is_file():
        return today_file
    partial: list[Path] = []
    for p in sorted(results_dir.glob(f"model-*-{arm}.json")):
        try:
            r = load_arm_results(p)
        except Exception:
            continue
        if r.arm == arm and r.notes.startswith("partial"):
            partial.append(p)
    return partial[-1] if partial else None


# ---- running ------------------------------------------------------------------------------------
@dataclass
class ArmRun:
    path: Path
    results: ArmResults
    ran: int
    skipped: int
    stopped_early: str | None = None

    @property
    def complete(self) -> bool:
        return self.results.notes.startswith("complete")


def _show(path: Path) -> str:
    try:
        return path.resolve().relative_to(config.ROOT).as_posix()
    except ValueError:
        return path.name


def _one_line(exc: BaseException, limit: int = 200) -> str:
    text = str(exc).strip()
    first = text.splitlines()[0] if text else type(exc).__name__
    return f"{type(exc).__name__}: {first[:limit]}"


def _default_toolbox(arm: str) -> ToolBox:
    """A fresh real toolbox. The eval profile is applied when the toolbox exposes `profile`."""
    from plainquery.tools.registry import build_toolbox

    return build_toolbox(cast("Arm", arm), config.EVAL)


def _profile_note(tb: ToolBox) -> str:
    prof = getattr(tb, "profile", None)
    if isinstance(prof, config.Profile):
        return f"profile {prof.name}: {prof.max_rows} rows, {prof.timeout_s:g} s"
    agent = config.AGENT
    return f"profile {agent.name}: {agent.max_rows} rows, {agent.timeout_s:g} s"


def _harness_failure(case: GoldCase, exc: BaseException) -> CaseResult:
    return CaseResult(
        case_id=case.id,
        category=case.category,
        passed=False,
        failure_type="other",
        outcome_kind="stopped",
        stop_reason="harness_error",
        detail=f"harness error, not a model result: {_one_line(exc)}",
    )


def _precheck_gold(
    cases: Sequence[GoldCase], gold_fn: GoldFn, scorer: Scorer
) -> dict[str, ResultSet]:
    """Run every gold reference and score it against itself BEFORE any model call. A broken gold
    query or a scorer that is not written yet must stop the run, never become a wrong_result."""
    from evals.case_scoring import GoldError

    gold: dict[str, ResultSet] = {}
    for case in cases:
        if case.expect != "result":
            continue
        try:
            gold[case.id] = gold_fn(case)
        except GoldError as exc:
            raise EvalRunError(f"gold reference of {case.id} failed: {exc}") from None
        try:
            self_score = scorer(gold[case.id], gold[case.id], case)
        except NotImplementedError:
            raise EvalRunError(
                "the result-set scorer (evals/scoring.py) is not written yet"
            ) from None
        if not self_score.passed:
            raise EvalRunError(
                f"the scorer rejects the gold result of {case.id} against itself: "
                f"{self_score.reason}"
            )
    return gold


def run_arm(
    arm: str,
    cases: Sequence[GoldCase],
    *,
    all_arm_cases: Sequence[GoldCase],
    paths: EvalPaths,
    driver_factory: DriverFactory,
    toolbox_factory: ToolboxFactory,
    scorer: Scorer,
    gold_fn: GoldFn,
    today: str | None = None,
    resume: bool = False,
    limit_usd: float | None = None,
    safety_factor: float = SAFETY_FACTOR,
    out: Callable[[str], None] = print,
) -> ArmRun:
    """Run `cases` (a subset of `all_arm_cases`) through arm `arm`. See the module docstring."""
    from evals.case_scoring import score_case
    from plainquery.agent.loop import run_agent
    from plainquery.agent.prompts import PromptError, prompt_hash

    if arm not in ARMS:
        raise EvalRunError(f"unknown arm {arm!r}")
    day = today or date.today().isoformat()
    try:
        phash = prompt_hash(arm)
    except PromptError as exc:
        raise EvalRunError(f"arm {arm} cannot run: {exc.message}") from None

    # 1. the results file: a new one, or the partial one to continue
    prior: ArmResults | None = None
    target = results_path(paths.results_dir, day, arm)
    if resume:
        found = find_resume_file(paths.results_dir, arm, day)
        if found is not None:
            target = found
            prior = load_arm_results(found)
    elif target.exists():
        raise EvalRunError(
            f"{_show(target)} already exists. Use --resume to continue it, or move it away first."
        )

    # 2. the driver (its model and name go into the file)
    try:
        driver = driver_factory()
    except NotImplementedError:
        raise EvalRunError("this driver is not implemented yet") from None
    except Exception as exc:
        raise EvalRunError(f"the driver could not be built: {_one_line(exc)}") from None
    if prior is not None and (
        prior.model != driver.model or prior.driver != driver.name or prior.prompt_hash != phash
    ):
        raise EvalRunError(
            f"{_show(target)} was made with model {prior.model}, driver {prior.driver}, prompt "
            f"{prior.prompt_hash}; now it is {driver.model}, {driver.name}, {phash}. Mixing them "
            "would make one results file from two setups, so --resume is refused."
        )

    done: dict[str, CaseResult] = {r.case_id: r for r in prior.cases} if prior else {}
    todo = [c for c in cases if c.id not in done]
    skipped = len(cases) - len(todo)

    # 3. budget
    proj = project(
        arm, len(todo), spend_path=paths.spend, limit_usd=limit_usd, safety_factor=safety_factor
    )
    for line in proj.lines():
        out(line)
    if todo and proj.over_budget:
        raise EvalRunError(
            f"refused: projected US${proj.projected_usd:.2f} is above the budget "
            f"US${proj.budget_usd:.2f}",
            exit_code=3,
        )

    # 4. gold, before any model call
    gold = _precheck_gold(todo, gold_fn, scorer)

    try:
        first_toolbox = toolbox_factory(arm)
    except Exception as exc:
        raise EvalRunError(f"the toolbox could not be built: {_one_line(exc)}") from None
    told = told_text(arm, phash, first_toolbox.tool_names(), _profile_note(first_toolbox))
    base = prior or ArmResults(
        date=day,
        arm=cast("Arm", arm),
        model=driver.model,
        driver=driver.name,
        prompt_hash=phash,
        n_per_case=1,
        told=told,
        cases=[],
    )
    order = {c.id: i for i, c in enumerate(all_arm_cases)}

    def snapshot(stopped: str | None) -> ArmResults:
        rows = sorted(done.values(), key=lambda r: order.get(r.case_id, len(order)))
        status = "complete" if all(c.id in done for c in all_arm_cases) else "partial"
        notes = f"{status}: {len(done)} of {len(all_arm_cases)} cases run"
        if stopped:
            notes += f"; stopped early: {stopped}"
        return base.model_copy(
            update={
                "cases": rows,
                "cost_usd": round(sum(r.cost_usd for r in rows), 6),
                "notes": notes,
            }
        )

    # 5. the cases
    ran = 0
    spent = 0.0
    failures_in_a_row = 0
    stopped: str | None = None
    for i, case in enumerate(todo, start=1):
        if limit_usd is not None and spent >= limit_usd:
            stopped = f"--limit-usd US${limit_usd:.2f} reached"
            break
        if remaining_usd(paths.spend) <= 0:
            stopped = "the spending cap is used up"
            break
        started = time.monotonic()
        harness_error = False
        try:
            toolbox = first_toolbox if i == 1 else toolbox_factory(arm)
            run = run_agent(
                case.question,
                driver=driver,
                toolbox=toolbox,
                run_id=f"eval-{arm}-{case.id}",
                runs_made=1,
                runs_discarded=0,
            )
            result = score_case(
                case, run, gold.get(case.id), scorer, latency_s=time.monotonic() - started
            )
            cost_known = run.trace.header.tokens.cost_usd is not None
        except Exception as exc:
            harness_error = True
            cost_known = True
            result = _harness_failure(case, exc)
        ran += 1
        done[case.id] = result
        spent += result.cost_usd
        purpose = f"eval {arm} {case.id}" + ("" if cost_known else " (cost not reported)")
        record_spend(purpose, result.steps, result.cost_usd, path=paths.spend)
        write_arm_results(target, snapshot(None))
        verdict = "PASS" if result.passed else f"FAIL {result.failure_type}"
        out(
            f"[{i}/{len(todo)}] {case.id}: {verdict}, {result.steps} step(s), "
            f"US${result.cost_usd:.4f}, {result.latency_s:.1f} s"
        )
        failures_in_a_row = failures_in_a_row + 1 if harness_error else 0
        if failures_in_a_row >= MAX_CONSECUTIVE_HARNESS_FAILURES:
            stopped = f"{failures_in_a_row} harness errors in a row"
            break

    final = snapshot(stopped)
    if ran > 0 and stopped:
        write_arm_results(target, final)  # keep the reason the run stopped in the file
    return ArmRun(path=target, results=final, ran=ran, skipped=skipped, stopped_early=stopped)


# ---- command line -------------------------------------------------------------------------------
def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--arm", required=True, choices=ARMS, help="governed (A), baseline (B), baseline_defs (C)"
    )
    parser.add_argument(
        "--cases", default="", help="comma separated case ids (default: all cases of the arm)"
    )
    parser.add_argument(
        "--resume", action="store_true", help="skip cases already in the arm's partial file"
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="print the projection and cases, no model call"
    )
    parser.add_argument(
        "--driver",
        default="claude-code",
        choices=("claude-code",),
        help="published numbers use claude-code",
    )
    parser.add_argument("--model", default=None, help=f"model id (default {config.DEFAULT_MODEL})")
    parser.add_argument(
        "--limit-usd", type=float, default=None, help="refuse and stop above this many US dollars"
    )
    parser.add_argument(
        "--safety-factor",
        type=float,
        default=SAFETY_FACTOR,
        help=f"projection multiplier (default {SAFETY_FACTOR}, minimum 1). The run still stops "
        "when actual spend reaches the remaining cap.",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m evals.run_model", description="Run the model-in-the-loop eval for one arm."
    )
    add_arguments(parser)
    return parser


def _default_gold_fn(case: GoldCase) -> ResultSet:
    from evals.case_scoring import compute_gold

    return compute_gold(case)


def _default_driver(args: argparse.Namespace) -> DriverFactory:
    def factory() -> Driver:
        from plainquery.agent.drivers import make_driver

        return make_driver(args.driver, args.model)

    return factory


def run(
    args: argparse.Namespace,
    *,
    paths: EvalPaths | None = None,
    driver_factory: DriverFactory | None = None,
    toolbox_factory: ToolboxFactory | None = None,
    scorer: Scorer | None = None,
    gold_fn: GoldFn | None = None,
    today: str | None = None,
    out: Callable[[str], None] = print,
) -> int:
    """Run the command for parsed `args`. The keyword parameters exist so tests inject fakes and
    temporary paths; the command line never sets them.
    Exit codes: 0 done, 2 cannot start, 3 refused on budget, 4 stopped early (partial file)."""
    p = paths or EvalPaths.default()
    arm: str = args.arm
    try:
        gold = load_gold(p.gold)
        only = [x.strip() for x in str(args.cases).split(",") if x.strip()]
        cases = select_cases(gold, arm, only)
        if not cases:
            raise EvalRunError("no cases selected")
        if args.safety_factor < 1:
            raise EvalRunError("--safety-factor must be at least 1")
        if args.limit_usd is not None and args.limit_usd <= 0:
            raise EvalRunError("--limit-usd must be above zero")
        if args.dry_run:
            return _dry_run(args, p, arm, cases, out)
        if scorer is None:
            from evals.case_scoring import compare_results

            scorer = compare_results
        outcome = run_arm(
            arm,
            cases,
            all_arm_cases=arm_cases(gold, arm),
            paths=p,
            driver_factory=driver_factory or _default_driver(args),
            toolbox_factory=toolbox_factory or _default_toolbox,
            scorer=scorer,
            gold_fn=gold_fn or _default_gold_fn,
            today=today,
            resume=bool(args.resume),
            limit_usd=args.limit_usd,
            safety_factor=args.safety_factor,
            out=out,
        )
    except EvalRunError as exc:
        out(f"run_model: {exc}")
        return exc.exit_code
    r = outcome.results
    passed = sum(1 for c in r.cases if c.passed)
    out(
        f"{_show(outcome.path)}: {r.notes}; {passed} of {len(r.cases)} passed; "
        f"{outcome.ran} run now, {outcome.skipped} skipped (already in the file); "
        f"cost US${r.cost_usd:.4f}"
    )
    return 4 if outcome.stopped_early else 0


def _dry_run(
    args: argparse.Namespace,
    paths: EvalPaths,
    arm: str,
    cases: Sequence[GoldCase],
    out: Callable[[str], None],
) -> int:
    todo = list(cases)
    if args.resume:
        found = find_resume_file(paths.results_dir, arm, date.today().isoformat())
        if found is not None:
            have = {c.case_id for c in load_arm_results(found).cases}
            todo = [c for c in cases if c.id not in have]
            out(f"resuming {_show(found)}: {len(have)} case(s) already in the file")
    out("dry run: no model is called, nothing is written")
    if arm == "baseline_defs" and not definitions_path().is_file():
        out(
            "warning: evals/baseline_definitions.md does not exist yet; "
            "arm baseline_defs cannot run"
        )
    for line in project(
        arm,
        len(todo),
        spend_path=paths.spend,
        limit_usd=args.limit_usd,
        safety_factor=args.safety_factor,
    ).lines():
        out(line)
    out(f"cases ({len(todo)}):")
    for c in todo:
        out(f"  {c.id}  {c.category}  expect {c.expect}")
    return 0


def main(argv: Sequence[str] | None = None, **injected: Any) -> int:
    args = build_parser().parse_args(list(argv) if argv is not None else None)
    return run(args, **injected)


if __name__ == "__main__":
    raise SystemExit(main())
