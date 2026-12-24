"""Result-set scoring (plan section 6 "Scoring").

Shared by evals/run_deterministic.py (compiler vs gold) and evals/run_model.py (agent vs gold).

Rules, in the order they are applied:
* A truncated result never passes: it holds only part of the rows.
* Columns are compared by position and their names are ignored. With `case.extra_columns_ok` each
  gold column may match any result column, and the result may have more columns: some assignment
  of distinct result columns to the gold columns must make the projected rows equal to the gold
  rows (so row alignment is kept). The positional match is tried first.
* Rows are a multiset unless `case.ordered`, in which case order matters.
* Numbers (int or float) are equal within an absolute 1e-6, or, when `case.round` is set, after both
  are rounded to that many decimals. A bool is never equal to a number.
* Dates and timestamps are compared by value. They arrive as ISO strings, and a DATE equals a
  TIMESTAMP at midnight of the same day. Other text is compared exactly.
"""

from __future__ import annotations

import itertools
import math
import re
from dataclasses import dataclass
from datetime import date, datetime

from plainquery.engine import JsonValue, ResultSet
from plainquery.eval_models import GoldCase

ABS_TOL = 1e-6
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ISO_TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(\.\d+)?$")


@dataclass(frozen=True)
class Score:
    passed: bool
    reason: str  # empty when passed; otherwise the first difference, for the per-case detail


@dataclass(frozen=True)
class _Cell:
    """One normalised cell. kind is one of null, bool, num, time, text."""

    kind: str
    num: float = 0.0
    text: str = ""
    time: datetime | None = None


Row = tuple[_Cell, ...]
_NULL = _Cell("null")


def _normalise(value: JsonValue, case: GoldCase) -> _Cell:
    if value is None:
        return _NULL
    if isinstance(value, bool):
        return _Cell("bool", num=1.0 if value else 0.0)
    if isinstance(value, int | float):
        number = float(value)
        if case.round is not None and math.isfinite(number):
            number = round(number, case.round)
        return _Cell("num", num=number)
    if _ISO_DATE.match(value):
        try:
            d = date.fromisoformat(value)
        except ValueError:
            return _Cell("text", text=value)
        return _Cell("time", time=datetime(d.year, d.month, d.day))
    if _ISO_TIMESTAMP.match(value):
        try:
            return _Cell("time", time=datetime.fromisoformat(value))
        except ValueError:
            return _Cell("text", text=value)
    return _Cell("text", text=value)


def _tolerance(case: GoldCase) -> float:
    """Absolute tolerance. With `round` both sides are rounded already, so equal values differ by
    far less than half a unit of the last place and different ones by at least one."""
    return ABS_TOL if case.round is None else 0.5 * 10.0 ** (-case.round)


def _cells_equal(a: _Cell, b: _Cell, tol: float) -> bool:
    if a.kind != b.kind:
        return False
    if a.kind == "num":
        if math.isnan(a.num) or math.isnan(b.num):
            return math.isnan(a.num) and math.isnan(b.num)
        if math.isinf(a.num) or math.isinf(b.num):
            return a.num == b.num
        return abs(a.num - b.num) <= tol
    if a.kind == "bool":
        return a.num == b.num
    if a.kind == "time":
        return a.time == b.time
    if a.kind == "text":
        return a.text == b.text
    return True  # both null


def _rows_equal(a: Row, b: Row, tol: float) -> bool:
    return len(a) == len(b) and all(_cells_equal(x, y, tol) for x, y in zip(a, b, strict=True))


def _group_key(row: Row) -> tuple[object, ...]:
    """The cells that must match exactly. Numbers are left out: they match within a tolerance."""
    out: list[object] = []
    for c in row:
        if c.kind == "num":
            out.append("num")
        elif c.kind == "time":
            out.append(("time", c.time))
        else:
            out.append((c.kind, c.text, c.num))
    return tuple(out)


def _show(row: Row) -> str:
    parts: list[str] = []
    for c in row:
        if c.kind == "null":
            parts.append("null")
        elif c.kind == "num":
            parts.append(f"{c.num:g}")
        elif c.kind == "bool":
            parts.append("true" if c.num else "false")
        elif c.kind == "time" and c.time is not None:
            midnight = c.time == datetime(c.time.year, c.time.month, c.time.day)
            parts.append(c.time.date().isoformat() if midnight else c.time.isoformat(sep=" "))
        else:
            parts.append(repr(c.text))
    return "(" + ", ".join(parts) + ")"


def _multiset_diff(gold: list[Row], got: list[Row], tol: float) -> str:
    """Empty when both lists hold the same rows in any order, else the first difference."""
    buckets: dict[tuple[object, ...], list[Row]] = {}
    for r in got:
        buckets.setdefault(_group_key(r), []).append(r)
    for g in gold:
        candidates = buckets.get(_group_key(g), [])
        for i, cand in enumerate(candidates):
            if _rows_equal(g, cand, tol):
                del candidates[i]
                break
        else:
            return f"gold row {_show(g)} has no matching row in the result"
    leftovers = [r for rows in buckets.values() for r in rows]
    if leftovers:
        return f"result row {_show(leftovers[0])} is not in the gold result"
    return ""


def _ordered_diff(gold: list[Row], got: list[Row], tol: float) -> str:
    for i, (g, r) in enumerate(zip(gold, got, strict=True)):
        if not _rows_equal(g, r, tol):
            return f"row {i + 1} differs: gold {_show(g)}, result {_show(r)}"
    return ""


def _compare(gold_rows: list[Row], got_rows: list[Row], case: GoldCase, tol: float) -> str:
    if len(gold_rows) != len(got_rows):
        return f"gold has {len(gold_rows)} rows, result has {len(got_rows)}"
    if case.ordered:
        return _ordered_diff(gold_rows, got_rows, tol)
    return _multiset_diff(gold_rows, got_rows, tol)


def result_sets_equal(gold: ResultSet, got: ResultSet, case: GoldCase) -> Score:
    """Whether `got` matches `gold` under the case's scoring rules (see the module docstring)."""
    if gold.truncated:
        return Score(False, "the gold result is truncated (more rows than the limit)")
    if got.truncated:
        return Score(False, "the result is truncated (more rows than the limit)")
    tol = _tolerance(case)
    gold_rows: list[Row] = [tuple(_normalise(v, case) for v in r) for r in gold.rows]
    got_rows: list[Row] = [tuple(_normalise(v, case) for v in r) for r in got.rows]
    n_gold, n_got = len(gold.columns), len(got.columns)
    positional = ""

    if n_got < n_gold:
        return Score(False, f"gold has {n_gold} columns, result has {n_got}")
    if n_gold == n_got:
        positional = _compare(gold_rows, got_rows, case, tol)
        if not positional or not case.extra_columns_ok:
            return Score(not positional, positional)
        # With extra_columns_ok the same columns may come in another order: search below.
    elif not case.extra_columns_ok:
        return Score(False, f"gold has {n_gold} columns, result has {n_got}")
    if len(gold_rows) != len(got_rows):
        return Score(False, f"gold has {len(gold_rows)} rows, result has {len(got_rows)}")

    # Extra columns are allowed: look for distinct result columns that reproduce the gold rows.
    candidates: list[list[int]] = []
    for i in range(n_gold):
        gold_col: list[Row] = [(r[i],) for r in gold_rows]
        matching = [
            j
            for j in range(n_got)
            if _multiset_diff(gold_col, [(r[j],) for r in got_rows], tol) == ""
        ]
        if not matching:
            return Score(
                False, positional or f"no result column holds the values of gold column {i + 1}"
            )
        candidates.append(matching)
    last = "no assignment of result columns keeps the rows aligned"
    for assignment in itertools.product(*candidates):
        if len(set(assignment)) != len(assignment):
            continue
        projected = [tuple(r[j] for j in assignment) for r in got_rows]
        reason = _compare(gold_rows, projected, case, tol)
        if not reason:
            return Score(True, "")
        last = reason
    return Score(False, last)
