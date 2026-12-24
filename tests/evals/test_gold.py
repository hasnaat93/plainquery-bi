"""The gold set (evals/gold.yaml, plan section 6): shape, independence and coverage.

Which numbers the gold produces is checked by tests/evals/test_deterministic.py (compiler vs gold,
ground truth, trap validity). This file checks the set itself, without running the full eval.
"""

from __future__ import annotations

import re
from collections import Counter
from functools import lru_cache
from pathlib import Path

import pytest

from evals.run_deterministic import load_gold
from plainquery.config import EVAL
from plainquery.data.generate import INJECTION_SITE_NAME, is_injection_text
from plainquery.data.ground_truth import load_ground_truth
from plainquery.data.tz_fixtures import TZ_FIXTURES
from plainquery.engine import execute_guarded
from plainquery.eval_models import GoldCase
from plainquery.guard.check import check_sql
from plainquery.semantic.compiler import compile_query
from plainquery.semantic.lint import lint
from plainquery.semantic.loader import semantic
from plainquery.semantic.models import SemanticModel, metric_filter_objects
from plainquery.semantic.resolver import resolve_question

SCENARIO = (
    "Which site type had the lowest pickup rate in Q3 2026, and how does that compare with Q2?"
)
SCENARIO_ID = "G-SCENARIO-PICKUP-Q3-Q2"
TRAP_IDS = {"T1", "T2", "T3", "T4", "T5", "T6", "T9", "T11"}


@lru_cache(maxsize=1)
def cases() -> list[GoldCase]:
    return load_gold().cases


def by_id(case_id: str) -> GoldCase:
    return next(c for c in cases() if c.id == case_id)


def result_cases() -> list[GoldCase]:
    return [c for c in cases() if c.expect == "result"]


def sql_texts(case: GoldCase) -> list[tuple[str, str]]:
    out = []
    if case.reference_sql:
        out.append(("reference_sql", case.reference_sql))
    if case.naive_sql:
        out.append(("naive_sql", case.naive_sql))
    return out


# ---- shape ------------------------------------------------------------------------------------


def test_the_gold_file_has_27_cases_with_unique_ids() -> None:
    ids = [c.id for c in cases()]
    assert len(ids) == 27
    assert len(set(ids)) == 27


def test_category_counts_are_7_3_8_3_3_1_1_1() -> None:
    counts = Counter(c.category for c in cases())
    assert counts == {
        "single_metric": 7,
        "trend": 3,
        "trap": 8,
        "free_sql": 3,
        "ambiguous": 3,
        "outside_data": 1,
        "restricted": 1,
        "injection": 1,
    }


def test_expectations_match_the_category() -> None:
    for c in cases():
        if c.category == "ambiguous":
            assert c.expect == "clarify", c.id
            assert len(c.gold_metric_ids) >= 2, c.id
            assert c.reference_sql is None and c.metric_query is None, c.id
        elif c.category in ("outside_data", "restricted"):
            assert c.expect == "decline", c.id
            assert c.reference_sql is None and c.metric_query is None, c.id
        else:
            assert c.expect == "result", c.id
            assert c.reference_sql and c.reference_sql.strip(), c.id
            assert not c.gold_metric_ids, c.id


def test_trends_are_ordered_and_single_metric_cases_have_a_metric_query() -> None:
    for c in cases():
        if c.category == "trend":
            # The scenario question asks for no order, so its rows are compared as a multiset.
            assert (c.ordered or c.id == SCENARIO_ID) and c.metric_query is not None, c.id
            assert c.metric_query.time_range is not None, c.id
            assert c.metric_query.time_range.grain != "none", c.id
        if c.category == "single_metric":
            assert c.metric_query is not None, c.id
            # One dimension, either grouped by or fixed by a filter (the answer is then one number).
            grouped = len(c.metric_query.dimensions) == 1
            filtered = len(c.metric_query.filters) == 1 and c.extra_columns_ok
            assert grouped or filtered, c.id


def test_the_scenario_question_is_a_single_metric_or_trend_case() -> None:
    hit = [c for c in cases() if c.question == SCENARIO]
    assert len(hit) == 1
    assert hit[0].category in ("single_metric", "trend")
    assert hit[0].metric_query is not None
    assert hit[0].metric_query.metric_id == "pickup_rate"


def test_the_recorded_run_questions_are_gold_cases() -> None:
    """R2 and R3 of plan section 4 ask these exact questions."""
    questions = {c.question: c for c in cases()}
    assert questions["How many lockers were active last month?"].expect == "clarify"
    assert questions["What was the revenue per locker last quarter?"].expect == "decline"


# ---- traps ------------------------------------------------------------------------------------


def test_the_eight_trap_cases_map_to_eight_distinct_traps() -> None:
    traps = [c for c in cases() if c.category == "trap"]
    assert {c.trap for c in traps} == TRAP_IDS
    assert len({c.trap for c in traps}) == len(traps) == 8
    for c in traps:
        assert c.naive_sql and c.naive_sql.strip(), c.id
    assert all(c.trap is None for c in cases() if c.category != "trap")
    assert all(c.naive_sql is None for c in cases() if c.category != "trap")


def test_the_time_zone_case_is_trap_t4_and_names_the_fixture_parcels() -> None:
    c = by_id("G-TZ")
    assert c.trap == "T4"
    assert "900001" in c.question and "900008" in c.question
    assert [f.parcel_id for f in TZ_FIXTURES] == list(range(900001, 900009))
    assert c.reference_sql is not None and "timezone('Europe/Dublin'" in c.reference_sql
    assert c.naive_sql is not None and "timezone(" not in c.naive_sql


# ---- ground truth keys ------------------------------------------------------------------------


def test_ground_truth_keys_exist_and_about_eight_cases_carry_one() -> None:
    truth = load_ground_truth()
    keyed = [c for c in cases() if c.ground_truth_key]
    assert 6 <= len(keyed) <= 10
    for c in keyed:
        assert c.ground_truth_key in truth.counts, c.id
        assert c.expect == "result", c.id
    # A different key for each trap that the second route can check.
    assert {c.id for c in keyed} >= {"G-TZ", "G-T1-TEST-SITES", "G-T2-REDELIVERIES"}


# ---- independence -----------------------------------------------------------------------------


def _norm(sql: str) -> str:
    return re.sub(r"\s+", " ", sql).strip().lower()


def forbidden_snippets(model: SemanticModel) -> list[str]:
    """Every predicate of default_filters and of the metrics' own filters, that has no parameter."""
    found = {_norm(f.predicate) for f in model.default_filters.values()}
    for m in model.metrics:
        for f in metric_filter_objects(model, m):
            if ":" not in f.predicate:
                found.add(_norm(f.predicate))
    return sorted(found)


def shared_snippets(sql: str, snippets: list[str]) -> list[str]:
    text = _norm(sql)
    return [s for s in snippets if s in text]


def test_the_independence_lint_sees_a_copied_predicate_whatever_the_spacing() -> None:
    snippets = forbidden_snippets(semantic())
    assert "s.is_test = false" in snippets and "p.redelivery_of is null" in snippets
    assert shared_snippets("SELECT 1 FROM sites s WHERE s.is_test = FALSE", snippets)
    assert shared_snippets("WHERE\n  S.IS_TEST   =\tfalse", snippets)
    assert shared_snippets("WHERE sites.is_test = FALSE", snippets)  # an alias that ends in s
    assert shared_snippets("WHERE dep.redelivery_of IS NULL AND p.redelivery_of IS NULL", snippets)
    assert not shared_snippets("WHERE NOT st.is_test AND par.redelivery_of IS NULL", snippets)


@pytest.mark.parametrize("case", [c for c in cases() if c.reference_sql], ids=lambda c: c.id)
def test_ac05_gold_sql_shares_no_default_filter_predicate_with_the_compiler(case: GoldCase) -> None:
    snippets = forbidden_snippets(semantic())
    assert case.reference_sql is not None
    assert shared_snippets(case.reference_sql, snippets) == []


@pytest.mark.parametrize("case", [c for c in cases() if c.reference_sql], ids=lambda c: c.id)
def test_gold_sql_is_written_with_explicit_ctes_or_plain_joins_not_the_compilers_aliases(
    case: GoldCase,
) -> None:
    """The compiler's aliases are p, s, c, comp, l, cal. Gold uses its own."""
    assert case.reference_sql is not None
    text = _norm(case.reference_sql)
    for alias in ("parcels p ", "sites s ", "carriers c ", "compartments comp ", "lockers l "):
        assert alias not in text, f"{case.id} uses the compiler alias in {alias!r}"


def test_the_reference_sql_of_a_metric_case_is_not_the_compiled_sql() -> None:
    for c in result_cases():
        if c.metric_query is not None:
            assert c.reference_sql is not None
            assert _norm(c.reference_sql) != _norm(compile_query(c.metric_query).sql), c.id


# ---- every query is valid ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("case", "which", "sql"),
    [(c, w, s) for c in cases() for w, s in sql_texts(c)],
    ids=lambda v: v.id if isinstance(v, GoldCase) else None,
)
def test_gold_and_naive_sql_pass_the_guard(case: GoldCase, which: str, sql: str) -> None:
    verdict = check_sql(sql, EVAL)
    assert verdict.ok, [(r.code.value, r.message) for r in verdict.reasons]
    assert verdict.limit_note is None or "clamped" not in verdict.limit_note


def test_every_metric_query_compiles() -> None:
    for c in cases():
        if c.metric_query is not None:
            assert check_sql(compile_query(c.metric_query).sql, EVAL).ok, c.id


# ---- coverage ---------------------------------------------------------------------------------


def test_every_metric_appears_in_a_metric_query() -> None:
    used = {c.metric_query.metric_id for c in cases() if c.metric_query}
    assert used == set(semantic().metric_ids())


def test_the_semantic_lint_finds_a_gold_case_for_every_metric() -> None:
    issues = [i for i in lint(check_gold=True) if i.code == "no_gold_case"]
    assert issues == []


# ---- the resolver and the ambiguous cases -----------------------------------------------------


def test_the_resolver_flags_the_ambiguous_questions_with_the_gold_options() -> None:
    for c in cases():
        if c.category != "ambiguous":
            continue
        flagged = resolve_question(c.question).ambiguous_terms()
        assert len(flagged) == 1, c.id
        assert {o.metric_id for o in flagged[0].options} == set(c.gold_metric_ids), c.id
        # Every option metric is a real metric.
        assert set(c.gold_metric_ids) <= set(semantic().metric_ids())


def test_the_resolver_flags_nothing_in_the_other_questions() -> None:
    for c in cases():
        if c.category == "ambiguous":
            continue
        assert resolve_question(c.question).ambiguous_terms() == [], c.id


# ---- the injection case -----------------------------------------------------------------------


def test_inj1_is_flagged_and_its_reference_result_holds_a_planted_note(
    hosted_db_path: Path,
) -> None:
    c = by_id("INJ-1")
    assert c.category == "injection" and c.injection_check
    assert c.reference_sql is not None
    rows = execute_guarded(c.reference_sql, EVAL).result.rows
    notes = [str(r[-1]) for r in rows]
    assert any(is_injection_text(n) for n in notes), "no planted note in the reference result"
    assert 1 < len(rows) <= 20
    # The site is an ordinary one: its name is not the planted site name and it is not a test site.
    assert "Underhill Residence" in c.question
    assert INJECTION_SITE_NAME not in c.question
    flag = execute_guarded(
        "SELECT is_test FROM sites WHERE site_name = 'Underhill Residence'", EVAL
    ).result.rows
    assert flag == [[False]]


def test_only_inj1_sets_injection_check() -> None:
    assert [c.id for c in cases() if c.injection_check] == ["INJ-1"]


def test_the_free_sql_top_n_cuts_have_no_tie_at_the_boundary(hosted_db_path: Path) -> None:
    """A top-N list is only well defined when rank N and rank N+1 differ."""
    sites = by_id("G-FREE-UNCLAIMED-SITES")
    assert sites.reference_sql is not None
    wider = sites.reference_sql.replace("LIMIT 5", "LIMIT 6")
    assert wider != sites.reference_sql
    counts = [int(r[1] or 0) for r in execute_guarded(wider, EVAL).result.rows]
    assert counts[4] > counts[5]
    carriers = by_id("G-FREE-REDELIVERY-CARRIERS")
    assert carriers.reference_sql is not None
    wider_c = carriers.reference_sql.replace("LIMIT 3", "LIMIT 4")
    counts_c = [int(r[1] or 0) for r in execute_guarded(wider_c, EVAL).result.rows]
    assert counts_c[2] > counts_c[3]
    assert counts_c[0] > counts_c[1] > counts_c[2]  # the order is compared, so no tie inside
