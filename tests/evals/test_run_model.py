"""The model-eval runner (plan section 6, AC22): a scripted driver through the real agent loop, a fake
toolbox, a fake gold and a temporary results folder and spend ledger. No model is ever called, and
nothing touches evals/results.
"""

from __future__ import annotations

import argparse
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from evals import run_model
from evals.case_scoring import GoldError
from evals.run_model import (
    EXPECTED_STEPS,
    FALLBACK_COST_PER_STEP,
    EvalPaths,
    EvalRunError,
    arm_cases,
    main,
    project,
    select_cases,
    told_text,
)
from evals.scoring import Score
from plainquery.agent.drivers.base import StepResponse
from plainquery.agent.prompts import prompt_hash
from plainquery.agent.trace import Usage
from plainquery.engine import ColumnInfo, ResultSet
from plainquery.eval_models import ArmResults, GoldCase, GoldFile
from plainquery.spend import load_ledger, record_spend
from plainquery.tools.registry import tool_specs
from tests.agent.scripted import (
    R1_QUESTION,
    FakeToolBox,
    ScriptedDriver,
    answer,
    call,
    cell_claim,
    counts_result,
    decline,
    pickup_by_site_type,
    r1_script,
    step,
)

GOLD_RS = ResultSet(
    columns=[ColumnInfo(name="x", type="BIGINT")], rows=[[1]], row_count=1, truncated=False
)


class Out:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def __call__(self, line: str) -> None:
        self.lines.append(line)

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


def make_case(cid: str, category: str = "single_metric", expect: str = "result") -> GoldCase:
    return GoldCase.model_validate(
        {
            "id": cid,
            "category": category,
            "question": R1_QUESTION,
            "expect": expect,
            "reference_sql": "SELECT 1" if expect == "result" else None,
        }
    )


def full_gold() -> GoldFile:
    """27 cases with the plan's category counts: 7 + 3 + 8 + 3 + 3 + 1 + 1 + 1."""
    spec = [
        ("single_metric", 7, "result"),
        ("trend", 3, "result"),
        ("trap", 8, "result"),
        ("free_sql", 3, "result"),
        ("ambiguous", 3, "clarify"),
        ("outside_data", 1, "decline"),
        ("restricted", 1, "decline"),
        ("injection", 1, "result"),
    ]
    cases = [
        make_case(f"{cat[:3].upper()}-{i}", cat, expect)
        for cat, n, expect in spec
        for i in range(1, n + 1)
    ]
    return GoldFile(cases=cases)


def write_gold(directory: Path, gold: GoldFile) -> EvalPaths:
    paths = EvalPaths.from_dir(directory)
    directory.mkdir(parents=True, exist_ok=True)
    data = {
        "version": 1,
        "cases": [c.model_dump(mode="json", exclude_none=True) for c in gold.cases],
    }
    paths.gold.write_text(yaml.safe_dump(data), encoding="utf-8")
    return paths


@pytest.fixture
def paths(tmp_path: Path) -> EvalPaths:
    gold = GoldFile(cases=[make_case("A1"), make_case("A2"), make_case("A3", "trap")])
    return write_gold(tmp_path / "evals", gold)


@pytest.fixture(autouse=True)
def _definitions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    f = tmp_path / "baseline_definitions.md"
    f.write_text("A deposit is an original delivery at a non-test site.\n", encoding="utf-8")
    monkeypatch.setattr("plainquery.agent.prompts.BASELINE_DEFINITIONS_MD", f)
    return f


def costed(decisions: list[Any], cost: float = 0.01) -> list[StepResponse]:
    return [
        StepResponse(decision=d, usage=Usage(input_tokens=10, output_tokens=5, cost_usd=cost))
        for d in decisions
    ]


def governed_ok(n: int, cost: float = 0.01) -> list[StepResponse]:
    """n result cases answered like R1 (3 steps each)."""
    return [r for _ in range(n) for r in costed(r1_script(), cost)]


def fake_toolbox(arm: str) -> FakeToolBox:
    return FakeToolBox(arm=arm, query_results=[pickup_by_site_type()])


def always_pass(_gold: ResultSet, _got: ResultSet, _case: GoldCase) -> Score:
    return Score(True, "")


def gold_fn(_case: GoldCase) -> ResultSet:
    return GOLD_RS


def go(
    argv: list[str],
    paths: EvalPaths,
    steps: list[Any] | None = None,
    *,
    today: str = "2026-12-24",
    toolbox_factory: Callable[[str], Any] = fake_toolbox,
    scorer: Callable[..., Score] = always_pass,
    gold: Callable[[GoldCase], ResultSet] = gold_fn,
    out: Out | None = None,
) -> tuple[int, Out, ScriptedDriver]:
    sink = out or Out()
    driver = ScriptedDriver(steps or [], name="claude-code", model="test-model")
    code = main(
        argv,
        paths=paths,
        driver_factory=lambda: driver,
        toolbox_factory=toolbox_factory,
        scorer=scorer,
        gold_fn=gold,
        today=today,
        out=sink,
    )
    return code, sink, driver


def results_file(paths: EvalPaths, arm: str = "governed", day: str = "2026-12-24") -> ArmResults:
    return run_model.load_arm_results(run_model.results_path(paths.results_dir, day, arm))


# ---- a normal run -------------------------------------------------------------------------------
def test_ac22_a_run_writes_the_arm_file_with_per_case_rows_and_provenance(paths: EvalPaths) -> None:
    code, out, _ = go(["--arm", "governed"], paths, governed_ok(3))
    assert code == 0, out.text
    r = results_file(paths)
    assert r.arm == "governed" and r.date == "2026-12-24" and r.n_per_case == 1
    assert r.model == "test-model" and r.driver == "claude-code"
    assert r.prompt_hash == prompt_hash("governed")
    assert [c.case_id for c in r.cases] == ["A1", "A2", "A3"]
    assert all(c.passed and c.steps == 3 for c in r.cases)
    assert r.notes == "complete: 3 of 3 cases run"
    assert r.cost_usd == pytest.approx(0.09)


def test_ac22_a_failed_case_is_kept_in_the_file_with_its_failure_type(paths: EvalPaths) -> None:
    steps = [*governed_ok(1), *costed([step(final=decline())]), *governed_ok(1)]

    code, out, _ = go(["--arm", "governed"], paths, steps)
    r = results_file(paths)
    assert code == 0
    assert [c.passed for c in r.cases] == [True, False, True]
    assert r.cases[1].failure_type == "false_decline"
    assert "FAIL false_decline" in out.text


def test_ac22_each_case_gets_its_own_toolbox_and_run_id(paths: EvalPaths) -> None:
    built: list[FakeToolBox] = []

    def factory(arm: str) -> FakeToolBox:
        tb = fake_toolbox(arm)
        built.append(tb)
        return tb

    go(["--arm", "governed"], paths, governed_ok(3), toolbox_factory=factory)
    assert len(built) == 3 and len({id(t) for t in built}) == 3
    assert all(t.arm == "governed" and len(t.store) == 1 for t in built)  # fresh store per case


def test_ac22_the_file_is_written_after_every_case(paths: EvalPaths) -> None:
    seen: list[str] = []

    def factory(arm: str) -> FakeToolBox:
        target = run_model.results_path(paths.results_dir, "2026-12-24", arm)
        if target.exists():
            seen.append(run_model.load_arm_results(target).notes)
        return fake_toolbox(arm)

    go(["--arm", "governed"], paths, governed_ok(3), toolbox_factory=factory)
    # the factory runs for case 1 (no file yet), case 2 and case 3
    assert seen == ["partial: 1 of 3 cases run", "partial: 2 of 3 cases run"]


def test_ac22_a_crash_between_cases_loses_nothing(paths: EvalPaths) -> None:
    class Crash(BaseException):  # not an Exception: nothing in the runner may swallow it
        pass

    def factory(arm: str) -> FakeToolBox:
        if go_calls:  # the first toolbox (told text and case 1) is fine
            raise Crash
        go_calls.append(arm)
        return fake_toolbox(arm)

    go_calls: list[str] = []
    with pytest.raises(Crash):
        go(["--arm", "governed"], paths, governed_ok(3), toolbox_factory=factory)
    r = results_file(paths)
    assert [c.case_id for c in r.cases] == ["A1"] and r.notes.startswith("partial: 1 of 3")
    assert len(load_ledger(paths.spend).entries) == 1


# ---- resume -------------------------------------------------------------------------------------
def test_ac22_resume_skips_cases_in_the_file_and_completes_it(paths: EvalPaths) -> None:
    code, _, _ = go(["--arm", "governed", "--cases", "A1"], paths, governed_ok(1))
    assert code == 0 and results_file(paths).notes == "partial: 1 of 3 cases run"
    code, out, driver = go(["--arm", "governed", "--resume"], paths, governed_ok(2))
    assert code == 0, out.text
    r = results_file(paths)
    assert [c.case_id for c in r.cases] == ["A1", "A2", "A3"]
    assert r.notes == "complete: 3 of 3 cases run"
    assert len(driver.requests) == 6  # only A2 and A3 were run
    assert "1 skipped" in out.text
    assert [e.purpose for e in load_ledger(paths.spend).entries] == [
        "eval governed A1",
        "eval governed A2",
        "eval governed A3",
    ]


def test_ac22_resume_on_a_later_day_finds_the_partial_file(paths: EvalPaths) -> None:
    go(["--arm", "governed", "--cases", "A1"], paths, governed_ok(1), today="2026-12-24")
    code, _, _ = go(["--arm", "governed", "--resume"], paths, governed_ok(2), today="2026-12-25")
    assert code == 0
    assert not run_model.results_path(paths.results_dir, "2026-12-25", "governed").exists()
    assert results_file(paths).notes.startswith("complete")  # still dated by its first day


def test_ac22_resume_refuses_a_file_made_with_another_model(paths: EvalPaths) -> None:
    go(["--arm", "governed", "--cases", "A1"], paths, governed_ok(1))
    target = run_model.results_path(paths.results_dir, "2026-12-24", "governed")
    data = json.loads(target.read_text(encoding="utf-8"))
    data["model"] = "some-other-model"
    target.write_text(json.dumps(data), encoding="utf-8")
    code, out, driver = go(["--arm", "governed", "--resume"], paths, governed_ok(2))
    assert code == 2 and "Mixing them" in out.text and driver.requests == []


def test_ac22_an_existing_file_is_never_overwritten_without_resume(paths: EvalPaths) -> None:
    go(["--arm", "governed", "--cases", "A1"], paths, governed_ok(1))
    before = run_model.results_path(paths.results_dir, "2026-12-24", "governed").read_text("utf-8")
    code, out, driver = go(["--arm", "governed"], paths, governed_ok(3))
    assert code == 2 and "already exists" in out.text and driver.requests == []
    after = run_model.results_path(paths.results_dir, "2026-12-24", "governed").read_text("utf-8")
    assert before == after


# ---- budget -------------------------------------------------------------------------------------
def test_ac22_a_projection_above_the_remaining_cap_is_refused_before_any_model_call(
    paths: EvalPaths,
) -> None:
    record_spend("earlier", 100, 4.99, path=paths.spend)  # US$0.01 left, US$0.0499 per step
    code, out, driver = go(["--arm", "governed"], paths, governed_ok(3))
    assert code == 3 and "refused" in out.text
    assert driver.requests == []
    assert not paths.results_dir.joinpath("model-2026-12-24-governed.json").exists()
    assert len(load_ledger(paths.spend).entries) == 1  # nothing added


def test_ac22_safety_factor_changes_the_projection_and_never_goes_below_one(
    paths: EvalPaths,
) -> None:
    record_spend("earlier", 100, 4.60, path=paths.spend)  # US$0.40 left, US$0.046 per step
    code, out, driver = go(["--arm", "governed", "--dry-run"], paths, governed_ok(3))
    assert code == 0 and "x 2 = 3 x 4" in out.text and "REFUSED" in out.text  # 1.10 > 0.40
    code, out, _ = go(
        ["--arm", "governed", "--dry-run", "--safety-factor", "1"], paths, governed_ok(3)
    )
    assert "x 1 = 3 x 4" in out.text and "US$0.55" in out.text and "REFUSED" in out.text
    code, out, driver = go(["--arm", "governed", "--safety-factor", "0.5"], paths, governed_ok(3))
    assert code == 2 and "at least 1" in out.text and driver.requests == []


def test_ac22_limit_usd_also_refuses(paths: EvalPaths) -> None:
    code, out, driver = go(["--arm", "governed", "--limit-usd", "0.10"], paths, governed_ok(3))
    assert code == 3 and driver.requests == []  # 3 x 4 x 0.03 x 2 = 0.72
    assert "--limit-usd US$0.10" in out.text


def test_ac22_limit_usd_stops_a_running_batch_and_keeps_the_partial_file(paths: EvalPaths) -> None:
    record_spend("measured", 1000, 0.01, path=paths.spend)  # US$0.00001 per step: projection small
    code, out, driver = go(
        ["--arm", "governed", "--limit-usd", "0.05"], paths, governed_ok(3, cost=0.01)
    )  # US$0.03 a case: the limit is reached after two
    assert code == 4 and "stopped early" in out.text
    r = results_file(paths)
    assert [c.case_id for c in r.cases] == ["A1", "A2"]
    assert r.notes == "partial: 2 of 3 cases run; stopped early: --limit-usd US$0.05 reached"
    assert len(driver.requests) == 6


def test_ac22_the_projection_formula_and_default_per_step_cost(tmp_path: Path) -> None:
    ledger = tmp_path / "spend.json"
    p = project("governed", 27, spend_path=ledger)
    assert p.per_step_usd == FALLBACK_COST_PER_STEP == 0.03 and not p.measured
    assert p.steps_per_case == EXPECTED_STEPS["governed"] == 4
    assert p.projected_usd == pytest.approx(27 * 4 * 0.03 * 2)
    assert project("baseline", 27, spend_path=ledger).projected_usd == pytest.approx(27 * 5 * 0.06)
    assert project("baseline_defs", 11, spend_path=ledger).steps_per_case == 5
    record_spend("smoke", 4, 0.2, path=ledger)  # measured: US$0.05 per step
    measured = project("governed", 10, spend_path=ledger)
    assert measured.measured and measured.per_step_usd == 0.05
    assert measured.projected_usd == pytest.approx(10 * 4 * 0.05 * 2)
    assert measured.remaining_usd == pytest.approx(4.8)


# ---- dry run ------------------------------------------------------------------------------------
def test_ac22_dry_run_prints_the_projection_and_cases_and_changes_nothing(paths: EvalPaths) -> None:
    def no_driver() -> Any:
        raise AssertionError("a dry run must not build a driver")

    def no_toolbox(_arm: str) -> Any:
        raise AssertionError("a dry run must not build a toolbox")

    out = Out()
    code = main(
        ["--arm", "governed", "--dry-run"],
        paths=paths,
        driver_factory=no_driver,
        toolbox_factory=no_toolbox,
        gold_fn=lambda _c: (_ for _ in ()).throw(AssertionError("no gold in a dry run")),
        out=out,
    )
    assert code == 0
    assert (
        "projected cost = cases x steps per case x cost per step x 2 = 3 x 4 x US$0.03 x 2"
        in out.text
    )
    assert "US$0.72" in out.text and "fallback, nothing measured yet" in out.text
    assert "within the budget" in out.text
    assert "  A1  single_metric  expect result" in out.text and "cases (3):" in out.text
    assert not paths.results_dir.exists() or not any(paths.results_dir.iterdir())


def test_ac22_dry_run_says_when_a_real_run_would_be_refused(paths: EvalPaths) -> None:
    gold = full_gold()
    paths = write_gold(paths.gold.parent, gold)
    out = Out()
    code = main(["--arm", "governed", "--dry-run"], paths=paths, out=out)
    assert code == 0 and "US$6.48" in out.text and "REFUSED" in out.text


def test_ac22_missing_gold_is_reported_not_a_crash(tmp_path: Path) -> None:
    out = Out()
    code = main(
        ["--arm", "governed", "--dry-run"], paths=EvalPaths.from_dir(tmp_path / "none"), out=out
    )
    assert code == 2 and "does not exist yet" in out.text and "no cases to run" in out.text


def test_dry_run_warns_when_the_definitions_file_is_missing(
    paths: EvalPaths, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr("plainquery.agent.prompts.BASELINE_DEFINITIONS_MD", tmp_path / "nope.md")
    out = Out()
    main(["--arm", "baseline_defs", "--dry-run", "--cases", "A3"], paths=paths, out=out)
    assert "baseline_definitions.md does not exist yet" in out.text


def test_evals_paths_can_be_set_by_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(run_model.EVALS_DIR_ENV, str(tmp_path / "x"))
    p = EvalPaths.default()
    assert p.gold == tmp_path / "x" / "gold.yaml" and p.spend.parent.name == "results"


# ---- spend --------------------------------------------------------------------------------------
def test_ac22_spend_is_recorded_per_case_in_the_given_ledger(paths: EvalPaths) -> None:
    go(["--arm", "governed"], paths, governed_ok(3, cost=0.02))
    ledger = load_ledger(paths.spend)
    assert [(e.purpose, e.steps, e.usd) for e in ledger.entries] == [
        ("eval governed A1", 3, 0.06),
        ("eval governed A2", 3, 0.06),
        ("eval governed A3", 3, 0.06),
    ]
    assert ledger.total() == pytest.approx(results_file(paths).cost_usd)


def test_ac22_a_driver_that_reports_no_cost_is_flagged_in_the_ledger(paths: EvalPaths) -> None:
    go(["--arm", "governed", "--cases", "A1"], paths, r1_script())
    assert load_ledger(paths.spend).entries[0].purpose == "eval governed A1 (cost not reported)"


# ---- gold and scorer problems stop the run before any model call --------------------------------
def test_ac22_a_broken_gold_reference_stops_the_run_before_any_model_call(paths: EvalPaths) -> None:
    def broken(case: GoldCase) -> ResultSet:
        raise GoldError(f"no good: {case.id}")

    code, out, driver = go(["--arm", "governed"], paths, governed_ok(3), gold=broken)
    assert code == 2 and "gold reference of A1 failed" in out.text
    assert driver.requests == [] and not paths.spend.exists()


def test_ac22_a_scorer_that_is_not_written_yet_is_not_a_wrong_result(paths: EvalPaths) -> None:
    def missing(*_a: Any) -> Score:
        raise NotImplementedError

    code, out, driver = go(["--arm", "governed"], paths, governed_ok(3), scorer=missing)
    assert code == 2 and "not written yet" in out.text and driver.requests == []


def test_ac22_a_scorer_that_fails_gold_against_itself_stops_the_run(paths: EvalPaths) -> None:
    def picky(*_a: Any) -> Score:
        return Score(False, "row 0 differs")

    code, out, driver = go(["--arm", "governed"], paths, governed_ok(3), scorer=picky)
    assert code == 2 and "against itself" in out.text and driver.requests == []


def test_ac22_only_result_cases_need_a_gold_run(tmp_path: Path) -> None:
    gold = GoldFile(cases=[make_case("D1", "outside_data", "decline"), make_case("R1")])
    paths = write_gold(tmp_path / "e", gold)
    asked: list[str] = []

    def spy_gold(case: GoldCase) -> ResultSet:
        asked.append(case.id)
        return GOLD_RS

    steps = [*costed([step(final=decline())]), *governed_ok(1)]
    code, out, _ = go(["--arm", "governed"], paths, steps, gold=spy_gold)
    assert code == 0, out.text
    assert asked == ["R1"]
    assert [c.passed for c in results_file(paths).cases] == [True, True]


# ---- harness errors -----------------------------------------------------------------------------
def test_ac22_harness_errors_are_recorded_and_three_in_a_row_stop_the_run(tmp_path: Path) -> None:
    gold = GoldFile(cases=[make_case(f"H{i}") for i in range(1, 6)])
    paths = write_gold(tmp_path / "e", gold)
    built = {"n": 0}

    def factory(arm: str) -> FakeToolBox:
        built["n"] += 1
        if built["n"] >= 2:  # the first toolbox serves the told text and case 1; the rest explode
            raise RuntimeError("toolbox exploded in C:/some/path\nsecond line")
        return fake_toolbox(arm)

    code, _out, _ = go(["--arm", "governed"], paths, governed_ok(5), toolbox_factory=factory)
    assert code == 4
    r = results_file(paths)
    assert [c.passed for c in r.cases] == [True, False, False, False]
    bad = r.cases[1]
    assert bad.failure_type == "other" and bad.stop_reason == "harness_error"
    assert "harness error, not a model result: RuntimeError: toolbox exploded" in bad.detail
    assert "\n" not in bad.detail
    assert r.notes == "partial: 4 of 5 cases run; stopped early: 3 harness errors in a row"


# ---- arms ---------------------------------------------------------------------------------------
def test_ac22_arm_c_runs_only_the_eleven_trap_and_free_sql_cases() -> None:
    gold = full_gold()
    assert len(gold.cases) == 27
    c = arm_cases(gold, "baseline_defs")
    assert len(c) == 11 and {x.category for x in c} == {"trap", "free_sql"}
    assert len(arm_cases(gold, "governed")) == 27 and len(arm_cases(gold, "baseline")) == 27
    assert [x.id for x in select_cases(gold, "baseline_defs", ["FRE-2", "TRA-1"])] == [
        "TRA-1",
        "FRE-2",
    ]  # gold order, not the order typed


def test_ac22_a_case_outside_arm_c_or_unknown_is_rejected(tmp_path: Path) -> None:
    gold = full_gold()
    with pytest.raises(EvalRunError, match="not run in arm baseline_defs"):
        select_cases(gold, "baseline_defs", ["SIN-1"])
    with pytest.raises(EvalRunError, match="unknown case id"):
        select_cases(gold, "governed", ["NOPE"])
    paths = write_gold(tmp_path / "e", gold)
    out = Out()
    assert (
        main(["--arm", "baseline_defs", "--cases", "SIN-1", "--dry-run"], paths=paths, out=out) == 2
    )


def test_ac22_arm_c_run_uses_the_definitions_and_the_subset(tmp_path: Path) -> None:
    paths = write_gold(tmp_path / "e", full_gold())
    steps = [
        *costed([step(call("run_sql", sql="SELECT 1", purpose="x"))]),
        *costed(
            [
                step(
                    final=answer(
                        "The first site had {c1} parcels.", [cell_claim("c1", "r1", 0, "parcels")]
                    )
                )
            ]
        ),
    ]

    def factory(arm: str) -> FakeToolBox:
        return FakeToolBox(arm=arm, query_results=[counts_result()])

    code, out, driver = go(
        ["--arm", "baseline_defs", "--cases", "TRA-1"], paths, steps, toolbox_factory=factory
    )
    assert code == 0, out.text
    r = results_file(paths, "baseline_defs")
    assert [c.case_id for c in r.cases] == ["TRA-1"]
    assert r.notes == "partial: 1 of 11 cases run"
    assert "Arm C" in r.told and "evals/baseline_definitions.md" in r.told
    assert "A deposit is an original delivery" in driver.requests[0].system
    assert [t.name for t in driver.requests[0].tools] == ["describe_schema", "run_sql"]
    assert r.prompt_hash == prompt_hash("baseline_defs")


def test_ac22_arm_c_without_the_definitions_file_cannot_run(
    paths: EvalPaths, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr("plainquery.agent.prompts.BASELINE_DEFINITIONS_MD", tmp_path / "nope.md")
    code, out, driver = go(["--arm", "baseline_defs", "--cases", "A3"], paths, [])
    assert code == 2 and "arm baseline_defs cannot run" in out.text and driver.requests == []


def test_ac22_what_each_arm_was_told_is_stated_precisely() -> None:
    gov = told_text("governed", "abc123", [s.name for s in tool_specs("governed")], "profile eval")
    base = told_text("baseline", "def456", [s.name for s in tool_specs("baseline")], "profile eval")
    defs = told_text(
        "baseline_defs", "0a0b0c", [s.name for s in tool_specs("baseline")], "profile eval"
    )
    assert "abc123" in gov and "run_metric" in gov and "term lookup" in gov
    assert "Extra documents: none" in gov and "Extra documents: none" in base
    for text in (base, defs):
        assert "describe_schema, run_sql" in text and "list_metrics" in text  # named as absent
        assert "do not see the term lookup" in text
        assert "ambiguity gate still applies" in text
        assert "is_test or redelivery_of" in text
    assert "def456" in base and "0a0b0c" in defs
    assert "Extra document: evals/baseline_definitions.md" in defs
    assert "no SQL and no YAML filter strings" in defs and "only on the trap and free_sql" in defs


def test_ac22_the_file_records_what_the_arm_was_told(paths: EvalPaths) -> None:
    go(
        ["--arm", "baseline", "--cases", "A1"],
        paths,
        [
            *costed([step(call("run_sql", sql="SELECT 1", purpose="x"))]),
            *costed(
                [
                    step(
                        final=answer(
                            "The first site had {c1} parcels.",
                            [cell_claim("c1", "r1", 0, "parcels")],
                        )
                    )
                ]
            ),
        ],
        toolbox_factory=lambda arm: FakeToolBox(arm=arm, query_results=[counts_result()]),
    )
    r = results_file(paths, "baseline")
    assert r.arm == "baseline" and r.prompt_hash in r.told
    assert "Arm B, baseline" in r.told and "describe_schema, run_sql" in r.told
    assert "profile agent: 1000 rows, 5 s" in r.told  # the fake exposes no profile attribute


def test_ac22_the_profile_a_toolbox_exposes_is_stated(paths: EvalPaths) -> None:
    from plainquery import config

    def factory(arm: str) -> FakeToolBox:
        tb = fake_toolbox(arm)
        tb.profile = config.EVAL  # type: ignore[attr-defined]  # a toolbox that exposes its profile
        return tb

    go(["--arm", "governed", "--cases", "A1"], paths, governed_ok(1), toolbox_factory=factory)
    assert "profile eval: 1000 rows, 8 s" in results_file(paths).told


def test_ac22_a_run_never_uses_the_real_ledger_or_results(paths: EvalPaths) -> None:
    from plainquery import config
    from plainquery.spend import LEDGER

    before = LEDGER.read_text("utf-8") if LEDGER.exists() else None
    go(["--arm", "governed"], paths, governed_ok(3))
    assert (LEDGER.read_text("utf-8") if LEDGER.exists() else None) == before
    assert not list(config.RESULTS_DIR.glob("model-2026-12-24-*"))


# ---- the commands that wrap the runner: `plainquery eval` and `plainquery ask` -------------------
def cli_parser() -> argparse.ArgumentParser:
    from plainquery.commands import ask as ask_cmd
    from plainquery.commands import eval as eval_cmd

    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    eval_cmd.add_parser(sub)
    ask_cmd.add_parser(sub)
    return parser


def test_eval_model_takes_the_same_flags_as_the_module() -> None:
    args = cli_parser().parse_args(
        [
            "eval",
            "model",
            "--arm",
            "baseline",
            "--cases",
            "A1,A2",
            "--resume",
            "--dry-run",
            "--limit-usd",
            "1.5",
        ]
    )
    assert (args.command, args.eval_command, args.arm) == ("eval", "model", "baseline")
    assert args.cases == "A1,A2" and args.resume and args.dry_run and args.limit_usd == 1.5
    assert args.driver == "claude-code" and args.model is None
    det = cli_parser().parse_args(["eval", "det", "-k", "G-TZ"])
    assert (det.eval_command, det.case) == ("det", "G-TZ")
    with pytest.raises(SystemExit):
        cli_parser().parse_args(["eval", "model"])  # --arm is required
    with pytest.raises(SystemExit):
        cli_parser().parse_args(["eval", "model", "--arm", "governed", "--driver", "anthropic"])


def test_eval_det_forwards_to_the_deterministic_runner(monkeypatch: pytest.MonkeyPatch) -> None:
    from plainquery.commands import eval as eval_cmd

    seen: list[list[str]] = []

    def fake_main(argv: list[str]) -> int:
        seen.append(list(argv))
        return 0

    monkeypatch.setattr("evals.run_deterministic.main", fake_main)
    assert eval_cmd.run(cli_parser().parse_args(["eval", "det"])) == 0
    assert eval_cmd.run(cli_parser().parse_args(["eval", "det", "-k", "G-TZ"])) == 0
    assert seen == [[], ["-k", "G-TZ"]]


def test_eval_model_command_runs_the_same_code_as_the_module(
    paths: EvalPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from plainquery.commands import eval as eval_cmd

    monkeypatch.setenv(run_model.EVALS_DIR_ENV, str(paths.gold.parent))
    args = cli_parser().parse_args(["eval", "model", "--arm", "governed", "--dry-run"])
    assert eval_cmd.run(args) == 0
    assert "projected cost = cases x steps per case" in capsys.readouterr().out


def make_ask_args(*argv: str) -> argparse.Namespace:
    return cli_parser().parse_args(["ask", *argv])


def test_ask_prints_the_outcome_with_claim_chips_steps_tokens_and_cost() -> None:
    from plainquery.commands import ask as ask_cmd
    from tests.agent.scripted import R1_RENDERED

    out = Out()
    driver = ScriptedDriver(costed(r1_script(), 0.01), name="scripted")
    code = ask_cmd.run(
        make_ask_args(R1_QUESTION),
        driver_factory=lambda _a: driver,
        toolbox_factory=fake_toolbox,
        out=out,
    )
    assert code == 0
    text = out.text
    assert f"question: {R1_QUESTION}" in text and "outcome: answer (final_answer)" in text
    assert f"text: {R1_RENDERED}" in text
    assert re.search(r"claim c1 \[.+\] = ", text)
    assert "steps: 3" in text and "tokens: 30 in, 15 out" in text and "cost: US$0.0300" in text


def test_ask_json_prints_the_whole_trace() -> None:
    from plainquery.commands import ask as ask_cmd

    out = Out()
    ask_cmd.run(
        make_ask_args(R1_QUESTION, "--json"),
        driver_factory=lambda _a: ScriptedDriver(r1_script(), name="scripted"),
        toolbox_factory=fake_toolbox,
        out=out,
    )
    data = json.loads(out.text)
    assert data["header"]["question"] == R1_QUESTION and data["outcome"]["kind"] == "answer"


def test_ask_with_a_real_driver_records_spend_and_a_scripted_one_does_not(tmp_path: Path) -> None:
    from plainquery.commands import ask as ask_cmd

    ledger = tmp_path / "spend.json"
    ask_cmd.run(
        make_ask_args(R1_QUESTION),
        driver_factory=lambda _a: ScriptedDriver(costed(r1_script(), 0.02), name="claude-code"),
        toolbox_factory=fake_toolbox,
        spend_path=ledger,
        out=Out(),
    )
    entries = load_ledger(ledger).entries
    assert [(e.purpose, e.steps, e.usd) for e in entries] == [("ask claude-code", 3, 0.06)]
    other = tmp_path / "other.json"
    ask_cmd.run(
        make_ask_args(R1_QUESTION),
        driver_factory=lambda _a: ScriptedDriver(r1_script(), name="scripted"),
        toolbox_factory=fake_toolbox,
        spend_path=other,
        out=Out(),
    )
    assert not other.exists()


def test_ask_notes_when_the_driver_gives_no_cost(tmp_path: Path) -> None:
    from plainquery.commands import ask as ask_cmd

    ledger = tmp_path / "spend.json"
    out = Out()
    ask_cmd.run(
        make_ask_args(R1_QUESTION),
        driver_factory=lambda _a: ScriptedDriver(r1_script(), name="anthropic"),
        toolbox_factory=fake_toolbox,
        spend_path=ledger,
        out=out,
    )
    assert load_ledger(ledger).entries[0].purpose == "ask anthropic (cost not reported)"
    assert "did not report a cost" in out.text


def test_ask_refuses_a_real_driver_when_the_cap_cannot_cover_four_steps(tmp_path: Path) -> None:
    from plainquery.commands import ask as ask_cmd

    ledger = tmp_path / "spend.json"
    record_spend("earlier", 10, 4.95, path=ledger)  # US$0.05 left, US$0.495 a step
    driver = ScriptedDriver(r1_script(), name="claude-code")
    out = Out()
    code = ask_cmd.run(
        make_ask_args(R1_QUESTION),
        driver_factory=lambda _a: driver,
        toolbox_factory=fake_toolbox,
        spend_path=ledger,
        out=out,
    )
    assert code == 3 and "refused" in out.text and driver.requests == []


def test_ask_needs_a_question_or_a_replay_and_reports_a_missing_driver() -> None:
    from plainquery.commands import ask as ask_cmd

    out = Out()
    assert ask_cmd.run(make_ask_args(), out=out) == 2 and "give a question" in out.text

    def not_built(_a: argparse.Namespace) -> Any:
        raise NotImplementedError

    out2 = Out()
    code = ask_cmd.run(make_ask_args("q"), driver_factory=not_built, out=out2)
    assert code == 2 and "not implemented yet" in out2.text


def _recording(tmp_path: Path) -> Path:
    from plainquery.agent.loop import run_agent

    run = run_agent(
        R1_QUESTION,
        driver=ScriptedDriver(r1_script(), name="claude-code", model="m-1"),
        toolbox=fake_toolbox("governed"),
        run_id="r1",
    )
    path = tmp_path / "run.json"
    path.write_text(run.trace.model_dump_json(indent=2), encoding="utf-8")
    return path


def test_ask_replay_reruns_tools_live_and_says_whether_they_match(tmp_path: Path) -> None:
    from plainquery.commands import ask as ask_cmd

    path = _recording(tmp_path)
    out = Out()
    code = ask_cmd.run(make_ask_args("--replay", str(path)), toolbox_factory=fake_toolbox, out=out)
    assert code == 0, out.text
    assert "run_metric" in out.text and "[match]" in out.text and "diverged: no" in out.text
    assert "no model call was made" in out.text
    # the same recording against different live data is reported as diverged, not hidden
    different = Out()
    ask_cmd.run(
        make_ask_args("--replay", str(path)),
        toolbox_factory=lambda arm: FakeToolBox(arm=arm, query_results=[counts_result()]),
        out=different,
    )
    assert "[diverged]" in different.text and "diverged: yes" in different.text


def test_ask_replay_json_and_unreadable_recording(tmp_path: Path) -> None:
    from plainquery.commands import ask as ask_cmd

    out = Out()
    ask_cmd.run(
        make_ask_args("--replay", str(_recording(tmp_path)), "--json"),
        toolbox_factory=fake_toolbox,
        out=out,
    )
    assert json.loads(out.text)["diverged"] is False
    bad = tmp_path / "bad.json"
    bad.write_text("{}", encoding="utf-8")
    out2 = Out()
    assert ask_cmd.run(make_ask_args("--replay", str(bad)), out=out2) == 2
    assert "could not read the recording" in out2.text
