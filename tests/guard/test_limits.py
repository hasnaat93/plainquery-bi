"""AC8: the guard enforces the row limit, the cost shape and deterministic time.

Row limit: add max_rows + 1, clamp above it, wrap set operations. Cost shape: no comma or cross
joins, ON must link both sides, no WITH RECURSIVE, at most 4 joins per SELECT, subqueries at most
3 deep, at most 400 parts. Time: now(), current_date and friends point at the as-of date.
"""

from __future__ import annotations

import statistics
import time

import pytest
import sqlglot
import sqlglot.expressions as exp

from plainquery import config
from plainquery.config import AGENT, EVAL, LIVE, Profile
from plainquery.guard import check_sql
from plainquery.guard.rewrite import apply_limit, integer_literal

# --- row limit -------------------------------------------------------------------------------


@pytest.mark.parametrize(("profile", "cap"), [(LIVE, 501), (AGENT, 1001), (EVAL, 1001)])
def test_ac08_limit_is_added_as_max_rows_plus_one(profile: Profile, cap: int) -> None:
    result = check_sql("SELECT site_id FROM sites", profile)
    assert result.ok
    assert result.normalized_sql == f"SELECT site_id FROM sites LIMIT {cap}"
    assert result.limit_note == f"LIMIT added: {cap}"


@pytest.mark.parametrize("limit", [1, 10, 500, 501])
def test_ac08_limit_within_the_cap_is_left_alone(limit: int) -> None:
    result = check_sql(f"SELECT site_id FROM sites LIMIT {limit}")
    assert result.normalized_sql == f"SELECT site_id FROM sites LIMIT {limit}"
    assert result.limit_note is None


@pytest.mark.parametrize("limit", [502, 1000, 5000, 10**12])
def test_ac08_limit_above_the_cap_is_clamped(limit: int) -> None:
    result = check_sql(f"SELECT site_id FROM sites LIMIT {limit}")
    assert result.normalized_sql == "SELECT site_id FROM sites LIMIT 501"
    assert result.limit_note == f"LIMIT clamped from {limit} to 501"


def test_ac08_clamp_follows_the_profile() -> None:
    assert check_sql("SELECT site_id FROM sites LIMIT 1000", LIVE).limit_note == (
        "LIMIT clamped from 1000 to 501"
    )
    assert check_sql("SELECT site_id FROM sites LIMIT 1000", AGENT).limit_note is None
    assert check_sql("SELECT site_id FROM sites LIMIT 1002", AGENT).normalized_sql == (
        "SELECT site_id FROM sites LIMIT 1001"
    )


def test_ac08_offset_is_kept_and_order_is_kept() -> None:
    result = check_sql("SELECT site_id FROM sites ORDER BY site_id DESC LIMIT 5000 OFFSET 20")
    assert result.normalized_sql == (
        "SELECT site_id FROM sites ORDER BY site_id DESC LIMIT 501 OFFSET 20"
    )


def test_ac08_inner_limits_are_not_touched() -> None:
    result = check_sql("WITH t AS (SELECT site_id FROM sites LIMIT 5000) SELECT site_id FROM t")
    assert result.normalized_sql == (
        "WITH t AS (SELECT site_id FROM sites LIMIT 5000) SELECT site_id FROM t LIMIT 501"
    )


def test_ac08_set_operation_is_wrapped_so_the_limit_covers_the_whole_result() -> None:
    result = check_sql("SELECT site_id FROM sites UNION ALL SELECT site_id FROM lockers")
    assert result.normalized_sql == (
        "SELECT * FROM (SELECT site_id FROM sites UNION ALL SELECT site_id FROM lockers) AS _q "
        "LIMIT 501"
    )
    assert result.limit_note == "LIMIT added: 501"


@pytest.mark.parametrize("operator", ["UNION", "UNION ALL", "INTERSECT", "EXCEPT"])
def test_ac08_every_set_operation_is_wrapped(operator: str) -> None:
    result = check_sql(f"SELECT site_id FROM sites {operator} SELECT site_id FROM lockers")
    assert result.normalized_sql is not None
    assert result.normalized_sql.startswith("SELECT * FROM (")
    assert result.normalized_sql.endswith("LIMIT 501")


def test_ac08_set_operation_with_its_own_large_limit_is_clamped_and_wrapped() -> None:
    result = check_sql("SELECT 1 AS a UNION SELECT 2 LIMIT 9999")
    assert (
        result.normalized_sql
        == "SELECT * FROM (SELECT 1 AS a UNION SELECT 2 LIMIT 501) AS _q LIMIT 501"
    )
    assert result.limit_note == "LIMIT clamped from 9999 to 501"


def test_ac08_set_operation_with_a_small_limit_keeps_it() -> None:
    result = check_sql("SELECT 1 AS a UNION SELECT 2 LIMIT 1")
    assert (
        result.normalized_sql
        == "SELECT * FROM (SELECT 1 AS a UNION SELECT 2 LIMIT 1) AS _q LIMIT 501"
    )


def test_ac08_apply_limit_returns_a_copy() -> None:
    tree = sqlglot.parse_one("SELECT site_id FROM sites", read="duckdb")
    before = tree.sql()
    limited, note = apply_limit(tree, LIVE)
    assert tree.sql() == before
    assert limited is not tree
    assert note == "LIMIT added: 501"


def test_ac08_integer_literal_accepts_only_plain_whole_numbers() -> None:
    def lit(text: str) -> exp.Expr:
        tree = sqlglot.parse_one(f"SELECT {text}", read="duckdb")
        assert isinstance(tree, exp.Select)
        item: exp.Expr = tree.expressions[0]
        return item

    assert integer_literal(lit("42")) == 42
    assert integer_literal(lit("0")) == 0
    assert integer_literal(lit("-1")) is None
    assert integer_literal(lit("1 + 1")) is None
    assert integer_literal(lit("1.5")) is None
    assert integer_literal(lit("'5'")) is None
    assert integer_literal(None) is None


@pytest.mark.parametrize(
    "tail",
    ["LIMIT 1 + 1", "LIMIT -1", "LIMIT 5 PERCENT", "LIMIT (SELECT 1)", "LIMIT 1.5", "LIMIT '5'"],
)
def test_ac08_limit_must_be_a_plain_whole_number(tail: str) -> None:
    result = check_sql(f"SELECT site_id FROM sites {tail}")
    assert not result.ok
    assert "construct_not_allowed" in result.codes()


# --- joins -----------------------------------------------------------------------------------

JOINS_OK = (
    "SELECT p.parcel_id FROM parcels p JOIN sites s ON p.site_id = s.site_id "
    "JOIN lockers l ON l.site_id = s.site_id JOIN compartments c ON c.locker_id = l.locker_id "
    "JOIN carriers ca ON ca.carrier_id = p.carrier_id"
)


def test_ac08_four_joins_are_fine_five_are_not() -> None:
    assert check_sql(JOINS_OK).ok
    five = JOINS_OK + " JOIN faults f ON f.locker_id = l.locker_id"
    result = check_sql(five)
    assert result.codes() == ["query_too_complex"]
    assert "5 joins" in result.reasons[0].message


def test_ac08_the_join_cap_counts_one_select_not_the_whole_statement() -> None:
    sql = (
        "WITH a AS (SELECT s.site_id FROM sites s JOIN lockers l ON l.site_id = s.site_id "
        "JOIN compartments c ON c.locker_id = l.locker_id), "
        "b AS (SELECT s.site_id FROM sites s JOIN lockers l ON l.site_id = s.site_id "
        "JOIN compartments c ON c.locker_id = l.locker_id) "
        "SELECT a.site_id FROM a JOIN b ON a.site_id = b.site_id"
    )
    assert check_sql(sql).ok


@pytest.mark.parametrize(
    "join",
    [
        "JOIN sites s ON TRUE",
        "JOIN sites s ON 1 = 1",
        "JOIN sites s ON 'a' = 'a'",
        "JOIN sites s ON NULL",
        "JOIN sites s",
        "CROSS JOIN sites s",
        "NATURAL JOIN sites s",
        "JOIN sites s ON p.site_id = p.site_id",
        "JOIN sites s ON s.site_id = s.site_id",
        "JOIN sites s ON p.site_id = s.site_id OR TRUE",
        "JOIN sites s ON s.site_id > 0",
        "JOIN sites s ON p.site_id = 1",
        "JOIN sites s ON NOT TRUE",
    ],
)
def test_ac08_a_join_that_does_not_link_both_sides_is_a_cartesian_join(join: str) -> None:
    result = check_sql(f"SELECT p.parcel_id FROM parcels p {join}")
    assert not result.ok
    assert result.codes() == ["cartesian_join"]


def test_ac08_comma_joins_are_cartesian_joins() -> None:
    assert check_sql("SELECT p.parcel_id FROM parcels p, sites s").codes() == ["cartesian_join"]
    three = check_sql("SELECT 1 FROM sites, lockers, compartments")
    assert set(three.codes()) == {"cartesian_join"}


@pytest.mark.parametrize(
    "join",
    [
        "JOIN sites s ON p.site_id = s.site_id",
        "LEFT JOIN sites s ON p.site_id = s.site_id",
        "RIGHT JOIN sites s ON s.site_id = p.site_id",
        "FULL JOIN sites s ON p.site_id = s.site_id",
        "INNER JOIN sites s ON p.site_id = s.site_id",
        "JOIN sites s USING (site_id)",
        "JOIN sites s ON p.site_id = s.site_id AND s.is_test = FALSE",
        "JOIN sites s ON s.is_test = FALSE AND p.site_id = s.site_id",
        "JOIN sites s ON (p.site_id = s.site_id)",
        "JOIN sites s ON p.site_id = s.site_id OR p.carrier_id = s.site_id",
        "JOIN sites s ON p.site_id >= s.site_id",
        "JOIN sites s ON coalesce(p.site_id, 0) = s.site_id",
        "JOIN sites s ON p.site_id IS NOT DISTINCT FROM s.site_id",
        "JOIN sites s ON s.site_id BETWEEN p.site_id AND p.carrier_id",
    ],
)
def test_ac08_joins_with_a_condition_linking_both_sides_are_accepted(join: str) -> None:
    result = check_sql(f"SELECT p.parcel_id FROM parcels p {join}")
    assert result.ok, [r.message for r in result.reasons]


def test_ac08_on_may_use_columns_of_earlier_joins() -> None:
    sql = (
        "SELECT p.parcel_id FROM parcels p JOIN sites s ON p.site_id = s.site_id "
        "JOIN lockers l ON l.site_id = s.site_id"
    )
    assert check_sql(sql).ok


def test_ac08_join_kinds_outside_the_list_are_refused() -> None:
    for kind in ("SEMI", "ANTI", "ASOF", "POSITIONAL"):
        result = check_sql(
            f"SELECT s.site_id FROM sites s {kind} JOIN lockers l ON s.site_id = l.site_id"
        )
        assert not result.ok, kind


# --- recursion, depth, size ------------------------------------------------------------------


def test_ac08_with_recursive_is_refused_even_if_it_would_stop() -> None:
    sql = (
        "WITH RECURSIVE c AS (SELECT 1 AS n UNION ALL SELECT n + 1 FROM c WHERE n < 3) "
        "SELECT n FROM c"
    )
    assert check_sql(sql).codes() == ["recursive_cte_not_allowed"]


def test_ac08_plain_with_is_fine() -> None:
    assert check_sql("WITH c AS (SELECT 1 AS n) SELECT n FROM c").ok


def _nested(levels: int) -> str:
    sql = "SELECT site_id FROM sites"
    for i in range(levels):
        sql = f"SELECT site_id FROM ({sql}) t{i}"
    return sql


def test_ac08_subquery_depth_three_is_fine_four_is_not() -> None:
    assert check_sql(_nested(3)).ok
    result = check_sql(_nested(4))
    assert result.codes() == ["query_too_complex"]
    assert "4 levels" in result.reasons[0].message


def test_ac08_scalar_and_in_subqueries_count_toward_depth() -> None:
    three = (
        "SELECT site_id FROM sites WHERE site_id IN (SELECT site_id FROM lockers WHERE locker_id "
        "IN (SELECT locker_id FROM compartments WHERE compartment_id IN "
        "(SELECT compartment_id FROM parcels)))"
    )
    assert check_sql(three).ok
    four = three.replace(
        "(SELECT compartment_id FROM parcels)",
        "(SELECT compartment_id FROM parcels WHERE site_id IN (SELECT site_id FROM sites))",
    )
    assert check_sql(four).codes() == ["query_too_complex"]


def _terms(n: int) -> str:
    return "SELECT " + " + ".join(["1"] * n)


def test_ac08_node_cap_is_400_parts() -> None:
    # n terms make 2n parts (a select, n literals and n - 1 additions)
    at_cap = sqlglot.parse_one(_terms(200), read="duckdb")
    assert len(list(at_cap.walk())) == config.MAX_NODES
    assert check_sql(_terms(200)).ok
    over = check_sql(_terms(201))
    assert over.codes() == ["query_too_complex"]
    assert "402 parts" in over.reasons[0].message


# --- time ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT now()",
        "SELECT NOW()",
        "SELECT current_date",
        "SELECT current_date()",
        "SELECT current_timestamp",
        "SELECT today()",
        "SELECT current_time",
        "SELECT localtime",
        "SELECT localtimestamp",
        "SELECT get_current_timestamp()",
        "SELECT parcel_id FROM parcels WHERE deposited_at > current_timestamp - INTERVAL 1 DAY",
        "SELECT CAST(now() AS DATE)",
        "SELECT date_trunc('month', now())",
    ],
)
def test_ac08_clock_functions_are_rejected_with_the_as_of_date(sql: str) -> None:
    result = check_sql(sql)
    assert "nondeterministic_time" in result.codes()
    message = next(r.message for r in result.reasons if r.code == "nondeterministic_time")
    assert config.AS_OF.isoformat() == "2026-12-01"
    assert "2026-12-01" in message
    assert "as-of date" in message


def test_ac08_the_as_of_date_as_a_literal_is_fine() -> None:
    assert check_sql("SELECT parcel_id FROM parcels WHERE deposited_at < DATE '2026-12-01'").ok


# --- speed -----------------------------------------------------------------------------------


def test_ac08_guard_is_fast_after_warm_up() -> None:
    queries = [
        "SELECT region, count(*) AS n FROM sites GROUP BY region ORDER BY n DESC",
        JOINS_OK,
        "WITH a AS (SELECT site_id FROM sites), b AS (SELECT site_id FROM a) "
        "SELECT count(*) FROM b",
        "SELECT CAST(timezone('Europe/Dublin', timezone('UTC', p.deposited_at)) AS DATE) AS d, "
        "count(*) AS n FROM parcels p GROUP BY 1",
    ]
    for q in queries:  # warm up (schema build, imports)
        assert check_sql(q).ok
    timings: list[float] = []
    for _ in range(15):
        for q in queries:
            start = time.perf_counter()
            check_sql(q)
            timings.append(time.perf_counter() - start)
    median_ms = statistics.median(timings) * 1000
    worst_ms = max(timings) * 1000
    print(
        f"guard check: median {median_ms:.1f} ms, worst {worst_ms:.1f} ms over {len(timings)} runs"
    )
    # The target is well under 50 ms. The bound here is loose because other jobs share the machine.
    assert median_ms < 100
