"""Synthetic dataset generator. OWNER: data order (wave 1). Plan 3.3 is the specification.

Pure Python, `random.Random(f"{SEED}/{table}")` per table, only randrange and integer arithmetic;
demand curves as integer per-mille tables; no float comparison decides any row (Windows and Linux
must agree, AC1). Whole-second timestamps. Plants traps T1 to T11 and the fixed G-TZ parcels.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

Row = Sequence[Any]


def generate_tables(*, full: bool = False, seed: int | None = None) -> dict[str, list[Row]]:
    """Rows per table in the column order of semantic/schema.yaml (omit recipient_hash unless full).
    Returns everything in memory (about 380k parcels): fine for a build, do not call per request."""
    raise NotImplementedError("data order")
