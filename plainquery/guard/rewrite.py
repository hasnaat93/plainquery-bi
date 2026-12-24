"""LIMIT injection and clamping, re-rendering. OWNER: guard order (wave 1)."""

from __future__ import annotations

import sqlglot.expressions as exp

from plainquery.config import Profile


def apply_limit(tree: exp.Expression, profile: Profile) -> tuple[exp.Expression, str | None]:
    """Return (tree with outer LIMIT <= profile.max_rows + 1, human note or None).

    No LIMIT: add max_rows + 1 (the extra row detects truncation). LIMIT above max_rows: clamp.
    A set operation is wrapped in a SELECT * FROM (...) with the limit.
    """
    raise NotImplementedError("guard order")
