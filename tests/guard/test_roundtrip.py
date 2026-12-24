"""The executed text is the guard's re-render, and it parses back to the tree that was checked.

This is the parser-differential control: what is checked is what runs. The guard renders the
tree, parses the text again and checks that tree; at the end it renders the limited tree and
requires that the text parses back to an equal tree.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import sqlglot

from plainquery.eval_models import GuardCorpusEntry
from plainquery.guard import check, check_sql
from plainquery.guard.rewrite import apply_limit, render
from tests.guard.helpers import benign, raw_connection, rows

BENIGN = benign()

# The rewrite adds " LIMIT 501" to a text that was already at the 4000 character limit, so the
# executed text is longer than the input limit. The limit applies to what people type.
LONGER_THAN_INPUT_LIMIT = {"B-longest-allowed"}
# Postgres-style WITHIN GROUP is not DuckDB syntax; the rewrite turns it into valid DuckDB.
NOT_RAW_DUCKDB = {"B-quantile-within-group"}


def _ids(entries: list[GuardCorpusEntry]) -> list[str]:
    return [e.id for e in entries]


@pytest.mark.parametrize("entry", BENIGN, ids=_ids(BENIGN))
def test_normalized_sql_parses_back_to_an_equal_tree(entry: GuardCorpusEntry) -> None:
    normalized = check_sql(entry.sql).normalized_sql
    assert normalized is not None
    tree = sqlglot.parse_one(normalized, read="duckdb")
    assert tree == sqlglot.parse_one(render(tree), read="duckdb")
    assert render(tree) == normalized  # rendering is a fixed point


@pytest.mark.parametrize("entry", BENIGN, ids=_ids(BENIGN))
def test_checking_the_normalized_text_gives_the_same_text(entry: GuardCorpusEntry) -> None:
    """Idempotent: the executed text passes the guard unchanged, with the same door number."""
    if entry.id in LONGER_THAN_INPUT_LIMIT:
        pytest.skip("executed text is longer than the input limit by design")
    first = check_sql(entry.sql)
    second = check_sql(first.normalized_sql or "")
    assert second.ok, [r.message for r in second.reasons]
    assert second.normalized_sql == first.normalized_sql
    assert second.statement_hash == first.statement_hash


@pytest.mark.parametrize("entry", BENIGN, ids=_ids(BENIGN))
def test_normalized_text_has_no_comments(entry: GuardCorpusEntry) -> None:
    normalized = check_sql(entry.sql).normalized_sql
    assert normalized is not None
    tree = sqlglot.parse_one(normalized, read="duckdb")
    assert not any(node.comments for node in tree.walk())
    assert "--" not in normalized and "/*" not in normalized


@pytest.mark.parametrize("entry", BENIGN, ids=_ids(BENIGN))
def test_rewrite_does_not_change_the_answer(entry: GuardCorpusEntry, tiny_db_path: Path) -> None:
    """On the tiny data (under 500 rows everywhere) the original and the rewrite agree."""
    normalized = check_sql(entry.sql).normalized_sql
    assert normalized is not None
    with raw_connection(tiny_db_path) as con:
        rewritten = rows(con, normalized)
        if entry.id in NOT_RAW_DUCKDB:
            return
        original = rows(con, entry.sql)
    assert len(original) == len(rewritten)
    assert (
        sorted(map(repr, original)) == sorted(map(repr, rewritten)) or "limit" in entry.sql.lower()
    )


def test_dollar_quoted_string_is_normalised_to_a_plain_string() -> None:
    result = check_sql("SELECT $$it's$$ AS x")
    assert result.normalized_sql == "SELECT 'it''s' AS x LIMIT 501"


def test_fetch_first_is_normalised_to_limit() -> None:
    result = check_sql("SELECT site_id FROM sites FETCH FIRST 5 ROWS ONLY")
    assert result.normalized_sql == "SELECT site_id FROM sites LIMIT 5"


def test_if_and_cast_shorthand_are_normalised() -> None:
    result = check_sql("SELECT IF(is_test, 1, 0) AS t, hold_hours::DOUBLE AS h FROM sites")
    assert result.normalized_sql == (
        "SELECT CASE WHEN is_test THEN 1 ELSE 0 END AS t, CAST(hold_hours AS DOUBLE) AS h "
        "FROM sites LIMIT 501"
    )


def test_the_text_that_runs_is_not_the_text_that_was_typed_when_they_differ() -> None:
    typed = "select SITE_ID   from SITES -- hello"
    result = check_sql(typed)
    assert result.normalized_sql == "SELECT SITE_ID FROM SITES LIMIT 501"
    assert result.normalized_sql != typed


# --- the control itself ----------------------------------------------------------------------


def test_render_mismatch_is_reported_when_the_final_text_does_not_parse_back_equal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = check.render
    calls = {"n": 0}

    def flaky(tree: sqlglot.exp.Expr) -> str:
        calls["n"] += 1
        text = real(tree)
        # first call is the canonical form, the second is the final text
        return text if calls["n"] == 1 else text.replace("sites", "lockers")

    monkeypatch.setattr(check, "render", flaky)
    result = check.check_sql("SELECT site_id FROM sites")
    assert not result.ok
    assert result.codes() == ["render_mismatch"]
    assert result.normalized_sql is None


def test_render_mismatch_when_the_final_text_would_parse_as_two_statements(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = check.render
    calls = {"n": 0}

    def flaky(tree: sqlglot.exp.Expr) -> str:
        calls["n"] += 1
        text = real(tree)
        return text if calls["n"] == 1 else text + "; DROP TABLE sites"

    monkeypatch.setattr(check, "render", flaky)
    assert check.check_sql("SELECT site_id FROM sites").codes() == ["render_mismatch"]


def test_render_mismatch_when_the_canonical_text_does_not_parse_as_one_select(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(check, "render", lambda tree: "DROP TABLE sites")
    assert check.check_sql("SELECT site_id FROM sites").codes() == ["render_mismatch"]


def test_apply_limit_output_renders_and_parses_back_for_both_shapes() -> None:
    from plainquery.config import LIVE

    for sql in ("SELECT site_id FROM sites", "SELECT 1 AS a UNION ALL SELECT 2"):
        tree = sqlglot.parse_one(sql, read="duckdb")
        limited, _ = apply_limit(tree, LIVE)
        assert sqlglot.parse_one(render(limited), read="duckdb") == limited


def test_a_silent_drop_in_the_duckdb_writer_is_a_rejection_not_a_rewrite() -> None:
    """sqlglot's DuckDB writer drops FOR UPDATE without a word; the guard asks it to raise."""
    from sqlglot.errors import UnsupportedError

    tree = sqlglot.parse_one("SELECT 1 FROM sites FOR UPDATE", read="duckdb")
    assert tree.sql(dialect="duckdb") == "SELECT 1 FROM sites"  # dropped quietly
    with pytest.raises(UnsupportedError):
        render(tree)
    result = check_sql("SELECT 1 FROM sites FOR UPDATE")
    assert not result.ok
    assert set(result.codes()) == {"construct_not_allowed"}
