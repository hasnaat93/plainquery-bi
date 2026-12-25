"""The model-in-the-loop eval, part 2 (AC22): the pre-registered case selection, the spend the runner
records, and the published result files in evals/results.

Part 1 tests the code with a scripted driver and temporary folders. Part 2 (the last section) reads
the real files that were produced by the real runs and checks them against the plan.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from evals import run_model
from evals.run_model import (
    EvalRunError,
    SelectionPlan,
    arm_cases,
    build_plan,
    pairs_that_fit,
    select_cases,
    stratified_selection,
)
from plainquery import config
from plainquery.agent.prompts import prompt_hash
from plainquery.eval_models import ArmResults, GoldFile
from plainquery.scrub import scan_text
from plainquery.spend import load_ledger, record_spend
from tests.evals.test_run_model import (
    Out,
    full_gold,
    go,
    governed_ok,
    make_case,
    results_file,
    write_gold,
)

SEED = "unit-test-seed"


# ---- selection ----------------------------------------------------------------------------------
def test_ac22_pairs_that_fit_uses_nine_steps_per_case_and_the_factor() -> None:
    # 9 steps x 0.02778 x 1.3 = 0.3250 per case
    assert pairs_that_fit(4.6388, 0.02778, 1.3, limit=27) == 14
    assert pairs_that_fit(4.6388, 0.02778, 2.0, limit=27) == 9
    assert pairs_that_fit(100.0, 0.02778, 1.3, limit=27) == 27  # never above the gold size
    assert pairs_that_fit(0.1, 0.02778, 1.3, limit=27) == 0
    assert pairs_that_fit(5.0, 0.0, 1.3, limit=27) == 27


def test_ac22_selection_is_stratified_with_at_least_one_case_per_category() -> None:
    gold = full_gold()
    chosen, order = stratified_selection(gold, 14, SEED)
    by_id = {c.id: c.category for c in gold.cases}
    counts: dict[str, int] = {}
    for cid in chosen:
        counts[by_id[cid]] = counts.get(by_id[cid], 0) + 1
    assert len(chosen) == 14 and len(set(chosen)) == 14
    assert set(counts) == set(by_id.values())  # every category present
    assert counts == {
        "single_metric": 4,
        "trend": 1,
        "trap": 4,
        "free_sql": 1,
        "ambiguous": 1,
        "outside_data": 1,
        "restricted": 1,
        "injection": 1,
    }
    assert sorted(order) == sorted(chosen)
    assert chosen == [c.id for c in gold.cases if c.id in set(chosen)]  # gold order


def test_ac22_selection_is_repeatable_and_depends_on_the_seed_only() -> None:
    gold = full_gold()
    assert stratified_selection(gold, 14, SEED) == stratified_selection(gold, 14, SEED)
    others = {tuple(stratified_selection(gold, 14, f"seed-{i}")[0]) for i in range(8)}
    assert len(others) > 1  # the seed matters


def test_ac22_selection_holds_for_every_n_from_the_category_count_to_the_gold_size() -> None:
    gold = full_gold()
    sizes: dict[str, int] = {}
    for c in gold.cases:
        sizes[c.category] = sizes.get(c.category, 0) + 1
    by_id = {c.id: c.category for c in gold.cases}
    previous: dict[str, int] = {}
    for n in range(8, 28):
        chosen, _ = stratified_selection(gold, n, SEED)
        assert len(chosen) == n
        counts: dict[str, int] = {}
        for cid in chosen:
            counts[by_id[cid]] = counts.get(by_id[cid], 0) + 1
        assert all(1 <= counts[c] <= sizes[c] for c in sizes)
        assert all(counts[c] >= previous.get(c, 0) - 1 for c in sizes)
        previous = counts
    assert stratified_selection(gold, 27, SEED)[0] == [c.id for c in gold.cases]


def test_ac22_selection_rejects_an_n_it_cannot_stratify() -> None:
    with pytest.raises(EvalRunError):
        stratified_selection(full_gold(), 7, SEED)
    with pytest.raises(EvalRunError):
        stratified_selection(full_gold(), 28, SEED)


def seeded_ledger(tmp_path: Path, usd: float = 0.3612, steps: int = 13) -> Path:
    path = tmp_path / "spend.json"
    record_spend("test", steps, usd, path=path)
    return path


def test_ac22_the_plan_takes_n_from_the_remaining_cap_and_records_the_arithmetic(
    tmp_path: Path,
) -> None:
    spend = seeded_ledger(tmp_path)
    plan = build_plan(full_gold(), seed=SEED, spend_path=spend, safety_factor=1.3, day="2026-12-25")
    assert plan.n == 14 and len(plan.cases) == 14 and len(plan.run_order) == 14
    b = plan.budget
    assert b["remaining_usd"] == pytest.approx(5.0 - 0.3612)
    assert b["cost_per_step_usd"] == pytest.approx(0.3612 / 13, abs=1e-5)
    assert b["largest_n_for_a_and_b"] == 14 and b["safety_factor"] == 1.3
    assert float(b["projected_a_and_b_usd"]) <= float(b["remaining_usd"])
    # one more case would not fit
    nine = 9 * float(b["cost_per_step_usd"]) * 1.3
    assert 15 * nine > float(b["remaining_usd"])
    assert set(plan.arm_c_cases) <= set(plan.cases)
    assert plan.prompt_hashes == {a: prompt_hash(a) for a in run_model.ARMS}
    assert "cut whole" in plan.arm_c_rule


def test_ac22_a_plan_is_never_rewritten(tmp_path: Path) -> None:
    plan = build_plan(
        full_gold(), seed=SEED, spend_path=seeded_ledger(tmp_path), safety_factor=1.3, day="d"
    )
    target = tmp_path / "selection.json"
    run_model.write_plan(target, plan)
    assert run_model.load_plan(target) == plan
    with pytest.raises(EvalRunError, match="never rewritten"):
        run_model.write_plan(target, plan)


def test_ac22_write_plan_command_writes_the_file_and_calls_no_model(tmp_path: Path) -> None:
    paths = write_gold(tmp_path / "evals", full_gold())
    record_spend("test", 13, 0.3612, path=paths.spend)
    target = tmp_path / "selection.json"
    out = Out()
    code = run_model.main(
        ["--arm", "governed", "--write-plan", str(target), "--safety-factor", "1.3"],
        paths=paths,
        out=out,
    )
    assert code == 0, out.text
    plan = run_model.load_plan(target)
    assert plan.n == 14 and plan.seed == "plainquery-eval-2026-12-25"
    assert len(load_ledger(paths.spend).entries) == 1  # nothing was spent


# ---- running only the planned cases -------------------------------------------------------------
def plan_for(gold: GoldFile, ids: list[str]) -> SelectionPlan:
    return SelectionPlan(
        date="2026-12-25",
        seed="s",
        rule="r",
        gold_cases=len(gold.cases),
        n=len(ids),
        cases=ids,
        run_order=ids,
        per_category={},
        budget={},
        arm_c_rule="r",
        arm_c_cases=[],
        prompt_hashes={},
    )


def test_ac22_a_plan_limits_every_arm_to_its_cases_and_arm_c_to_trap_and_free_sql() -> None:
    gold = full_gold()
    ids = ["SIN-1", "SIN-2", "TRA-1", "TRA-2", "FRE-1", "AMB-1"]
    plan = plan_for(gold, ids)
    assert [c.id for c in arm_cases(gold, "governed", plan)] == ids
    assert [c.id for c in arm_cases(gold, "baseline", plan)] == ids
    assert [c.id for c in arm_cases(gold, "baseline_defs", plan)] == ["TRA-1", "TRA-2", "FRE-1"]
    with pytest.raises(EvalRunError, match="not in the selection plan"):
        select_cases(gold, "governed", ["SIN-3"], plan)
    with pytest.raises(EvalRunError, match="unknown case ids"):
        arm_cases(gold, "governed", plan_for(gold, ["NOPE-1"]))


def test_ac22_a_planned_run_in_two_blocks_completes_the_file_and_runs_each_case_once(
    tmp_path: Path,
) -> None:
    gold = GoldFile(cases=[make_case(f"C{i}") for i in range(1, 6)])
    paths = write_gold(tmp_path / "evals", gold)
    plan_file = tmp_path / "plan.json"
    plan_file.write_text(
        plan_for(gold, ["C1", "C2", "C4", "C5"]).model_dump_json(indent=2), encoding="utf-8"
    )
    flags = ["--arm", "governed", "--plan", str(plan_file)]
    code, out, _ = go([*flags, "--cases", "C4,C1"], paths, governed_ok(2))
    assert code == 0, out.text
    assert results_file(paths).notes == "partial: 2 of 4 cases run"
    code, out, driver = go([*flags, "--cases", "C2,C5", "--resume"], paths, governed_ok(2))
    assert code == 0, out.text
    r = results_file(paths)
    assert [c.case_id for c in r.cases] == ["C1", "C2", "C4", "C5"]  # C3 is not in the plan
    assert r.notes == "complete: 4 of 4 cases run"
    assert len(driver.requests) == 6
    # a plan never lets one run pick up a case it does not name
    code, out, _ = go([*flags, "--cases", "C3", "--resume"], paths, [])
    assert code == 2 and "not in the selection plan" in out.text


# ---- spend --------------------------------------------------------------------------------------
class BilledDriver:
    """Wraps the scripted driver and bills more than the traces show, as the claude-code driver
    does for calls that failed after they were charged (it keeps its own running total)."""

    def __init__(self, inner: Any, extra_per_case: float) -> None:
        self._inner = inner
        self.total_cost_usd = 0.0
        self._extra = extra_per_case
        self._cases_seen = 0
        self.name = inner.name
        self.model = inner.model
        self._steps_in_case = 0

    def next_step(self, request: Any) -> Any:
        response = self._inner.next_step(request)
        self.total_cost_usd += float(response.usage.cost_usd or 0.0)
        self._steps_in_case += 1
        if self._steps_in_case == 3:  # the last step of a 3-step case carries an unseen retry
            self.total_cost_usd += self._extra
            self._steps_in_case = 0
        return response

    def __getattr__(self, item: str) -> Any:
        return getattr(self._inner, item)


def test_ac22_spend_includes_billed_calls_the_trace_does_not_show(tmp_path: Path) -> None:
    from tests.agent.scripted import ScriptedDriver
    from tests.evals.test_run_model import (
        always_pass,
        fake_toolbox,
        gold_fn,
    )

    gold = GoldFile(cases=[make_case("A1"), make_case("A2")])
    paths = write_gold(tmp_path / "evals", gold)
    inner = ScriptedDriver(governed_ok(2, cost=0.01), name="claude-code", model="test-model")
    driver = BilledDriver(inner, extra_per_case=0.02)
    out = Out()
    code = run_model.main(
        ["--arm", "governed"],
        paths=paths,
        driver_factory=lambda: driver,  # test double
        toolbox_factory=fake_toolbox,
        scorer=always_pass,
        gold_fn=gold_fn,
        today="2026-12-25",
        out=out,
    )
    assert code == 0, out.text
    r = results_file(paths, day="2026-12-25")
    assert [c.cost_usd for c in r.cases] == [pytest.approx(0.05), pytest.approx(0.05)]
    entries = load_ledger(paths.spend).entries
    assert [e.usd for e in entries] == [0.05, 0.05]  # the ledger holds the larger, real figure
    assert r.cost_usd == pytest.approx(0.10)


def test_ac22_a_driver_without_a_running_total_keeps_the_trace_cost(tmp_path: Path) -> None:
    paths = write_gold(tmp_path / "evals", GoldFile(cases=[make_case("A1")]))
    code, out, _ = go(["--arm", "governed"], paths, governed_ok(1, cost=0.01))
    assert code == 0, out.text
    assert load_ledger(paths.spend).entries[0].usd == pytest.approx(0.03)


# ---- the secondary reading (extra columns tolerated) --------------------------------------------
def tolerant_case(**extra: Any) -> Any:
    from plainquery.eval_models import GoldCase

    return GoldCase.model_validate(
        {
            "id": "T",
            "category": "single_metric",
            "question": "q",
            "reference_sql": "SELECT site_type, count(*) AS n FROM sites GROUP BY site_type",
            **extra,
        }
    )


def failed_row(
    sql: list[str], detail: str = "scored result r1: gold has 2 columns, result has 3"
) -> Any:
    from plainquery.eval_models import CaseResult

    return CaseResult(
        case_id="T",
        category="single_metric",
        passed=False,
        failure_type="wrong_result",
        outcome_kind="answer",
        stop_reason="answered",
        sql_executed=sql,
        detail=detail,
    )


def test_ac22_a_wider_table_with_the_right_values_passes_the_secondary_reading(
    tiny_db_path: Path, tmp_path: Path
) -> None:
    from evals.case_scoring import compute_gold, rescore_extra_columns
    from plainquery.engine import Database
    from tests.engine.helpers import copy_db

    db = Database(copy_db(tiny_db_path, tmp_path))
    try:
        case = tolerant_case()
        gold = compute_gold(case, db=db)
        wider = (
            "SELECT site_type, count(*) AS n, count(*) * 2 AS twice FROM sites GROUP BY site_type"
        )
        wrong = "SELECT site_type, count(*) + 1 AS n, 0 AS z FROM sites GROUP BY site_type"
        ok = rescore_extra_columns(case, failed_row([wider]), gold, db=db)
        bad = rescore_extra_columns(case, failed_row([wrong]), gold, db=db)
        second = rescore_extra_columns(
            case, failed_row(["SELECT 1 AS x", wider], "scored result r2: x"), gold, db=db
        )
    finally:
        db.close()
    assert ok.passed is True
    assert bad.passed is False and "gold column 2" in bad.reason  # wrong values stay wrong
    assert second.passed is True  # r2 is the second query of the row


def test_ac22_the_secondary_reading_only_touches_wrong_results() -> None:
    from evals.case_scoring import rescore_extra_columns
    from plainquery.engine import ColumnInfo, ResultSet

    gold = ResultSet(
        columns=[ColumnInfo(name="x", type="BIGINT")], rows=[[1]], row_count=1, truncated=False
    )
    case = tolerant_case()
    row = failed_row([])
    assert rescore_extra_columns(case, row, gold).passed is None  # no query in the row
    assert (
        rescore_extra_columns(case, row.model_copy(update={"detail": "no id"}), gold).passed is None
    )
    clarify = row.model_copy(update={"failure_type": "false_clarify"})
    assert rescore_extra_columns(case, clarify, gold).passed is None
    assert rescore_extra_columns(case, row.model_copy(update={"passed": True}), gold).passed is True


# ---- the published files ------------------------------------------------------------------------
RESULTS = config.RESULTS_DIR
BANNED_WORDS = re.compile(r"\b(wins?|won|beats?|beaten|outperform\w*|prove[sd]?|proof)\b", re.I)


def arm_files() -> dict[str, tuple[Path, ArmResults]]:
    found: dict[str, tuple[Path, ArmResults]] = {}
    for p in sorted(RESULTS.glob("model-*.json")):
        r = ArmResults.model_validate_json(p.read_text(encoding="utf-8"))
        assert r.arm not in found, f"two result files for arm {r.arm}"
        assert p.name == f"model-{r.date}-{r.arm}.json"
        found[r.arm] = (p, r)
    return found


def the_plan() -> SelectionPlan:
    return run_model.load_plan(RESULTS / "selection.json")


def readme_text() -> str:
    path = RESULTS / "README.md"
    assert path.is_file(), "evals/results/README.md is missing"
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def test_ac22_the_selection_plan_is_the_seeded_stratified_choice_and_fits_the_budget() -> None:
    plan = the_plan()
    gold = run_model.load_gold(config.GOLD_YAML)
    chosen, order = stratified_selection(gold, plan.n, plan.seed)
    assert (plan.cases, plan.run_order) == (chosen, order)
    assert plan.n == len(plan.cases) == plan.budget["largest_n_for_a_and_b"]
    assert float(plan.budget["projected_a_and_b_usd"]) <= float(plan.budget["remaining_usd"])
    assert plan.budget["safety_factor"] == 1.3
    by_id = {c.id: c.category for c in gold.cases}
    assert plan.arm_c_cases == [c for c in plan.cases if by_id[c] in run_model.ARM_C_CATEGORIES]
    assert set(plan.per_category) == set(by_id.values())


def test_ac22_the_prompts_are_the_ones_the_plan_was_written_with() -> None:
    assert the_plan().prompt_hashes == {a: prompt_hash(a) for a in run_model.ARMS}
    assert the_plan().prompt_hashes["governed"] == "7b9e703c7bddc69e"


def test_ac22_arms_a_and_b_have_one_row_for_each_planned_case_and_the_same_cases() -> None:
    plan = the_plan()
    files = arm_files()
    for arm in ("governed", "baseline"):
        assert arm in files, f"arm {arm} has no result file"
        ids = [c.case_id for c in files[arm][1].cases]
        assert ids == plan.cases, f"arm {arm} rows differ from the plan"
    assert [c.case_id for c in files["governed"][1].cases] == [
        c.case_id for c in files["baseline"][1].cases
    ]


def test_ac22_arm_c_has_the_planned_rows_or_its_cut_is_documented() -> None:
    plan = the_plan()
    files = arm_files()
    if "baseline_defs" in files:
        assert [c.case_id for c in files["baseline_defs"][1].cases] == plan.arm_c_cases
    else:
        text = readme_text()
        assert "Arm C was not run" in text
        assert "US$" in text.split("Arm C was not run", 1)[1][:600]  # the budget numbers follow


def test_ac22_every_result_file_carries_its_provenance() -> None:
    files = arm_files()
    assert files, "no model result files"
    for arm, (path, r) in files.items():
        assert r.driver == "claude-code", path.name
        assert r.model and re.fullmatch(r"\d{4}-\d{2}-\d{2}", r.date)
        assert r.prompt_hash == prompt_hash(arm), f"{path.name}: the prompt changed since the run"
        assert r.n_per_case == 1
        assert r.notes.startswith("complete"), path.name
        assert r.told.startswith({"governed": "Arm A", "baseline": "Arm B"}.get(arm, "Arm C"))
        assert r.cost_usd == pytest.approx(sum(c.cost_usd for c in r.cases), abs=1e-4)
        for c in r.cases:
            assert (c.failure_type is None) == c.passed
            assert c.stop_reason != "harness_error", f"{c.case_id} is a harness error, not a result"


def test_ac22_the_results_contain_no_private_text() -> None:
    paths = [*RESULTS.glob("model-*.json"), RESULTS / "selection.json", RESULTS / "README.md"]
    assert len(paths) >= 3
    for path in paths:
        findings = scan_text(path.read_text(encoding="utf-8"))
        assert findings == [], f"{path.name}: {findings[:3]}"


def test_ac22_the_spend_ledger_is_within_the_cap_and_covers_every_scored_case() -> None:
    ledger = load_ledger(RESULTS / "spend.json")
    assert ledger.cap_usd == config.SPEND_CAP_USD == 5.0
    assert ledger.total() <= ledger.cap_usd
    entries = [(e.purpose, e.usd) for e in ledger.entries]
    for arm, (_, r) in arm_files().items():
        for c in r.cases:
            matching = [
                usd for purpose, usd in entries if purpose.startswith(f"eval {arm} {c.case_id}")
            ]
            assert len(matching) == 1, f"{arm} {c.case_id}: {len(matching)} ledger entries"
            assert matching[0] == pytest.approx(c.cost_usd, abs=1e-4)


def test_ac22_the_readme_states_what_each_arm_was_told_and_the_counts() -> None:
    text = readme_text()
    plan = the_plan()
    for arm, (_, r) in arm_files().items():
        assert r.told in text, f"README does not quote the told text of arm {arm}"
        passed = sum(1 for c in r.cases if c.passed)
        assert f"{passed} of {len(r.cases)}" in text, f"README misses the count for arm {arm}"
        assert r.prompt_hash in text and r.model in text
    assert plan.seed in text and f"n = {plan.n}" in text.replace("n=", "n = ")
    for c in plan.cases:
        assert c in text, f"README does not list case {c}"
    assert "false clarif" in text.lower() and "false decline" in text.lower()
    assert "noise" in text.lower()


def test_ac22_the_readme_describes_and_does_not_claim_a_winner() -> None:
    assert BANNED_WORDS.findall(readme_text()) == []


def test_ac22_the_failed_cases_in_the_readme_match_the_files() -> None:
    text = readme_text()
    for arm, (_, r) in arm_files().items():
        for c in r.cases:
            if not c.passed:
                row = f"| {c.case_id} | {c.failure_type} |"
                assert row in text, f"README does not list failed case {c.case_id} of arm {arm}"


def test_ac22_the_secondary_file_agrees_with_the_primary_rows_and_is_labelled() -> None:
    path = RESULTS / run_model.SECONDARY_NAME
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["note"].startswith("Secondary reading, not the published score")
    files = arm_files()
    assert set(data["arms"]) == set(files)
    for arm, (_, r) in files.items():
        info = data["arms"][arm]
        assert info["primary_passed"] == sum(1 for c in r.cases if c.passed)
        assert info["total"] == len(r.cases)
        by_id = {x["case_id"]: x for x in info["rows"]}
        for c in r.cases:
            row = by_id[c.case_id]
            assert row["primary_passed"] is c.passed
            if c.passed:
                assert row["extra_columns_tolerated_passed"] is True
        assert info["extra_columns_tolerated_passed"] >= info["primary_passed"]
        text = readme_text()
        assert f"{info['extra_columns_tolerated_passed']} of {info['total']}" in text


def test_ac22_arm_a_scenario_answer_holds_the_gold_values_in_its_two_queries() -> None:
    """The one case arm A fails on the one-result rule: the two stored queries, run again, together
    hold exactly the gold (quarter, site type, rate) values."""
    from evals.case_scoring import compute_gold
    from plainquery.config import EVAL, db_path
    from plainquery.engine import execute_guarded

    if not db_path().is_file():
        pytest.skip("the hosted database file is not built")
    gold_file = run_model.load_gold(config.GOLD_YAML)
    case = next(c for c in gold_file.cases if c.id == "G-SCENARIO-PICKUP-Q3-Q2")
    row = next(c for c in arm_files()["governed"][1].cases if c.case_id == case.id)
    assert not row.passed and len(row.sql_executed) == 2
    gold = {(r[1], round(float(r[2]), 9)) for r in compute_gold(case).rows}  # type: ignore[arg-type]  # JSON cell
    got: set[tuple[Any, float]] = set()
    for sql in row.sql_executed:
        for site_type, rate in execute_guarded(sql, EVAL).result.rows:
            got.add((site_type, round(float(rate), 9)))  # type: ignore[arg-type]  # JSON cell
    assert got == gold


def test_ac24_the_site_summary_files_are_current() -> None:
    """data/evals_summary.json and public/evals.json equal what `readme-facts --site` writes now."""
    from plainquery.readme_facts import FactsPaths, build_summary, summary_json

    paths = FactsPaths.default()
    expected = summary_json(build_summary(paths))
    for target in (paths.summary_json, paths.public_json):
        assert target.read_text(encoding="utf-8").replace("\r\n", "\n") == expected, target.name


def test_every_spend_entry_says_what_it_paid_for() -> None:
    ledger = json.loads((RESULTS / "spend.json").read_text(encoding="utf-8"))
    entries = ledger if isinstance(ledger, list) else ledger["entries"]
    known = re.compile(
        r"(eval (governed|baseline) [A-Z0-9-]+|record r\d run \d|ask claude-code|drivers smoke|schema probe, .+)"
    )
    for entry in entries:
        assert known.fullmatch(entry["purpose"]), entry["purpose"]
