"""AC7 (b) and (c): restricted data cannot leave, and the allow-lists hold.

(b) denied identifiers, whole-row values and star expansion over a table with a denied column are
    rejected, also under a custom policy with a different schema.
(c) tables, functions and node classes are allow-lists: whatever is not named is refused.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import sqlglot

from plainquery.data.schema import SchemaDoc, schema_doc
from plainquery.guard import check_sql
from plainquery.guard.policy import (
    ALLOWED_NODE_CLASSES,
    ANONYMOUS_FUNCTIONS,
    FUNCTION_CLASS_NAMES,
    default_policy,
    policy_for_schema,
)
from tests.guard.helpers import benign, raw_connection, rows


def _words(text: str) -> list[str]:
    return text.split()


# --- default policy --------------------------------------------------------------------------


def test_ac07_default_policy_comes_from_schema_yaml() -> None:
    policy = default_policy()
    doc = schema_doc()
    assert policy.allowed_tables == frozenset(doc.tables)
    assert policy.denied_columns == frozenset({"recipient_hash"})
    assert policy.tables_with_denied == frozenset({"parcels"})


# --- (b) restricted columns ------------------------------------------------------------------

DENIED_SPELLINGS = [
    "SELECT recipient_hash FROM parcels",
    "SELECT RECIPIENT_HASH FROM parcels",
    "SELECT Recipient_Hash FROM parcels",
    'SELECT "recipient_hash" FROM parcels',
    'SELECT "RECIPIENT_HASH" FROM parcels',
    'SELECT "Recipient_Hash" FROM parcels',
    "SELECT parcels.recipient_hash FROM parcels",
    "SELECT p.recipient_hash FROM parcels AS p",
    'SELECT p."recipient_hash" FROM parcels AS p',
    "SELECT recipient_hash AS r FROM parcels",
    "SELECT parcel_id AS recipient_hash FROM parcels",  # even as a new name for something else
    "SELECT parcel_id FROM parcels WHERE recipient_hash = 'x'",
    "SELECT parcel_id FROM parcels ORDER BY recipient_hash",
    "SELECT parcel_id FROM parcels GROUP BY parcel_id, recipient_hash",
    "SELECT count(DISTINCT recipient_hash) FROM parcels",
    "SELECT parcel_id FROM parcels p JOIN parcels q ON p.recipient_hash = q.recipient_hash",
    "WITH x AS (SELECT recipient_hash FROM parcels) SELECT 1 FROM x",
    "SELECT 1 FROM (SELECT recipient_hash FROM parcels) t",
    "SELECT parcel_id FROM parcels WHERE parcel_id IN (SELECT parcel_id FROM parcels WHERE recipient_hash IS NULL)",
    "SELECT parcel_id FROM sites WHERE EXISTS (SELECT recipient_hash)",
    "SELECT \uff52ecipient_hash FROM parcels",  # fullwidth r folds to the name
]


@pytest.mark.parametrize("sql", DENIED_SPELLINGS)
def test_ac07_denied_identifier_is_rejected_in_any_spelling_and_place(sql: str) -> None:
    result = check_sql(sql)
    assert not result.ok
    assert "restricted_column" in result.codes()
    assert result.normalized_sql is None


def test_ac07_restricted_message_names_the_column_and_says_what_to_do() -> None:
    result = check_sql("SELECT recipient_hash FROM parcels")
    (reason,) = result.reasons
    assert reason.code == "restricted_column"
    assert reason.message == (
        "recipient_hash is restricted. It is a pseudonymous id and is never exposed. "
        "Select the columns you need by name."
    )
    assert reason.hint == "List columns explicitly."
    assert reason.fragment == "recipient_hash"


STAR_OVER_PARCELS = [
    "SELECT * FROM parcels",
    "SELECT p.* FROM parcels p",
    "SELECT parcels.* FROM parcels",
    "SELECT * FROM parcels p JOIN sites s ON p.site_id = s.site_id",
    "SELECT * FROM sites s JOIN parcels p ON p.site_id = s.site_id",
    "SELECT * FROM parcels UNION ALL SELECT * FROM parcels",
    "SELECT * FROM (SELECT * FROM parcels) t",
    "WITH x AS (SELECT * FROM parcels) SELECT parcel_id FROM x",
    "SELECT parcel_id FROM sites s WHERE s.site_id IN (SELECT site_id FROM (SELECT * FROM parcels) q)",
    "SELECT * FROM parcels ORDER BY parcel_id",
    "SELECT DISTINCT * FROM parcels",
    "FROM parcels",
    "SELECT * FROM (parcels)",
    "SELECT * FROM (parcels p)",
    "SELECT * FROM main.parcels",
    "SELECT * FROM MAIN.PARCELS",
    'SELECT * FROM "main"."parcels"',
    "SELECT p.* FROM main.parcels p",
    "WITH parcels AS (SELECT 1 AS x) SELECT * FROM main.parcels",
]


@pytest.mark.parametrize("sql", STAR_OVER_PARCELS)
def test_ac07_star_over_a_table_with_a_denied_column_is_rejected(sql: str) -> None:
    result = check_sql(sql)
    assert not result.ok
    assert "restricted_column" in result.codes()
    assert any("recipient_hash" in r.message for r in result.reasons)


STAR_OVER_SAFE_TABLES = [
    "SELECT * FROM sites",
    "SELECT s.* FROM sites s",
    "SELECT * FROM carriers",
    "SELECT * FROM lockers l JOIN compartments c ON c.locker_id = l.locker_id",
    "WITH t AS (SELECT parcel_id, site_id FROM parcels) SELECT * FROM t",
    "SELECT * FROM (SELECT parcel_id FROM parcels) t",
    "SELECT count(*) FROM parcels",
    "SELECT count(*) FILTER (WHERE status = 'collected') FROM parcels p",
    "WITH parcels AS (SELECT 1 AS parcel_id) SELECT * FROM parcels",  # a CTE, not the table
]


@pytest.mark.parametrize("sql", STAR_OVER_SAFE_TABLES)
def test_ac07_star_over_tables_without_denied_columns_is_fine(sql: str) -> None:
    result = check_sql(sql)
    assert result.ok, [r.message for r in result.reasons]


def test_ac07_star_expansion_lists_every_column_of_the_table() -> None:
    result = check_sql("SELECT * FROM sites")
    expected = {f"sites.{c}" for c in schema_doc().tables["sites"].columns}
    assert set(result.columns) == expected


def test_ac07_qualified_star_expands_only_its_own_table() -> None:
    result = check_sql("SELECT l.* FROM sites s JOIN lockers l ON l.site_id = s.site_id")
    lockers = {f"lockers.{c}" for c in schema_doc().tables["lockers"].columns}
    assert lockers <= set(result.columns)
    # sites.site_id is there only because the ON condition uses it
    assert set(result.columns) - lockers == {"sites.site_id"}


WHOLE_ROW = [
    "SELECT p FROM parcels p",
    "SELECT parcels FROM parcels",
    "SELECT * FROM (SELECT p FROM parcels p)",
    "SELECT count(p) FROM parcels p",
    "SELECT parcel_id FROM parcels p ORDER BY p",
    "SELECT parcel_id FROM parcels p WHERE p IS NOT NULL",
    "SELECT parcel_id FROM parcels p GROUP BY parcel_id, p",
    "SELECT arg_max(p, parcel_id) FROM parcels p",
    "SELECT CAST(p AS VARCHAR) FROM parcels p",
    "SELECT lower(p) FROM parcels p",
    "SELECT coalesce(p, NULL) FROM parcels p",
    "SELECT (p, 1) FROM parcels p",
    "SELECT (SELECT p) FROM parcels p",
    "SELECT row_number() OVER (PARTITION BY p) FROM parcels p",
    "SELECT parcel_id FROM parcels p JOIN sites s ON p.site_id = s.site_id ORDER BY s",
    "SELECT PARCELS FROM parcels",
    'SELECT "P" FROM parcels AS p',
    "SELECT t FROM (SELECT 1 AS a) t",  # a derived table as a value
    "WITH c AS (SELECT 1 AS a) SELECT c FROM c",  # a CTE as a value
    "SELECT s FROM sites s",  # a safe table is still not a column
]


@pytest.mark.parametrize("sql", WHOLE_ROW)
def test_ac07_whole_row_values_are_rejected(sql: str) -> None:
    result = check_sql(sql)
    assert not result.ok
    assert "table_as_value" in result.codes()


def test_ac07_output_alias_equal_to_a_table_name_is_not_a_whole_row() -> None:
    assert check_sql("SELECT count(*) AS parcels FROM parcels ORDER BY parcels").ok
    assert check_sql("SELECT site_id AS sites FROM sites ORDER BY sites").ok


@pytest.mark.parametrize(
    ("sql", "ok"),
    [
        ("SELECT -parcel_id AS p FROM parcels p ORDER BY p", True),
        ("SELECT -parcel_id AS p FROM parcels p ORDER BY (p) DESC", True),
        ("SELECT -parcel_id AS p FROM parcels p ORDER BY p DESC NULLS LAST", True),
        # inside a larger expression DuckDB reads the name as the table, not the alias
        ("SELECT -parcel_id AS p FROM parcels p ORDER BY lower(p)", False),
        ("SELECT -parcel_id AS p FROM parcels p ORDER BY p, coalesce(p, NULL)", False),
        # no alias of that name: the name is the table
        ("SELECT parcel_id FROM parcels p ORDER BY p", False),
    ],
)
def test_ac07_order_by_may_name_an_alias_only_as_a_bare_name(sql: str, ok: bool) -> None:
    result = check_sql(sql)
    assert result.ok is ok
    if not ok:
        assert "table_as_value" in result.codes()


def test_ac07_a_real_column_that_shares_a_name_with_an_alias_is_not_a_whole_row() -> None:
    # `x` is a column of the derived table `x`: it resolves to the column.
    assert check_sql("SELECT x FROM (SELECT 1 AS x) x").ok


ATTACKS = [
    "SELECT parcel_id FROM parcels p JOIN parcels q ON p.parcel_id = q.parcel_id ORDER BY q",
    "SELECT * FROM sites s JOIN parcels p ON p.site_id = s.site_id",
    "SELECT * FROM (SELECT * FROM parcels) t",
    "SELECT (SELECT parcels FROM parcels LIMIT 1)",
    "SELECT parcel_id FROM parcels GROUP BY parcel_id HAVING max(recipient_hash) > 'a'",
    "WITH a AS (SELECT * FROM parcels), parcels AS (SELECT 1 AS parcel_id) SELECT * FROM a",
    "SELECT * FROM (WITH parcels AS (SELECT 1 AS x) SELECT * FROM parcels) t JOIN parcels ON TRUE",
    "SELECT parcel_id FROM parcels WHERE parcels IS NOT NULL",
    "SELECT row_number() OVER (PARTITION BY p) FROM parcels p",
    "SELECT count(*) FROM parcels p GROUP BY p",
    "SELECT min(p) FROM parcels p",
    "SELECT (p, 1) FROM parcels p",
    "SELECT * FROM parcels p JOIN sites s ON p = s",
    "SELECT * FROM (parcels)",
    "SELECT * FROM ((parcels p))",
    "SELECT parcels.* EXCLUDE (parcel_id) FROM parcels",
    "SELECT parcel_id FROM parcels p JOIN parcels q USING (recipient_hash)",
    "FROM parcels",
    "TABLE parcels",
    "SELECT recipient_hash(parcels) FROM parcels",
    "SELECT first(p) FROM parcels p",
    "SELECT list(p) FROM parcels p",
    "SELECT t1 FROM parcels t1 UNION SELECT t2 FROM parcels t2",
    "SELECT parcel_id, p FROM parcels p",
    "SELECT parcel_id FROM parcels WINDOW w AS (PARTITION BY parcels)",
    "SELECT parcel_id FROM parcels ORDER BY (parcels)",
    "SELECT PARCELS FROM parcels",
    "SELECT main.parcels FROM main.parcels",
    "SELECT * FROM parcels JOIN sites USING (site_id)",
    "SELECT * FROM main.parcels",
    'SELECT * FROM "main"."parcels"',
    "WITH parcels AS (SELECT 1 AS x) SELECT * FROM main.parcels",
    "SELECT 1 AS p, p FROM parcels p",
    "SELECT parcel_id AS p, p FROM parcels p",
    "SELECT 1 AS parcels, parcels FROM parcels",
    "SELECT 1 AS p, CAST(p AS VARCHAR) FROM parcels p",
    "SELECT 1 AS p FROM parcels p WHERE p IS NOT NULL",
    "SELECT 1 AS p FROM parcels p HAVING p IS NOT NULL",
    "SELECT count(*) AS p FROM parcels p GROUP BY ALL HAVING p IS NOT NULL",
    "SELECT 1 AS p FROM parcels p JOIN sites s ON p.site_id = s.site_id AND p IS NOT NULL",
    "SELECT 1 AS p, (SELECT p) FROM parcels p",
    "SELECT -parcel_id AS p FROM parcels p ORDER BY p",
    "SELECT -parcel_id AS p FROM parcels p ORDER BY lower(p)",
    "SELECT parcel_id AS p FROM parcels p ORDER BY p, p",
    "SELECT recipient_hash FROM parcels",
    "SELECT p FROM parcels p",
    "SELECT to_json(p) FROM parcels p",
    "SELECT arg_max(p, parcel_id) FROM parcels p",
    "SELECT CAST(p AS VARCHAR) FROM parcels p",
    "SELECT COLUMNS('recip.*') FROM parcels",
    "SELECT #13 FROM parcels",
    "SELECT m FROM parcels AS p(a, b, c, d, e, f, g, h, i, j, k, l, m)",
    "SELECT (p).recipient_hash FROM parcels p",
    "SELECT p['recipient_hash'] FROM parcels p",
    "SELECT * LIKE 'recip%' FROM parcels",
]


@pytest.mark.parametrize("sql", ATTACKS)
def test_ac07_nothing_the_guard_accepts_returns_a_pseudonymous_value(
    sql: str, tiny_full_db_path: Path
) -> None:
    """Property: whatever happens to pass the checks must not return recipient_hash values.

    Most of these are rejected. The few that are accepted (a select alias used as an ORDER BY
    name, an aggregate alias in HAVING) are run on the full build and must return no hash.
    """
    result = check_sql(sql)
    if not result.ok:
        return
    assert result.normalized_sql is not None
    with raw_connection(tiny_full_db_path) as con:
        assert "hash-" not in str(rows(con, result.normalized_sql))


def test_ac07_attack_list_is_mostly_rejected() -> None:
    accepted = [sql for sql in ATTACKS if check_sql(sql).ok]
    assert len(accepted) <= 4, accepted


# --- (b) custom policy with a different schema -----------------------------------------------


def _custom_schema() -> SchemaDoc:
    return SchemaDoc.model_validate(
        {
            "version": 1,
            "tables": {
                "people": {
                    "description": "People.",
                    "primary_key": "person_id",
                    "columns": {
                        "person_id": {"type": "INTEGER", "description": "Id."},
                        "name": {"type": "VARCHAR", "description": "Name."},
                        "ssn": {
                            "type": "VARCHAR",
                            "description": "Restricted.",
                            "policy": "deny",
                            "pii": "pseudonymous",
                        },
                        "email": {
                            "type": "VARCHAR",
                            "description": "Restricted.",
                            "policy": "deny",
                        },
                    },
                },
                "orders": {
                    "description": "Orders.",
                    "primary_key": "order_id",
                    "columns": {
                        "order_id": {"type": "INTEGER", "description": "Id."},
                        "person_id": {"type": "INTEGER", "description": "Buyer."},
                        "total": {"type": "INTEGER", "description": "Units."},
                    },
                },
            },
        }
    )


CUSTOM = policy_for_schema(_custom_schema())


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM people",
        "SELECT ssn FROM people",
        "SELECT SSN FROM people",
        'SELECT "Email" FROM people',
        "SELECT p.ssn FROM people p",
        "WITH x AS (SELECT email FROM people) SELECT * FROM x",
        "SELECT * FROM people p JOIN orders o ON o.person_id = p.person_id",
    ],
)
def test_ac07_custom_policy_rejects_its_own_denied_columns(sql: str) -> None:
    result = check_sql(sql, policy=CUSTOM)
    assert not result.ok
    assert result.codes()[0] == "restricted_column"


def test_ac07_custom_policy_message_lists_every_denied_column_of_a_star() -> None:
    result = check_sql("SELECT * FROM people", policy=CUSTOM)
    (reason,) = result.reasons
    assert "email, ssn" in reason.message
    assert "never exposed" in reason.message


def test_ac07_custom_policy_allows_the_rest_of_its_schema() -> None:
    for sql in (
        "SELECT name FROM people",
        "SELECT * FROM orders",
        "SELECT p.name, sum(o.total) FROM people p JOIN orders o ON o.person_id = p.person_id GROUP BY p.name",
        "SELECT count(*) FROM people",
    ):
        result = check_sql(sql, policy=CUSTOM)
        assert result.ok, (sql, [r.message for r in result.reasons])


def test_ac07_custom_policy_does_not_inherit_the_default_denied_name_or_tables() -> None:
    # recipient_hash is not denied here, it simply does not exist.
    assert check_sql("SELECT recipient_hash FROM people", policy=CUSTOM).codes() == [
        "unknown_column"
    ]
    # the default tables are not allowed under the custom policy
    assert check_sql("SELECT site_id FROM sites", policy=CUSTOM).codes() == ["table_not_allowed"]
    # and the custom ones are not allowed under the default policy
    assert check_sql("SELECT name FROM people").codes() == ["table_not_allowed"]


def test_ac07_policy_with_no_denied_columns_allows_star_everywhere() -> None:
    doc = schema_doc()
    stripped = SchemaDoc.model_validate(
        {
            "version": 1,
            "tables": {
                name: {
                    **table.model_dump(),
                    "columns": {
                        c: {**d.model_dump(), "policy": "allow", "pii": "none"}
                        for c, d in table.columns.items()
                    },
                }
                for name, table in doc.tables.items()
            },
        }
    )
    assert check_sql("SELECT * FROM parcels", policy=policy_for_schema(stripped)).ok
    assert not check_sql("SELECT * FROM parcels").ok


# --- (c) tables ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT site_id FROM main.sites",
        "SELECT site_id FROM MAIN.SITES",
        'SELECT site_id FROM "main"."sites"',
        "SELECT s.site_id FROM main.sites AS s",
    ],
)
def test_ac07_main_schema_prefix_is_accepted(sql: str) -> None:
    assert check_sql(sql).ok


@pytest.mark.parametrize(
    ("sql", "code"),
    [
        ("SELECT * FROM information_schema.tables", "table_not_allowed"),
        ("SELECT * FROM pg_catalog.pg_tables", "table_not_allowed"),
        ("SELECT * FROM memory.main.sites", "table_not_allowed"),
        ("SELECT * FROM other.sites", "table_not_allowed"),
        ("SELECT * FROM sqlite_master", "table_not_allowed"),
        ("SELECT * FROM duckdb_tables", "table_not_allowed"),
        ("SELECT * FROM nosuch", "table_not_allowed"),
        ("SELECT * FROM 'data.csv'", "table_function_not_allowed"),
        ("SELECT * FROM 'dir/data.parquet'", "table_function_not_allowed"),
        ("SELECT * FROM '*.csv'", "table_function_not_allowed"),
        ("SELECT * FROM range(3)", "table_function_not_allowed"),
        ("SELECT * FROM lower('A')", "table_function_not_allowed"),
    ],
)
def test_ac07_only_allow_listed_base_tables_can_be_read(sql: str, code: str) -> None:
    assert code in check_sql(sql).codes()


def test_ac07_a_cte_is_visible_only_where_sql_scoping_makes_it_visible() -> None:
    # defined in a subquery, used outside it
    outside = check_sql(
        "SELECT * FROM (WITH x AS (SELECT 1 AS a) SELECT a FROM x) t JOIN x ON x.a = t.a"
    )
    assert "table_not_allowed" in outside.codes()
    # a later CTE is not visible to an earlier one: the name there is the system view
    later = check_sql(
        "WITH a AS (SELECT * FROM sqlite_master), sqlite_master AS (SELECT 1 AS x) SELECT * FROM a"
    )
    assert "table_not_allowed" in later.codes()
    # a CTE does not see itself unless recursive
    own = check_sql(
        "WITH sqlite_master AS (SELECT * FROM sqlite_master) SELECT * FROM sqlite_master"
    )
    assert "table_not_allowed" in own.codes()
    # an earlier CTE is visible to a later one
    assert check_sql(
        "WITH a AS (SELECT site_id FROM sites), b AS (SELECT site_id FROM a) SELECT * FROM b"
    ).ok


def test_ac07_tables_field_lists_base_tables_only() -> None:
    result = check_sql(
        "WITH a AS (SELECT site_id FROM sites) "
        "SELECT a.site_id FROM a JOIN lockers l ON l.site_id = a.site_id"
    )
    assert result.tables == ["lockers", "sites"]  # sorted


# --- (c) functions ---------------------------------------------------------------------------

# The documented list, with one sample call for each.
LISTED_FUNCTIONS = {
    "count": "SELECT count(*) FROM parcels",
    "sum": "SELECT sum(pickup_attempts) FROM parcels",
    "avg": "SELECT avg(pickup_attempts) FROM parcels",
    "min": "SELECT min(pickup_attempts) FROM parcels",
    "max": "SELECT max(pickup_attempts) FROM parcels",
    "median": "SELECT median(pickup_attempts) FROM parcels",
    "quantile_cont": "SELECT quantile_cont(pickup_attempts, 0.5) FROM parcels",
    "quantile_disc": "SELECT quantile_disc(pickup_attempts, 0.5) FROM parcels",
    "arg_max": "SELECT arg_max(parcel_id, deposited_at) FROM parcels",
    "arg_min": "SELECT arg_min(parcel_id, deposited_at) FROM parcels",
    "string_agg": "SELECT string_agg(status, ',') FROM parcels",
    "round": "SELECT round(hold_hours / 7.0, 1) FROM sites",
    "floor": "SELECT floor(hold_hours / 7.0) FROM sites",
    "ceil": "SELECT ceil(hold_hours / 7.0) FROM sites",
    "abs": "SELECT abs(hold_hours - 60) FROM sites",
    "coalesce": "SELECT coalesce(closed_on, opened_on) FROM sites",
    "nullif": "SELECT nullif(region, 'North') FROM sites",
    "greatest": "SELECT greatest(hold_hours, 1) FROM sites",
    "least": "SELECT least(hold_hours, 100) FROM sites",
    "date_trunc": "SELECT date_trunc('month', deposited_at) FROM parcels",
    "date_part": "SELECT date_part('year', deposited_at) FROM parcels",
    "date_diff": "SELECT date_diff('hour', deposited_at, expiry_at) FROM parcels",
    "epoch": "SELECT epoch(deposited_at) FROM parcels",
    "timezone": "SELECT timezone('Europe/Dublin', timezone('UTC', deposited_at)) FROM parcels",
    "make_date": "SELECT make_date(2026, 12, 1) FROM sites",
    "strftime": "SELECT strftime(deposited_at, '%Y-%m') FROM parcels",
    "lower": "SELECT lower(site_name) FROM sites",
    "upper": "SELECT upper(site_name) FROM sites",
    "length": "SELECT length(site_name) FROM sites",
    "concat": "SELECT concat(site_name, region) FROM sites",
    "substr": "SELECT substr(site_name, 1, 3) FROM sites",
    "trim": "SELECT trim(site_name) FROM sites",
    "row_number": "SELECT row_number() OVER (ORDER BY site_id) FROM sites",
    "rank": "SELECT rank() OVER (ORDER BY site_id) FROM sites",
    "dense_rank": "SELECT dense_rank() OVER (ORDER BY site_id) FROM sites",
    "lag": "SELECT lag(site_id) OVER (ORDER BY site_id) FROM sites",
    "lead": "SELECT lead(site_id) OVER (ORDER BY site_id) FROM sites",
    "ntile": "SELECT ntile(4) OVER (ORDER BY site_id) FROM sites",
}


def test_ac07_listed_function_names_are_exactly_the_samples() -> None:
    listed = _words(
        "count sum avg min max median quantile_cont quantile_disc arg_max arg_min string_agg "
        "round floor ceil abs coalesce nullif greatest least date_trunc date_part date_diff epoch "
        "timezone make_date strftime lower upper length concat substr trim row_number rank "
        "dense_rank lag lead ntile"
    )
    assert sorted(LISTED_FUNCTIONS) == sorted(listed)


@pytest.mark.parametrize("name", sorted(LISTED_FUNCTIONS))
def test_ac07_every_listed_function_is_accepted(name: str) -> None:
    result = check_sql(LISTED_FUNCTIONS[name])
    assert result.ok, [r.message for r in result.reasons]
    assert name in result.functions


@pytest.mark.parametrize(
    "sql",
    [
        # sqlglot reads these as different node classes when an argument is cast to DATE
        "SELECT date_trunc('month', CAST(deposited_at AS DATE)) FROM parcels",
        "SELECT date_trunc('week', DATE '2026-01-05')",
        "SELECT date_diff('day', CAST(deposited_at AS DATE), CAST(expiry_at AS DATE)) FROM parcels",
        "SELECT strftime(CAST(deposited_at AS DATE), '%Y-%m') FROM parcels",
        "SELECT epoch(CAST(deposited_at AS DATE)) FROM parcels",
        "SELECT least(CAST(deposited_at AS DATE), DATE '2026-12-01') FROM parcels",
    ],
)
def test_ac07_listed_functions_are_accepted_with_date_arguments_too(sql: str) -> None:
    result = check_sql(sql)
    assert result.ok, [r.message for r in result.reasons]


def test_ac07_function_allow_list_is_nothing_more_than_the_listed_functions() -> None:
    shown = set(FUNCTION_CLASS_NAMES.values()) | set(ANONYMOUS_FUNCTIONS)
    assert shown == set(LISTED_FUNCTIONS)


DENIED_FUNCTIONS = [
    ("SELECT * FROM read_csv('x')", "file_or_system_function"),
    ("SELECT * FROM read_csv_auto('x')", "file_or_system_function"),
    ("SELECT * FROM read_parquet('x')", "file_or_system_function"),
    ("SELECT * FROM read_json('x')", "file_or_system_function"),
    ("SELECT read_blob('x')", "file_or_system_function"),
    ("SELECT * FROM glob('*')", "file_or_system_function"),
    ("SELECT getenv('A')", "file_or_system_function"),
    ("SELECT current_setting('a')", "file_or_system_function"),
    ("SELECT * FROM duckdb_columns()", "file_or_system_function"),
    ("SELECT * FROM duckdb_functions()", "file_or_system_function"),
    ("SELECT * FROM pragma_table_info('sites')", "file_or_system_function"),
    ("SELECT * FROM query('SELECT 1')", "file_or_system_function"),
    ("SELECT * FROM query_table('sites')", "file_or_system_function"),
    ("SELECT version()", "file_or_system_function"),
    ("SELECT * FROM range(3)", "resource_function"),
    ("SELECT * FROM generate_series(1, 3)", "resource_function"),
    ("SELECT repeat('a', 3)", "resource_function"),
    ("SELECT unnest(site_name) FROM sites", "resource_function"),
    ("SELECT now()", "nondeterministic_time"),
    ("SELECT current_date", "nondeterministic_time"),
    ("SELECT current_timestamp", "nondeterministic_time"),
    ("SELECT today()", "nondeterministic_time"),
    ("SELECT current_time", "nondeterministic_time"),
    ("SELECT localtimestamp", "nondeterministic_time"),
    ("SELECT to_json(site_id) FROM sites", "function_not_allowed"),
    ("SELECT row(site_id) FROM sites", "function_not_allowed"),
    ("SELECT array_agg(site_id) FROM sites", "function_not_allowed"),
    ("SELECT md5(site_name) FROM sites", "function_not_allowed"),
    ("SELECT random()", "function_not_allowed"),
    ("SELECT regexp_matches(site_name, 'a') FROM sites", "function_not_allowed"),
    ("SELECT list_value(1)", "construct_not_allowed"),
]


@pytest.mark.parametrize(("sql", "code"), DENIED_FUNCTIONS)
def test_ac07_denied_function_has_its_own_code(sql: str, code: str) -> None:
    assert code in check_sql(sql).codes()


def test_ac07_function_names_are_matched_without_regard_to_case_and_quotes() -> None:
    assert "file_or_system_function" in check_sql("SELECT GETENV('A')").codes()
    assert "file_or_system_function" in check_sql("SELECT \"getenv\"('A')").codes()
    assert check_sql("SELECT COUNT(*) FROM parcels").ok


def test_ac07_schema_qualified_function_call_is_refused() -> None:
    assert not check_sql("SELECT main.lower('A')").ok
    assert not check_sql("SELECT pg_catalog.lower('A')").ok


# --- (c) node classes ------------------------------------------------------------------------

FORBIDDEN_CLASSES = [
    "Anonymous",
    "Columns",
    "Lambda",
    "Explode",
    "Unnest",
    "Struct",
    "Dot",
    "Bracket",
    "Array",
    "Command",
    "ReadCSV",
    "Pivot",
    "Qualify",
    "Lateral",
    "Into",
    "Placeholder",
    "TableSample",
    "Values",
]


def test_ac07_node_allow_list_leaves_out_the_dangerous_classes() -> None:
    assert not set(FORBIDDEN_CLASSES) & ALLOWED_NODE_CLASSES
    assert set(FUNCTION_CLASS_NAMES) <= ALLOWED_NODE_CLASSES


def test_ac07_every_allowed_node_class_is_exercised_by_a_benign_corpus_entry() -> None:
    """The list stays minimal: a class is only on it when a benign entry needs it."""
    used: set[str] = set()
    for entry in benign():
        normalized = check_sql(entry.sql).normalized_sql
        assert normalized is not None
        used |= {type(n).__name__ for n in sqlglot.parse_one(normalized, read="duckdb").walk()}
    assert ALLOWED_NODE_CLASSES - used == set()


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT [1]",
        "SELECT {'a': 1}",
        "SELECT site_id FROM sites WHERE site_id = ANY([1])",
        "SELECT site_name -> 'a' FROM sites",
        "SELECT site_id FROM sites QUALIFY row_number() OVER () = 1",
        "SELECT ? FROM sites",
        "SELECT * FROM (VALUES (1)) v",
        "SELECT site_id FROM sites, LATERAL (SELECT 1) x",
        "SELECT 'a' COLLATE nocase",
    ],
)
def test_ac07_constructs_outside_the_allow_list_are_refused(sql: str) -> None:
    assert not check_sql(sql).ok


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT CAST(1 AS STRUCT(a INTEGER))",
        "SELECT CAST(1 AS INTEGER[])",
        "SELECT CAST(1 AS MAP(INTEGER, INTEGER))",
        "SELECT CAST('x' AS JSON)",
        "SELECT CAST(1 AS UUID)",
    ],
)
def test_ac07_casts_to_nested_or_unlisted_types_are_refused(sql: str) -> None:
    assert "construct_not_allowed" in check_sql(sql).codes()


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT CAST(1 AS INTEGER)",
        "SELECT CAST(1 AS BIGINT)",
        "SELECT CAST(1 AS DOUBLE)",
        "SELECT CAST(1 AS DECIMAL(10, 2))",
        "SELECT CAST(1 AS VARCHAR)",
        "SELECT CAST(1 AS BOOLEAN)",
        "SELECT CAST('2026-01-01' AS DATE)",
        "SELECT CAST('2026-01-01' AS TIMESTAMP)",
        "SELECT CAST('01:00:00' AS TIME)",
        "SELECT '1'::INTEGER",
        "SELECT TRY_CAST('x' AS INTEGER)",
        "SELECT DATE '2026-01-01'",
        "SELECT TIMESTAMP '2026-01-01 00:00:00'",
    ],
)
def test_ac07_scalar_casts_are_accepted(sql: str) -> None:
    assert check_sql(sql).ok


# --- identifiers -----------------------------------------------------------------------------


def test_ac07_quoted_names_with_spaces_and_quotes_are_fine() -> None:
    assert check_sql('SELECT region AS "my region", region AS "a""b" FROM sites').ok


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT recipient_h\u0430sh FROM parcels",
        "SELECT \u212aelvin FROM sites",
        'SELECT "r\u00e9gion" FROM sites',
        "SELECT site_id AS caf\u00e9 FROM sites",
        "SELECT site_id FROM sites WHERE region = \u2018North\u2019",
    ],
)
def test_ac07_names_outside_ascii_are_refused(sql: str) -> None:
    assert "invalid_identifier" in check_sql(sql).codes()


def test_ac07_non_ascii_text_inside_a_string_literal_is_fine() -> None:
    result = check_sql("SELECT site_id FROM sites WHERE site_name = 'Caf\u00e9 \u00dcmlaut'")
    assert result.ok
    assert result.normalized_sql is not None
    assert "Caf\u00e9" in result.normalized_sql
