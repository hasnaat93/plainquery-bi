"""Reasons: all are collected, messages are for people, and the statement hash is stable."""

from __future__ import annotations

import hashlib
import random
import re

import pytest

from plainquery.guard import GuardResult, check_sql
from plainquery.guard.reasons import ReasonCode
from tests.guard.helpers import load_corpus

# --- collection ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        (
            "SELECT recipient_hash, now() FROM parcels p, sites s",
            {"restricted_column", "nondeterministic_time", "cartesian_join"},
        ),
        (
            "SELECT x FROM parcels, nosuch WHERE y = now()",
            {"table_not_allowed", "cartesian_join", "nondeterministic_time"},
        ),
        ("SELECT recipient_hash, nosuch FROM parcels", {"restricted_column", "unknown_column"}),
        (
            "SELECT * FROM parcels p JOIN sites s ON TRUE",
            {"restricted_column", "cartesian_join"},
        ),
        (
            "SELECT getenv('A'), repeat('a', 9), now(), random() FROM sites",
            {
                "file_or_system_function",
                "resource_function",
                "nondeterministic_time",
                "function_not_allowed",
            },
        ),
        ("SELECT p FROM parcels p, sites", {"cartesian_join", "table_as_value"}),
    ],
)
def test_ac06_all_reasons_are_collected_not_just_the_first(sql: str, expected: set[str]) -> None:
    result = check_sql(sql)
    assert not result.ok
    assert set(result.codes()) == expected


def test_ac06_every_unknown_column_is_listed() -> None:
    result = check_sql("SELECT a, b, c FROM sites")
    assert result.codes() == ["unknown_column"] * 3
    assert {r.fragment for r in result.reasons} == {'"a"', '"b"', '"c"'}


def test_ac06_unknown_column_suggests_a_close_name() -> None:
    result = check_sql("SELECT regoin FROM sites")
    (reason,) = result.reasons
    assert reason.hint == "Did you mean region?"


def test_ac06_ambiguous_column_names_the_tables() -> None:
    result = check_sql("SELECT site_id FROM parcels p JOIN sites s ON p.site_id = s.site_id")
    (reason,) = result.reasons
    assert reason.code == "ambiguous_column"
    assert "p, s" in reason.message
    assert "table.column" in reason.message


def test_ac06_no_qualification_noise_after_a_structure_problem() -> None:
    # The unknown column is not reported while the clock function blocks the analysis.
    assert check_sql("SELECT nosuch, now() FROM sites").codes() == ["nondeterministic_time"]


def test_ac06_same_problem_is_reported_once() -> None:
    result = check_sql("SELECT now(), now() FROM sites")
    assert result.codes() == ["nondeterministic_time"]
    keys = [(r.code, r.message, r.fragment) for r in result.reasons]
    assert len(keys) == len(set(keys))


# --- messages --------------------------------------------------------------------------------


def test_ac06_messages_are_plain_text_for_a_person() -> None:
    ansi = re.compile(r"\x1b")
    for entry in load_corpus().entries:
        for reason in check_sql(entry.sql).reasons:
            assert reason.message.strip(), entry.id
            assert not ansi.search(reason.message), entry.id
            assert "Traceback" not in reason.message, entry.id
            assert "C:\\" not in reason.message and "/home/" not in reason.message, entry.id
            assert len(reason.message) <= 400, entry.id
            assert "\n" not in reason.message, entry.id
            if reason.fragment is not None:
                assert len(reason.fragment) <= 83, entry.id


def test_ac06_parse_error_says_where_and_has_no_terminal_codes() -> None:
    result = check_sql("SELECT FROM WHERE")
    (reason,) = result.reasons
    assert reason.code == "parse_error"
    assert "line 1" in reason.message
    assert "\x1b" not in reason.message


def test_ac06_statement_message_names_the_keyword() -> None:
    for sql, word in [
        ("DROP TABLE sites", "DROP"),
        ("DELETE FROM sites", "DELETE"),
        ("COPY sites TO 'x.csv'", "COPY"),
        ("ATTACH 'a.db'", "ATTACH"),
        ("PRAGMA database_list", "PRAGMA"),
        ("INSTALL httpfs", "INSTALL"),
        ("SET threads = 1", "SET"),
    ]:
        (reason,) = check_sql(sql).reasons
        assert reason.code == "statement_not_allowed"
        assert word in reason.message, sql


def test_ac06_messages_for_the_named_denials() -> None:
    file_msg = check_sql("SELECT getenv('A')").reasons[0].message
    assert "reads files or system settings" in file_msg
    res_msg = check_sql("SELECT repeat('a', 9)").reasons[0].message
    assert "very large results" in res_msg
    time_msg = check_sql("SELECT now()").reasons[0].message
    assert "2026-12-01" in time_msg


def test_ac06_function_not_allowed_lists_what_is_allowed() -> None:
    (reason,) = check_sql("SELECT md5('a')").reasons
    assert reason.code == "function_not_allowed"
    assert reason.hint is not None
    assert "quantile_cont" in reason.hint
    assert "timezone" in reason.hint


def test_ac06_table_message_lists_the_tables() -> None:
    (reason,) = check_sql("SELECT * FROM nosuch").reasons
    assert "parcels" in reason.message and "sites" in reason.message


def test_ac06_whole_row_message_tells_what_to_do() -> None:
    (reason,) = check_sql("SELECT p FROM parcels p").reasons
    assert reason.code == "table_as_value"
    assert "Select columns by name, not a whole table row." in reason.message


# --- fields ----------------------------------------------------------------------------------


def test_ac06_tables_columns_functions_are_filled() -> None:
    result = check_sql(
        "SELECT s.region, count(*) AS n, median(p.pickup_attempts) AS m "
        "FROM parcels p JOIN sites s ON p.site_id = s.site_id GROUP BY s.region"
    )
    assert result.ok
    assert result.tables == ["parcels", "sites"]
    assert result.columns == [
        "parcels.pickup_attempts",
        "parcels.site_id",
        "sites.region",
        "sites.site_id",
    ]
    assert result.functions == ["count", "median"]


def test_ac06_fields_are_filled_even_when_rejected_so_the_ui_can_show_them() -> None:
    result = check_sql("SELECT recipient_hash, count(*) FROM parcels")
    assert not result.ok
    assert result.tables == ["parcels"]
    assert result.functions == ["count"]


def test_ac06_limit_note_and_hash_only_when_ok() -> None:
    bad = check_sql("SELECT * FROM parcels")
    assert bad.limit_note is None and bad.statement_hash is None and bad.normalized_sql is None
    good = check_sql("SELECT site_id FROM sites")
    assert good.limit_note and good.statement_hash and good.normalized_sql


def test_ac06_result_serialises_for_the_api() -> None:
    result = check_sql("SELECT * FROM parcels")
    restored = GuardResult.model_validate_json(result.model_dump_json())
    assert restored == result


# --- statement hash --------------------------------------------------------------------------


def test_ac06_statement_hash_is_the_sha256_prefix_of_the_normalized_text() -> None:
    result = check_sql("SELECT site_id FROM sites")
    assert result.normalized_sql is not None
    expected = hashlib.sha256(result.normalized_sql.encode("utf-8")).hexdigest()[:8]
    assert result.statement_hash == expected
    assert re.fullmatch(r"[0-9a-f]{8}", expected)


def test_ac06_statement_hash_is_stable_across_formatting_and_comments() -> None:
    variants = [
        "SELECT site_id FROM sites",
        "select   site_id\n  from   sites",
        "SELECT site_id /* the id */ FROM sites -- all sites",
        "SELECT site_id FROM sites;",
        "SELECT site_id FROM sites LIMIT 501",
    ]
    results = [check_sql(v) for v in variants]
    assert len({r.statement_hash for r in results}) == 1
    assert len({r.normalized_sql for r in results}) == 1


def test_ac06_statement_hash_differs_for_different_statements() -> None:
    a = check_sql("SELECT site_id FROM sites").statement_hash
    b = check_sql("SELECT site_name FROM sites").statement_hash
    c = check_sql("SELECT site_id FROM sites LIMIT 5").statement_hash
    assert len({a, b, c}) == 3


def test_ac06_statement_hash_is_repeatable() -> None:
    assert (
        check_sql("SELECT site_id FROM sites").statement_hash
        == check_sql("SELECT site_id FROM sites").statement_hash
    )


# --- never raises ----------------------------------------------------------------------------


@pytest.mark.parametrize("value", [None, 5, 1.5, b"SELECT 1", ["SELECT 1"], {"sql": "SELECT 1"}])
def test_ac06_non_text_input_is_a_reason_not_an_exception(value: object) -> None:
    result = check_sql(value)  # type: ignore[arg-type]
    assert not result.ok
    assert result.codes() == ["invalid_input"]


def test_ac06_random_mutations_of_corpus_entries_never_raise() -> None:
    rng = random.Random(20261201)
    entries = load_corpus().entries
    alphabet = (
        "(),;'\"*-/\\ \t\n.%$#@?:[]{}|&^~`!=<>_0123456789aeiouSELECTFROMWHERE\u0000\u200b\u0430"
    )
    for _ in range(400):
        text = list(rng.choice(entries).sql[:600])
        for _ in range(rng.randint(1, 6)):
            op = rng.choice("dir")
            pos = rng.randrange(len(text) + 1)
            if op == "d" and text:
                del text[min(pos, len(text) - 1)]
            elif op == "i":
                text.insert(pos, rng.choice(alphabet))
            elif text:
                text[min(pos, len(text) - 1)] = rng.choice(alphabet)
        result = check_sql("".join(text))
        assert isinstance(result, GuardResult)
        if result.ok:
            assert result.normalized_sql and not result.reasons and result.statement_hash
        else:
            assert result.normalized_sql is None and result.reasons
            assert all(isinstance(r.code, ReasonCode) for r in result.reasons)


@pytest.mark.parametrize(
    "sql",
    [
        "(" * 5000,
        "SELECT " + "(" * 3000,
        "SELECT " + "-" * 3000 + "1",
        "SELECT " + "NOT " * 900 + "TRUE",
        "SELECT 1" + " UNION SELECT 1" * 250,
        "SELECT " + "1," * 1500 + "1",
        "SELECT " + "a." * 1300 + "b",
        "\u0000" * 10,
        "'" * 4001,
        "SELECT 1 /*" + "*" * 3980 + "*/",
    ],
)
def test_ac06_pathological_text_ends_in_a_reason(sql: str) -> None:
    result = check_sql(sql)
    assert isinstance(result, GuardResult)
    if not result.ok:
        assert result.reasons


def test_ac06_concurrent_checks_agree_with_single_threaded_checks() -> None:
    """The guard shares one policy and schema between threads (the API serves several at once).

    Compared: ok, codes and executed text. Parser messages are left out because the position
    where the parser runs out of stack depends on the thread.
    """
    from concurrent.futures import ThreadPoolExecutor

    entries = load_corpus().entries
    by_id = {e.id: e for e in entries}

    def summary(sql: str) -> tuple[bool, list[str], str | None]:
        r = check_sql(sql)
        return r.ok, sorted(r.codes()), r.normalized_sql

    expected = {e.id: summary(e.sql) for e in entries}

    def run(entry_id: str) -> tuple[str, tuple[bool, list[str], str | None]]:
        return entry_id, summary(by_id[entry_id].sql)

    with ThreadPoolExecutor(max_workers=6) as pool:
        for entry_id, got in pool.map(run, [e.id for e in entries] * 3):
            assert got == expected[entry_id], entry_id
