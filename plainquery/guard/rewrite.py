"""LIMIT injection and clamping, re-rendering. OWNER: guard order (wave 1)."""

from __future__ import annotations

import hashlib

import sqlglot.expressions as exp
from sqlglot.errors import ErrorLevel

from plainquery.config import Profile

WRAP_ALIAS = "_q"


def integer_literal(node: exp.Expr | None) -> int | None:
    """The value of a plain whole-number literal, else None (None also for 1+1, -1, ? and so on)."""
    if isinstance(node, exp.Literal) and not node.is_string:
        text = node.this
        if isinstance(text, str) and text.isdigit():
            return int(text)
    return None


def _limit_value(tree: exp.Expr) -> int | None:
    limit = tree.args.get("limit")
    if isinstance(limit, exp.Limit):
        return integer_literal(limit.args.get("expression"))
    return None


def _set_limit(tree: exp.Expr, value: int) -> None:
    tree.set("limit", exp.Limit(expression=exp.Literal.number(value)))


def apply_limit(tree: exp.Expr, profile: Profile) -> tuple[exp.Expr, str | None]:
    """Return (tree with outer LIMIT <= profile.max_rows + 1, human note or None).

    No LIMIT: add max_rows + 1 (the extra row detects truncation). LIMIT above max_rows + 1:
    clamp to max_rows + 1. A set operation is wrapped in a SELECT * FROM (...) with the limit.
    The input tree is not modified.
    """
    cap = profile.max_rows + 1
    out = tree.copy()
    note: str | None = None

    current = _limit_value(out)
    if current is None:
        if out.args.get("limit") is not None:
            # Not a plain number (the checker rejects that before it gets here): replace it.
            note = f"LIMIT replaced by {cap}"
            _set_limit(out, cap)
        elif not isinstance(out, exp.SetOperation):
            note = f"LIMIT added: {cap}"
            _set_limit(out, cap)
    elif current > cap:
        note = f"LIMIT clamped from {current} to {cap}"
        _set_limit(out, cap)

    if isinstance(out, exp.SetOperation):
        # The inner limit (if any) is kept; the outer one makes the cap hold for the whole result.
        wrapped = exp.Select().select(exp.Star()).from_(out.subquery(WRAP_ALIAS))
        _set_limit(wrapped, cap)
        return wrapped, note or f"LIMIT added: {cap}"
    return out, note


def render(tree: exp.Expr) -> str:
    """The one text the engine executes: duckdb dialect, comments dropped.

    Raises sqlglot's UnsupportedError when the DuckDB generator would silently drop something
    (a FOR UPDATE lock, for example). A silent drop is a rejection, not a rewrite.
    """
    return tree.sql(dialect="duckdb", comments=False, unsupported_level=ErrorLevel.RAISE)


def statement_hash(normalized_sql: str) -> str:
    return hashlib.sha256(normalized_sql.encode("utf-8")).hexdigest()[:8]
