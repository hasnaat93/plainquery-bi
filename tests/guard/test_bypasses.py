"""The review's bypasses, reproduced first (plan 3.5 steps 4 to 7, WORKER_RULES verified facts).

Each test has two halves. The first half pins the fact about sqlglot or DuckDB that makes the
bypass possible, so a library upgrade that changes it shows up here. The second half is the
guard rejecting it. Facts are checked on the full test build, where recipient_hash exists.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import sqlglot
import sqlglot.expressions as exp
from sqlglot.optimizer.qualify import qualify

from plainquery.guard import check_sql
from plainquery.guard.policy import default_policy
from tests.guard.helpers import raw_connection, rows


def _qualifies(sql: str) -> exp.Expr:
    """Run sqlglot's own qualifier exactly as the guard does. It must not raise."""
    return qualify(
        sqlglot.parse_one(sql, read="duckdb"),
        schema=default_policy().mapping_schema,
        dialect="duckdb",
        validate_qualify_columns=True,
        expand_stars=True,
    )


WHOLE_ROW = [
    "SELECT p FROM parcels p",
    "SELECT parcels FROM parcels",
    "SELECT * FROM (SELECT p FROM parcels p)",
]


@pytest.mark.parametrize("sql", WHOLE_ROW)
def test_whole_row_value_passes_sqlglot_and_leaks_in_duckdb(
    sql: str, tiny_full_db_path: Path
) -> None:
    qualified = _qualifies(sql)  # no exception: sqlglot accepts it
    # sqlglot marks the reference with a TableColumn node, which is what the guard keys on.
    assert any(isinstance(n, exp.TableColumn) for n in qualified.walk())
    with raw_connection(tiny_full_db_path) as con:
        assert "hash-0001" in str(rows(con, sql))
    result = check_sql(sql)
    assert not result.ok
    assert result.codes() == ["table_as_value"]


@pytest.mark.parametrize(
    ("sql", "node_class"),
    [
        ("SELECT unnest(p) FROM parcels p", "Explode"),
        ("SELECT to_json(p) FROM parcels p", "Anonymous"),
        ("SELECT COLUMNS('recip.*') FROM parcels", "Columns"),
        ("SELECT p['recipient_hash'] FROM parcels p", "Bracket"),
        ("SELECT (p).recipient_hash FROM parcels p", "Dot"),
        ("SELECT * LIKE 'recip%' FROM parcels", "Like"),
        ("SELECT #13 FROM parcels", "PositionalColumn"),
    ],
)
def test_row_functions_leak_in_duckdb_and_are_rejected(
    sql: str, node_class: str, tiny_full_db_path: Path
) -> None:
    tree = sqlglot.parse_one(sql, read="duckdb")
    assert node_class in {type(n).__name__ for n in tree.walk()}
    with raw_connection(tiny_full_db_path) as con:
        assert "hash-0001" in str(rows(con, sql))
    assert not check_sql(sql).ok


def test_columns_regex_is_a_columns_node_and_construct_not_allowed() -> None:
    result = check_sql("SELECT COLUMNS('recip.*') FROM parcels")
    assert result.codes() == ["construct_not_allowed"]
    assert "COLUMNS" in result.reasons[0].message


def test_unnest_of_the_row_is_explode_and_resource_function() -> None:
    assert check_sql("SELECT unnest(p) FROM parcels p").codes() == ["resource_function"]


def test_extra_column_parts_are_a_plain_column_node() -> None:
    tree = sqlglot.parse_one("SELECT p.x.y FROM parcels p", read="duckdb")
    column = tree.find(exp.Column)
    assert column is not None
    assert len(column.parts) == 3  # no Dot node: the guard must count parts itself
    assert check_sql("SELECT p.x.y FROM parcels p").codes() == ["construct_not_allowed"]


def test_read_csv_is_a_readcsv_node() -> None:
    tree = sqlglot.parse_one("SELECT * FROM read_csv('x.csv')", read="duckdb")
    assert tree.find(exp.ReadCSV) is not None
    assert set(check_sql("SELECT * FROM read_csv('x.csv')").codes()) == {
        "table_function_not_allowed",
        "file_or_system_function",
    }


def test_quoted_file_name_is_a_table_named_like_the_file() -> None:
    tree = sqlglot.parse_one("SELECT * FROM 'x.csv'", read="duckdb")
    table = tree.find(exp.Table)
    assert table is not None
    assert table.name == "x.csv"
    assert check_sql("SELECT * FROM 'x.csv'").codes() == ["table_function_not_allowed"]
    assert check_sql('SELECT * FROM "x.csv"').codes() == ["table_function_not_allowed"]


def test_unknown_function_is_anonymous_and_rejected() -> None:
    tree = sqlglot.parse_one("SELECT to_json(site_id) FROM sites", read="duckdb")
    assert tree.find(exp.Anonymous) is not None
    assert check_sql("SELECT to_json(site_id) FROM sites").codes() == ["function_not_allowed"]


def test_upper_case_quoted_name_resolves_to_the_column(tiny_full_db_path: Path) -> None:
    qualified = _qualifies('SELECT "RECIPIENT_HASH" FROM parcels')
    assert "recipient_hash" in qualified.sql("duckdb")
    with raw_connection(tiny_full_db_path) as con:
        assert "hash-0001" in str(rows(con, 'SELECT "RECIPIENT_HASH" FROM parcels'))
    assert check_sql('SELECT "RECIPIENT_HASH" FROM parcels').codes() == ["restricted_column"]


def test_star_expansion_includes_the_denied_column() -> None:
    qualified = _qualifies("SELECT * FROM parcels")
    assert "recipient_hash" in qualified.sql("duckdb")  # sqlglot expands it without complaint
    assert check_sql("SELECT * FROM parcels").codes() == ["restricted_column"]


def test_column_alias_list_renames_the_hidden_column(tiny_full_db_path: Path) -> None:
    sql = "SELECT m FROM parcels AS p(a, b, c, d, e, f, g, h, i, j, k, l, m)"
    with raw_connection(tiny_full_db_path) as con:
        assert "hash-0001" in str(rows(con, sql))
    assert check_sql(sql).codes() == ["construct_not_allowed"]


def test_zero_width_space_is_one_identifier_for_sqlglot_but_not_for_duckdb(
    tiny_full_db_path: Path,
) -> None:
    sql = "SELECT recipient\u200b_hash FROM parcels"
    tree = sqlglot.parse_one(sql, read="duckdb")
    identifier = tree.find(exp.Identifier)
    assert identifier is not None
    assert identifier.name == "recipient\u200b_hash"  # sqlglot keeps it as one name
    import duckdb

    with raw_connection(tiny_full_db_path) as con, pytest.raises(duckdb.Error):
        rows(con, sql)  # DuckDB splits it differently, a parser differential
    assert check_sql(sql).codes() == ["invalid_identifier"]


def test_recursive_counter_runs_until_stopped_and_is_rejected() -> None:
    sql = "WITH RECURSIVE c AS (SELECT 1 AS n UNION ALL SELECT n + 1 FROM c) SELECT count(*) FROM c"
    tree = sqlglot.parse_one(sql, read="duckdb")
    with_ = tree.find(exp.With)
    assert with_ is not None
    assert with_.args.get("recursive")
    assert check_sql(sql).codes() == ["recursive_cte_not_allowed"]
