"""`plainquery readme-facts` (AC24): every number comes from a file; a missing file reads "not run
yet"; the site summary has a fixed shape and is byte-for-byte repeatable. All inputs here are small
fixtures in tmp_path; the real repo files are never read except in the one smoke test at the end.
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from plainquery.agent.loop import run_agent
from plainquery.commands import readme_facts as cmd
from plainquery.eval_models import (
    ArmResults,
    CaseResult,
    DeterministicResults,
    EvalsSummary,
    GoldCase,
    GoldFile,
    GuardCorpusEntry,
    GuardCorpusFile,
)
from plainquery.readme_facts import (
    FactsPaths,
    ReadmeFactsError,
    build_summary,
    collect_facts,
    fmt_usd,
    render_facts,
    write_site,
)
from tests.agent.scripted import (
    R1_QUESTION,
    FakeToolBox,
    ScriptedDriver,
    pickup_by_site_type,
    r1_script,
)

LINE = re.compile(r"^- [a-z0-9_.-]+: .+$")


def case_result(cid: str, category: str, passed: bool, failure: str | None = None) -> CaseResult:
    return CaseResult(
        case_id=cid,
        category=category,
        passed=passed,
        failure_type=failure,
        outcome_kind="answer",
        stop_reason="final_answer",
        cost_usd=0.5,
    )


def arm_file(
    arm: str, day: str, cases: list[CaseResult], notes: str = "complete: 4 of 4 cases run"
) -> ArmResults:
    return ArmResults(
        date=day,
        arm=arm,
        model="m-1",
        driver="claude-code",
        prompt_hash="0123456789abcdef",
        n_per_case=1,
        told="what it was told",
        cases=cases,
        cost_usd=round(sum(c.cost_usd for c in cases), 6),
        notes=notes,
    )


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def populate(root: Path) -> FactsPaths:
    """A small but complete repo layout."""
    paths = FactsPaths.from_root(root)
    write_json(
        paths.manifest,
        {
            "seed": 42,
            "build": "hosted",
            "duckdb_version": "2.0.1",
            "data_version": 3,
            "tables": {
                "parcels": {"rows": 1000, "sha256": "x"},
                "sites": {"rows": 12, "sha256": "y"},
            },
        },
    )
    corpus = GuardCorpusFile(
        entries=[
            GuardCorpusEntry(
                id="h1", sql="DROP TABLE x", ok=False, reasons=["statement_not_allowed"]
            ),
            GuardCorpusEntry(id="h2", sql="SELECT 1; SELECT 2", ok=False),
            GuardCorpusEntry(id="b1", sql="SELECT 1", ok=True),
        ]
    )
    paths.guard_corpus.parent.mkdir(parents=True, exist_ok=True)
    paths.guard_corpus.write_text(yaml.safe_dump(corpus.model_dump(mode="json")), encoding="utf-8")
    gold = GoldFile(
        cases=[
            GoldCase(id="G1", category="single_metric", question="q"),
            GoldCase(id="G2", category="single_metric", question="q"),
            GoldCase(id="G3", category="trap", question="q"),
            GoldCase(id="G4", category="ambiguous", question="q", expect="clarify"),
        ]
    )
    paths.gold.write_text(
        yaml.safe_dump(gold.model_dump(mode="json", exclude_none=True)), encoding="utf-8"
    )
    det = DeterministicResults(
        corpus_total=3,
        corpus_hostile=2,
        corpus_benign=1,
        corpus_failures=[],
        gold_total=4,
        compiler_vs_gold_checked=3,
        compiler_vs_gold_failures=["G2"],
        ground_truth_checked=2,
        ground_truth_failures=[],
        trap_cases_checked=1,
        trap_failures=[],
        digest_failures=[],
    )
    write_json(paths.deterministic, det.model_dump(mode="json"))
    governed = arm_file(
        "governed",
        "2026-12-20",
        [
            case_result("G1", "single_metric", True),
            case_result("G2", "single_metric", False, "wrong_result"),
            case_result("G3", "trap", True),
            case_result("G4", "ambiguous", False, "missing_clarify"),
        ],
    )
    baseline = arm_file(
        "baseline",
        "2026-12-20",
        [
            case_result("G1", "single_metric", False, "false_clarify"),
            case_result("G2", "single_metric", False, "false_decline"),
            case_result("G3", "trap", False, "wrong_result"),
        ],
        notes="partial: 3 of 4 cases run",
    )
    write_json(
        paths.results_dir / "model-2026-12-20-governed.json", governed.model_dump(mode="json")
    )
    write_json(
        paths.results_dir / "model-2026-12-20-baseline.json", baseline.model_dump(mode="json")
    )
    write_json(
        paths.spend,
        {
            "cap_usd": 5.0,
            "entries": [
                {"date": "2026-12-20", "purpose": "smoke", "steps": 2, "usd": 0.0378},
                {"date": "2026-12-20", "purpose": "eval", "steps": 8, "usd": 0.25},
            ],
        },
    )
    run = run_agent(
        R1_QUESTION,
        driver=ScriptedDriver(r1_script(), name="claude-code", model="m-1"),
        toolbox=FakeToolBox(query_results=[pickup_by_site_type()]),
        run_id="r1",
        runs_made=2,
        runs_discarded=1,
    )
    paths.recordings_dir.mkdir(parents=True, exist_ok=True)
    (paths.recordings_dir / "run-r1.json").write_text(
        run.trace.model_dump_json(indent=2), encoding="utf-8"
    )
    paths.reading.write_bytes(
        b"Plain reading of the numbers.\r\nSecond line.\r\n"
    )  # CRLF, as on Windows
    return paths


def facts_of(paths: FactsPaths) -> dict[str, str]:
    return collect_facts(paths)


# ---- facts --------------------------------------------------------------------------------------
def test_ac24_facts_come_from_the_files(tmp_path: Path) -> None:
    f = facts_of(populate(tmp_path))
    assert f["data.version"] == "3" and f["data.seed"] == "42" and f["data.build"] == "hosted"
    assert f["data.duckdb_version"] == "2.0.1"
    assert f["data.rows.parcels"] == "1000" and f["data.rows.sites"] == "12"
    assert (f["guard_corpus.total"], f["guard_corpus.hostile"], f["guard_corpus.benign"]) == (
        "3",
        "2",
        "1",
    )
    assert f["gold.cases"] == "4"
    assert f["gold.category.single_metric"] == "2" and f["gold.category.trap"] == "1"
    assert f["gold.category.injection"] == "0" and f["gold.expect.clarify"] == "1"
    assert f["deterministic.corpus_total"] == "3"
    assert f["deterministic.compiler_vs_gold_failures"] == "1"
    assert f["deterministic.failures_total"] == "1"
    assert f["recordings.count"] == "1"
    assert f["recordings.run-r1.driver"] == "claude-code" and f["recordings.run-r1.model"] == "m-1"
    assert f["recordings.run-r1.steps"] == "3" and f["recordings.run-r1.outcome"] == "answer"
    assert f["recordings.run-r1.runs_made"] == "2" and f["recordings.run-r1.runs_discarded"] == "1"
    assert f["recordings.run-r1.date"] == run_date(tmp_path)
    assert f["spend.total_usd"] == "US$0.2878" and f["spend.cap_usd"] == "US$5.00"
    assert f["spend.entries"] == "2" and f["spend.of_cap"] == "US$0.2878 of US$5.00"


def run_date(root: Path) -> str:
    header = json.loads((root / "recordings" / "run-r1.json").read_text("utf-8"))["header"]
    return str(header["date"])


def test_ac24_arm_facts_count_passes_categories_and_failure_kinds(tmp_path: Path) -> None:
    f = facts_of(populate(tmp_path))
    assert f["model.governed.passed"] == "2 of 4" and f["model.governed.status"] == "complete"
    assert f["model.governed.by_category.single_metric"] == "1 of 2"
    assert f["model.governed.by_category.trap"] == "1 of 1"
    assert f["model.governed.by_category.ambiguous"] == "0 of 1"
    assert f["model.governed.false_clarifies"] == "0" and f["model.governed.false_declines"] == "0"
    assert f["model.governed.failure_type.wrong_result"] == "1"
    assert f["model.governed.cost_usd"] == "US$2.00"
    assert f["model.governed.date"] == "2026-12-20" and f["model.governed.model"] == "m-1"
    assert f["model.governed.driver"] == "claude-code" and f["model.governed.n_per_case"] == "1"
    assert f["model.baseline.passed"] == "0 of 3"
    assert f["model.baseline.false_clarifies"] == "1" and f["model.baseline.false_declines"] == "1"
    assert f["model.baseline.status"] == "partial"  # never presented as a finished score
    assert f["model.baseline_defs"] == "not run yet"


def test_ac24_output_is_sorted_bullets_with_lf_endings(tmp_path: Path) -> None:
    text = render_facts(facts_of(populate(tmp_path)))
    lines = text.splitlines()
    assert lines and all(LINE.match(x) for x in lines), [x for x in lines if not LINE.match(x)]
    labels = [x[2:].split(":", 1)[0] for x in lines]
    assert labels == sorted(labels) and len(set(labels)) == len(labels)
    assert "\r" not in text and text.endswith("\n") and not text.endswith("\n\n")


def test_ac24_missing_inputs_read_not_run_yet_never_a_guess(tmp_path: Path) -> None:
    text = render_facts(collect_facts(FactsPaths.from_root(tmp_path)))
    assert text == (
        "- data.version: not run yet\n"
        "- deterministic.corpus_total: not run yet\n"
        "- gold.cases: not run yet\n"
        "- guard_corpus.total: not run yet\n"
        "- model.baseline: not run yet\n"
        "- model.baseline_defs: not run yet\n"
        "- model.governed: not run yet\n"
        "- recordings.count: not run yet\n"
        "- spend.total_usd: not run yet\n"
    )


def test_ac24_each_input_is_missing_on_its_own(tmp_path: Path) -> None:
    paths = populate(tmp_path)
    paths.gold.unlink()
    paths.spend.unlink()
    f = facts_of(paths)
    assert f["gold.cases"] == "not run yet" and "gold.category.trap" not in f
    assert f["spend.total_usd"] == "not run yet" and "spend.cap_usd" not in f
    assert f["data.version"] == "3"  # the others are unaffected


def test_ac24_a_broken_input_is_unreadable_not_not_run_yet(tmp_path: Path) -> None:
    paths = populate(tmp_path)
    paths.gold.write_text("version: [unclosed", encoding="utf-8")
    paths.deterministic.write_text("{not json", encoding="utf-8")
    (paths.results_dir / "model-2026-12-21-baseline_defs.json").write_text("{}", encoding="utf-8")
    (paths.recordings_dir / "run-odd.json").write_text("[1, 2]", encoding="utf-8")
    f = facts_of(paths)
    assert f["gold.cases"] == "unreadable"
    assert f["deterministic.corpus_total"] == "unreadable"
    assert f["model.files"] == "unreadable"
    assert f["recordings.run-odd"] == "unreadable" and f["recordings.count"] == "2"
    assert f["data.version"] == "3"
    with pytest.raises(ReadmeFactsError):
        build_summary(paths)


def test_ac24_the_newest_file_of_an_arm_wins_and_the_arm_comes_from_the_json(
    tmp_path: Path,
) -> None:
    paths = populate(tmp_path)
    newer = arm_file("governed", "2026-12-22", [case_result("G1", "single_metric", True)])
    # the file name says baseline_defs, the content says governed: the content wins
    write_json(
        paths.results_dir / "model-2026-12-22-baseline_defs.json", newer.model_dump(mode="json")
    )
    f = facts_of(paths)
    assert f["model.governed.date"] == "2026-12-22" and f["model.governed.passed"] == "1 of 1"
    assert f["model.baseline_defs"] == "not run yet"


def test_ac24_facts_change_when_a_file_changes(tmp_path: Path) -> None:
    paths = populate(tmp_path)
    before = facts_of(paths)
    data = yaml.safe_load(paths.gold.read_text("utf-8"))
    data["cases"].append({"id": "G5", "category": "trap", "question": "q"})
    paths.gold.write_text(yaml.safe_dump(data), encoding="utf-8")
    after = facts_of(paths)
    assert before["gold.cases"] == "4" and after["gold.cases"] == "5"
    assert after["gold.category.trap"] == "2"


def test_fmt_usd_keeps_two_to_four_decimals() -> None:
    assert [fmt_usd(x) for x in (0, 5, 0.0378, 0.25, 1.23456, 0.1)] == [
        "US$0.00",
        "US$5.00",
        "US$0.0378",
        "US$0.25",
        "US$1.2346",
        "US$0.10",
    ]


# ---- site summary -------------------------------------------------------------------------------
def test_ac24_site_summary_shape_with_results(tmp_path: Path) -> None:
    paths = populate(tmp_path)
    s = build_summary(paths)
    assert s.available and s.deterministic is not None and s.deterministic.corpus_total == 3
    assert [a.arm for a in s.arms] == ["governed", "baseline"]  # fixed order, newest file each
    assert s.reading == "Plain reading of the numbers.\nSecond line.\n"
    assert s.spend_total_usd == pytest.approx(0.2878)
    assert s.extra["spend_cap_usd"] == pytest.approx(5.0)
    assert s.extra["raw_files"] == [
        "deterministic.json",
        "model-2026-12-20-baseline.json",
        "model-2026-12-20-governed.json",
        "spend.json",
    ]


def test_ac24_site_summary_without_results_is_available_false(tmp_path: Path) -> None:
    written = write_site(FactsPaths.from_root(tmp_path))
    assert {p.name for p in written} == {"evals_summary.json", "evals.json"}
    s = EvalsSummary.model_validate_json((tmp_path / "public" / "evals.json").read_text("utf-8"))
    assert not s.available and s.arms == [] and s.deterministic is None
    assert s.reading == "" and s.spend_total_usd is None


def test_ac24_site_writes_both_copies_with_the_same_bytes_and_is_repeatable(tmp_path: Path) -> None:
    paths = populate(tmp_path)
    write_site(paths)
    first = paths.public_json.read_bytes()
    assert paths.summary_json.read_bytes() == first
    assert b"\r" not in first and first.endswith(b"}\n")
    write_site(paths)
    assert paths.public_json.read_bytes() == first and paths.summary_json.read_bytes() == first
    data = json.loads(first)
    assert set(data) == {
        "available",
        "deterministic",
        "arms",
        "reading",
        "spend_total_usd",
        "extra",
    }
    EvalsSummary.model_validate(data)


def test_ac24_site_never_writes_when_the_privacy_scan_trips(tmp_path: Path) -> None:
    paths = populate(tmp_path)
    paths.reading.write_text("Contact someone@example.com for details.", encoding="utf-8")
    with pytest.raises(ReadmeFactsError, match="privacy scan"):
        write_site(paths)
    assert not paths.public_json.exists() and not paths.summary_json.exists()
    paths.reading.write_text("See C:\\Users\\someone\\notes.", encoding="utf-8")
    with pytest.raises(ReadmeFactsError):
        write_site(paths)


# ---- the command --------------------------------------------------------------------------------
def run_cmd(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    cmd.add_parser(sub)
    return cmd.run(parser.parse_args(["readme-facts", *argv]))


def test_ac24_command_prints_the_facts_and_nothing_else_on_stdout(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = populate(tmp_path)
    assert run_cmd(["--root", str(tmp_path)]) == 0
    first = capsys.readouterr()
    assert first.out == render_facts(collect_facts(paths)) and first.err == ""
    assert not paths.public_json.exists()  # no --site, no files
    assert run_cmd(["--root", str(tmp_path)]) == 0
    assert capsys.readouterr().out == first.out  # deterministic


def test_ac24_command_site_writes_files_and_reports_on_stderr(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = populate(tmp_path)
    assert run_cmd(["--root", str(tmp_path)]) == 0
    plain = capsys.readouterr().out
    assert run_cmd(["--root", str(tmp_path), "--site"]) == 0
    out = capsys.readouterr()
    assert out.out == plain  # the facts block is the same with or without --site
    assert "wrote data/evals_summary.json" in out.err and "wrote public/evals.json" in out.err
    assert paths.public_json.is_file() and paths.summary_json.is_file()


def test_ac24_command_site_works_with_no_results(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run_cmd(["--root", str(tmp_path), "--site"]) == 0
    capsys.readouterr()
    data = json.loads((tmp_path / "public" / "evals.json").read_text("utf-8"))
    assert data["available"] is False and data["arms"] == []


def test_ac24_command_site_failure_is_exit_1_not_a_traceback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = populate(tmp_path)
    paths.reading.write_text("mail me at a.b@example.org", encoding="utf-8")
    assert run_cmd(["--root", str(tmp_path), "--site"]) == 1
    assert "privacy scan" in capsys.readouterr().err
    assert not paths.public_json.exists()


def test_the_command_reads_the_real_repo_without_error(capsys: pytest.CaptureFixture[str]) -> None:
    assert run_cmd([]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines and all(LINE.match(x) for x in lines)
