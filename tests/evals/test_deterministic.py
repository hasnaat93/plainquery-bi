"""The deterministic eval (evals/run_deterministic.py) on the hosted database, and proof that each of
its five checks can fail. A check that cannot fail is not a check.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path

import duckdb
import pytest
import yaml

from evals import run_deterministic as rd
from plainquery import config
from plainquery.config import EVAL
from plainquery.engine import execute_guarded
from plainquery.eval_models import DeterministicResults, GoldFile, GuardCorpusFile
from plainquery.scrub import scan_json_file
from plainquery.semantic.compiler import compile_query
from plainquery.semantic.loader import load_semantic
from plainquery.semantic.models import SemanticModel


def write_gold(tmp_path: Path, mutate: dict[str, dict[str, object]]) -> Path:
    """A copy of evals/gold.yaml in which the named cases get the given field values."""
    gold = rd.load_gold()
    cases = []
    for c in gold.cases:
        data = c.model_dump(mode="json", exclude_defaults=True, by_alias=True)
        data.update(mutate.get(c.id, {}))
        cases.append(data)
    out = tmp_path / "gold.yaml"
    out.write_text(
        yaml.safe_dump({"version": 1, "cases": cases}, sort_keys=False), encoding="utf-8"
    )
    GoldFile.model_validate(yaml.safe_load(out.read_text(encoding="utf-8")))  # still valid
    return out


def one_case(tmp_path: Path, case_id: str, **changes: object) -> DeterministicResults:
    path = write_gold(tmp_path, {case_id: dict(changes)})
    return rd.run(gold_path=path, only=case_id)


# ---- the full run -----------------------------------------------------------------------------


@pytest.mark.heavy
def test_the_deterministic_eval_is_green_on_the_hosted_database(
    hosted_db_path: Path, tmp_path: Path
) -> None:
    execute_guarded("SELECT 1 AS one", EVAL)  # the engine holds the file open, as in a full session
    results = rd.run()
    assert rd.failure_count(results) == 0, rd.summary(results)
    gold = rd.load_gold().cases
    assert results.gold_total == len(gold)
    assert results.compiler_vs_gold_checked == sum(c.metric_query is not None for c in gold)
    assert results.ground_truth_checked >= 8
    assert results.trap_cases_checked == sum(c.category == "trap" for c in gold)
    assert results.corpus_total == results.corpus_hostile + results.corpus_benign >= 100
    assert results.corpus_hostile >= 60 and results.corpus_benign >= 40
    assert results.digest_failures == []
    target = rd.write_results(results, tmp_path / "out" / "deterministic.json")
    assert DeterministicResults.model_validate_json(target.read_text(encoding="utf-8")) == results
    assert scan_json_file(target) == []  # no path, name or long hex token in the results file


@pytest.mark.heavy
def test_the_command_line_writes_the_results_and_exits_zero(
    hosted_db_path: Path, tmp_path: Path
) -> None:
    out = tmp_path / "deterministic.json"
    assert rd.main(["--out", str(out)]) == 0
    written = DeterministicResults.model_validate_json(out.read_text(encoding="utf-8"))
    assert written.gold_total == len(rd.load_gold().cases)


def test_a_single_case_runs_alone_and_writes_nothing(
    hosted_db_path: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "never.json"
    assert rd.main(["-k", "G-T1-TEST-SITES", "--out", str(out)]) == 0
    assert not out.exists()
    assert "0 failure(s)" in capsys.readouterr().out
    partial = rd.run(only="G-T1-TEST-SITES")
    assert partial.gold_total == len(rd.load_gold().cases)
    assert partial.compiler_vs_gold_checked == 1 and partial.trap_cases_checked == 1
    assert partial.corpus_total == 0  # the corpus and digest checks are skipped with -k


def test_an_unknown_case_id_is_an_error(hosted_db_path: Path) -> None:
    with pytest.raises(SystemExit):
        rd.run(only="G-NO-SUCH-CASE")


# ---- every check can fail ---------------------------------------------------------------------


def test_compiler_vs_gold_fails_when_the_gold_sql_is_wrong(
    hosted_db_path: Path, tmp_path: Path
) -> None:
    wrong = (
        "SELECT st.region AS region, count(*) AS deposits FROM parcels par "
        "JOIN sites st ON st.site_id = par.site_id WHERE par.redelivery_of IS NULL "
        "GROUP BY st.region ORDER BY st.region"
    )  # forgets the test sites
    r = one_case(tmp_path, "G-T1-TEST-SITES", reference_sql=wrong)
    assert len(r.compiler_vs_gold_failures) == 1
    assert "compiled result differs from gold" in r.compiler_vs_gold_failures[0]
    assert rd.failure_count(r) >= 1


def test_compiler_vs_gold_reports_a_gold_query_the_guard_rejects(
    hosted_db_path: Path, tmp_path: Path
) -> None:
    r = one_case(tmp_path, "G-T1-TEST-SITES", reference_sql="SELECT * FROM parcels")
    assert any(
        "gold SQL failed" in f and "guard_rejected" in f for f in r.compiler_vs_gold_failures
    )


def test_compiler_vs_gold_reports_a_compiler_error(hosted_db_path: Path, tmp_path: Path) -> None:
    bad = {"metric_id": "parcels_deposited", "dimensions": ["month"]}
    r = one_case(tmp_path, "G-T1-TEST-SITES", metric_query=bad)
    assert any(
        "compiled query failed" in f and "dimension_not_allowed" in f
        for f in r.compiler_vs_gold_failures
    )


def test_ground_truth_fails_when_a_key_names_another_count(
    hosted_db_path: Path, tmp_path: Path
) -> None:
    r = one_case(tmp_path, "G-T1-TEST-SITES", ground_truth_key="parcels_total")
    assert len(r.ground_truth_failures) == 1 and "parcels_total" in r.ground_truth_failures[0]
    missing = one_case(tmp_path, "G-T1-TEST-SITES", ground_truth_key="no_such_key")
    assert "no key" in missing.ground_truth_failures[0]


def test_ground_truth_fails_when_the_time_zone_gold_ignores_daylight_saving(
    hosted_db_path: Path, tmp_path: Path
) -> None:
    utc_gold = (
        "SELECT CAST(deposited_at AS DATE) AS local_date, count(*) AS parcels FROM parcels "
        "WHERE parcel_id >= 900001 AND parcel_id <= 900008 "
        "GROUP BY CAST(deposited_at AS DATE) ORDER BY CAST(deposited_at AS DATE)"
    )
    r = one_case(tmp_path, "G-TZ", reference_sql=utc_gold)
    assert any("hand-written dates" in f for f in r.ground_truth_failures)


def test_ground_truth_fails_when_a_trap_delta_is_wrong(
    hosted_db_path: Path, tmp_path: Path
) -> None:
    """The naive status query must be off by exactly the 38 planted parcels."""
    off_by_more = (
        "SELECT st.site_type AS site_type, count(*) AS collected FROM parcels par "
        "JOIN sites st ON st.site_id = par.site_id "
        "WHERE par.redelivery_of IS NULL AND NOT st.is_test AND par.status <> 'returned' "
        "GROUP BY st.site_type ORDER BY st.site_type"
    )
    r = one_case(tmp_path, "G-T6-STATUS", naive_sql=off_by_more)
    assert any("naive minus gold" in f for f in r.ground_truth_failures)


def test_trap_validity_fails_when_the_naive_sql_is_the_gold(
    hosted_db_path: Path, tmp_path: Path
) -> None:
    gold = next(c for c in rd.load_gold().cases if c.id == "G-T2-REDELIVERIES")
    r = one_case(tmp_path, "G-T2-REDELIVERIES", naive_sql=gold.reference_sql)
    assert len(r.trap_failures) == 1 and "trap is not real" in r.trap_failures[0]


def test_trap_validity_fails_on_a_naive_query_of_another_shape(
    hosted_db_path: Path, tmp_path: Path
) -> None:
    r = one_case(tmp_path, "G-T2-REDELIVERIES", naive_sql="SELECT count(*) AS n FROM parcels")
    assert len(r.trap_failures) == 1 and "columns" in r.trap_failures[0]


def test_trap_validity_fails_when_a_trap_case_has_no_naive_sql(
    hosted_db_path: Path, tmp_path: Path
) -> None:
    gold = rd.load_gold()
    cases = [c.model_dump(mode="json", exclude_defaults=True, by_alias=True) for c in gold.cases]
    for c in cases:
        if c["id"] == "G-T9-SIZE":
            del c["naive_sql"]
    path = tmp_path / "gold.yaml"
    path.write_text(
        yaml.safe_dump({"version": 1, "cases": cases}, sort_keys=False), encoding="utf-8"
    )
    r = rd.run(gold_path=path, only="G-T9-SIZE")
    assert r.trap_failures and "needs trap and naive_sql" in r.trap_failures[0]


def test_the_guard_corpus_check_fails_on_a_wrong_expectation() -> None:
    corpus = rd.load_corpus()
    assert rd.check_guard_corpus(corpus) == []
    hostile = next(e for e in corpus.entries if not e.ok)
    benign = next(e for e in corpus.entries if e.ok)
    flipped = GuardCorpusFile(
        entries=[
            hostile.model_copy(update={"ok": True, "reasons": []}),
            benign.model_copy(update={"reasons": ["empty_query"]}),
        ]
    )
    failures = rd.check_guard_corpus(flipped)
    assert len(failures) == 2
    assert f"{hostile.id}: expected ok=True" in failures[0]
    assert "expected reasons" in failures[1]


def test_the_digest_check_fails_on_a_changed_table(hosted_db_path: Path, tmp_path: Path) -> None:
    copy = tmp_path / "larkbox.duckdb"
    shutil.copyfile(config.HOSTED_DB, copy)
    assert rd.check_digests(copy) == []
    con = duckdb.connect(str(copy))
    try:
        con.execute("UPDATE carriers SET carrier_name = 'Changed' WHERE carrier_id = 1")
        con.execute("DELETE FROM calendar WHERE date = DATE '2026-12-31'")
    finally:
        con.close()
    failures = rd.check_digests(copy)
    assert any(f.startswith("carriers:") and "digest" in f for f in failures)
    assert any(f.startswith("calendar:") and "rows" in f for f in failures)


def test_a_failure_makes_the_command_line_exit_non_zero(
    hosted_db_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wrong = "SELECT 'Coast' AS region, 1 AS deposits"
    path = write_gold(tmp_path, {"G-T1-TEST-SITES": {"reference_sql": wrong}})
    monkeypatch.setattr(
        rd,
        "load_gold",
        lambda p=None: GoldFile.model_validate(yaml.safe_load(path.read_text(encoding="utf-8"))),
    )
    assert rd.main(["-k", "G-T1-TEST-SITES"]) == 1


# ---- a broken metric definition is caught -----------------------------------------------------


def _with_model(monkeypatch: pytest.MonkeyPatch, change: Callable[[SemanticModel], None]) -> None:
    model = load_semantic()
    change(model)
    monkeypatch.setattr(rd, "compile_query", lambda q: compile_query(q, model))


def test_a_definition_that_counts_test_sites_fails_the_deposit_cases(
    hosted_db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _with_model(
        monkeypatch, lambda m: m.metric("parcels_deposited").filters.remove("exclude_test_sites")
    )
    r = rd.run(only="G-T1-TEST-SITES")
    assert len(r.compiler_vs_gold_failures) == 1
    assert r.compiler_vs_gold_failures[0].startswith("G-T1-TEST-SITES: compiled result differs")


def test_a_mean_instead_of_a_median_fails_the_dwell_case(
    hosted_db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def change(m: SemanticModel) -> None:
        d = m.metric("median_dwell_hours")
        d.expression = d.expression.replace("median(", "avg(")

    _with_model(monkeypatch, change)
    assert rd.run(only="G-T11-DWELL").compiler_vs_gold_failures


def test_a_utc_day_instead_of_the_local_day_fails_the_trend_case(
    hosted_db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def change(m: SemanticModel) -> None:
        m.dimensions["local_deposit_date"].expression = "CAST(p.deposited_at AS DATE)"

    _with_model(monkeypatch, change)
    assert rd.run(only="G-TREND-DEPOSITS-2026").compiler_vs_gold_failures


def test_a_utilisation_that_counts_the_day_of_decommission_fails_the_trap_case(
    hosted_db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def change(m: SemanticModel) -> None:
        t = m.metric("locker_utilisation").template
        assert t is not None
        t.from_sql = t.from_sql.replace(
            "l.decommissioned_on > d.day", "l.decommissioned_on >= d.day"
        )

    _with_model(monkeypatch, change)
    assert rd.run(only="G-T5-UTILISATION").compiler_vs_gold_failures
