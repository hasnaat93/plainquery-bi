"""Result-set scoring (plan section 6 "Scoring"). OWNER: gold order (wave 2).

Shared by evals/run_deterministic.py (compiler vs gold) and evals/run_model.py (agent vs gold).
Compare columns positionally ignoring names; rows as a multiset unless case.ordered; numbers within
absolute 1e-6 or, when case.round is set, after rounding both to that many decimals; dates and
timestamps by value; case.extra_columns_ok: each gold column must match some agent column by values.
"""

from __future__ import annotations

from dataclasses import dataclass

from plainquery.engine import ResultSet
from plainquery.eval_models import GoldCase


@dataclass(frozen=True)
class Score:
    passed: bool
    reason: str  # empty when passed; otherwise the first difference, for the per-case detail


def result_sets_equal(gold: ResultSet, got: ResultSet, case: GoldCase) -> Score:
    raise NotImplementedError("gold order")
