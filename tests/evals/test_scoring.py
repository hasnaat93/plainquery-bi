"""Unit cases for every rule of evals/scoring.py (plan section 6, Scoring)."""

from __future__ import annotations

from typing import Any

from evals.scoring import result_sets_equal
from plainquery.engine import ColumnInfo, JsonValue, ResultSet
from plainquery.eval_models import GoldCase


def rs(
    *rows: tuple[JsonValue, ...], names: tuple[str, ...] | None = None, truncated: bool = False
) -> ResultSet:
    width = len(rows[0]) if rows else len(names or ())
    cols = names or tuple(f"c{i}" for i in range(width))
    return ResultSet(
        columns=[ColumnInfo(name=n, type="ANY") for n in cols],
        rows=[list(r) for r in rows],
        row_count=len(rows),
        truncated=truncated,
    )


def case(**kw: Any) -> GoldCase:
    return GoldCase(id="X", category="single_metric", question="q", **kw)


def passed(gold: ResultSet, got: ResultSet, **kw: Any) -> bool:
    return result_sets_equal(gold, got, case(**kw)).passed


def test_identical_results_pass_and_a_pass_has_no_reason() -> None:
    gold = rs(("a", 1), ("b", 2))
    score = result_sets_equal(gold, rs(("a", 1), ("b", 2)), case())
    assert score.passed and score.reason == ""


def test_column_names_are_ignored_and_columns_are_positional() -> None:
    gold = rs(("a", 1), names=("site_type", "n"))
    assert passed(gold, rs(("a", 1), names=("x", "y")))
    assert not passed(gold, rs((1, "a")))  # same values, other positions


def test_rows_are_a_multiset_unless_ordered() -> None:
    gold = rs(("a", 1), ("b", 2), ("b", 2))
    assert passed(gold, rs(("b", 2), ("a", 1), ("b", 2)))
    assert not passed(gold, rs(("b", 2), ("a", 1), ("a", 1)))  # multiplicity matters
    assert not passed(gold, rs(("a", 1), ("b", 2)))  # fewer rows
    assert not passed(gold, rs(("a", 1), ("b", 2), ("b", 2), ("b", 2)))  # more rows


def test_ordered_cases_need_the_same_order() -> None:
    gold = rs(("a", 1), ("b", 2))
    swapped = rs(("b", 2), ("a", 1))
    assert not passed(gold, swapped, ordered=True)
    assert passed(gold, swapped, ordered=False)
    score = result_sets_equal(gold, swapped, case(ordered=True))
    assert "row 1" in score.reason


def test_numbers_match_within_one_millionth() -> None:
    assert passed(rs((0.5,)), rs((0.5000004,)))
    assert not passed(rs((0.5,)), rs((0.50001,)))


def test_int_and_float_are_equal_by_value() -> None:
    assert passed(rs((3,)), rs((3.0,)))
    assert not passed(rs((3,)), rs((3.5,)))


def test_a_bool_is_never_a_number() -> None:
    assert not passed(rs((1,)), rs((True,)))
    assert not passed(rs((False,)), rs((0,)))
    assert passed(rs((True,)), rs((True,)))


def test_round_compares_after_rounding_both_sides() -> None:
    gold = rs((0.9121,))
    got = rs((0.91209,))
    assert not passed(gold, got)  # differs by more than 1e-6
    assert passed(gold, got, round=3)
    assert not passed(gold, rs((0.9141,)), round=3)


def test_null_equals_null_and_nothing_else() -> None:
    assert passed(rs((None, 1)), rs((None, 1)))
    assert not passed(rs((None,)), rs((0,)))
    assert not passed(rs((None,)), rs(("",)))


def test_dates_compare_by_value_and_a_date_equals_midnight() -> None:
    assert passed(rs(("2026-07-01",)), rs(("2026-07-01",)))
    assert passed(rs(("2026-07-01",)), rs(("2026-07-01T00:00:00",)))
    assert passed(rs(("2026-07-01 00:00:00",)), rs(("2026-07-01",)))
    assert not passed(rs(("2026-07-01",)), rs(("2026-07-02",)))
    assert not passed(rs(("2026-07-01",)), rs(("2026-07-01 00:00:01",)))


def test_timestamps_compare_by_value() -> None:
    assert passed(rs(("2026-07-01T10:30:00",)), rs(("2026-07-01 10:30:00",)))
    assert not passed(rs(("2026-07-01T10:30:00",)), rs(("2026-07-01 11:30:00",)))


def test_text_is_compared_exactly() -> None:
    assert not passed(rs(("Coast",)), rs(("coast",)))
    assert not passed(rs(("Coast",)), rs(("Coast ",)))


def test_a_number_is_not_text() -> None:
    assert not passed(rs((7,)), rs(("7",)))


def test_column_count_must_match_without_extra_columns_ok() -> None:
    gold = rs(("a", 1))
    got = rs(("a", 1, "x"))
    score = result_sets_equal(gold, got, case())
    assert not score.passed and "columns" in score.reason
    assert not passed(rs(("a", 1, "x")), rs(("a", 1)), extra_columns_ok=True)  # too few columns


def test_extra_columns_ok_matches_each_gold_column_to_a_result_column() -> None:
    gold = rs(("a", 1), ("b", 2))
    got = rs((10, "a", "label-a", 1), (20, "b", "label-b", 2))
    assert passed(gold, got, extra_columns_ok=True)


def test_extra_columns_ok_keeps_the_rows_aligned() -> None:
    gold = rs(("a", 1), ("b", 2))
    # Column 1 holds a, b and column 2 holds 1, 2, but the pairs are crossed: (a, 2), (b, 1).
    crossed = rs(("a", 2, 9), ("b", 1, 9))
    assert not passed(gold, crossed, extra_columns_ok=True)
    # The same two columns in the other order are fine.
    assert passed(gold, rs((9, 1, "a"), (9, 2, "b")), extra_columns_ok=True)


def test_extra_columns_ok_needs_a_distinct_column_for_each_gold_column() -> None:
    gold = rs((1, 1), (2, 2))
    one_column = rs((1, "x"), (2, "y"))
    assert not passed(gold, one_column, extra_columns_ok=True)
    assert passed(gold, rs((1, 1, "x"), (2, 2, "y")), extra_columns_ok=True)


def test_extra_columns_ok_respects_ordered() -> None:
    gold = rs(("a",), ("b",))
    got = rs(("b", 1), ("a", 2))
    assert passed(gold, got, extra_columns_ok=True)
    assert not passed(gold, got, extra_columns_ok=True, ordered=True)


def test_a_truncated_result_never_passes() -> None:
    gold = rs(("a", 1))
    assert not passed(gold, rs(("a", 1), truncated=True))
    assert not passed(rs(("a", 1), truncated=True), rs(("a", 1)))
    assert "truncated" in result_sets_equal(gold, rs(("a", 1), truncated=True), case()).reason


def test_empty_results_are_equal_only_to_empty_results() -> None:
    empty_two = rs(names=("a", "b"))
    assert passed(empty_two, rs(names=("x", "y")))
    assert not passed(empty_two, rs(("a", 1)))


def test_many_rows_with_close_numbers_are_matched_one_to_one() -> None:
    gold = rs(*[("k", 0.1 * i) for i in range(1, 200)])
    got = rs(*[("k", 0.1 * i + 1e-8) for i in reversed(range(1, 200))])
    assert passed(gold, got)
    assert not passed(gold, rs(*[("k", 0.1 * i) for i in range(2, 201)]))


def test_the_reason_names_the_first_difference() -> None:
    reason = result_sets_equal(rs(("a", 1)), rs(("a", 2)), case()).reason
    assert "('a', 1)" in reason


def test_extra_columns_ok_also_matches_columns_in_another_order_without_extra_columns() -> None:
    gold = rs(("a", 1), ("b", 2))
    swapped = rs((1, "a"), (2, "b"))
    assert passed(gold, swapped, extra_columns_ok=True)
    assert not passed(gold, swapped)  # positional unless the case allows it
    crossed = rs((2, "a"), (1, "b"))
    assert not passed(gold, crossed, extra_columns_ok=True)  # the pairs must stay together
    reason = result_sets_equal(gold, rs(("a", 1), ("b", 3)), case(extra_columns_ok=True)).reason
    assert "('b', 2)" in reason  # a plain value difference is reported as such
