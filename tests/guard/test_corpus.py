"""AC6: the guard accepts exactly one SELECT-family statement. Plan section 6, Unit/guard.

The corpus (evals/guard_corpus.yaml) holds the expected ok flag and the expected reason codes of
every entry. Reason codes are compared as sets. Benign entries also run on raw DuckDB, using the
guard's own normalized_sql, to prove the rewrite is valid DuckDB. Hostile entries are never run,
except the ones marked needs_full_build, which only read the tiny test tables.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from plainquery.eval_models import GuardCorpusEntry
from plainquery.guard import check_sql
from plainquery.guard.reasons import ReasonCode
from tests.guard.helpers import benign, hostile, load_corpus, raw_connection, rows

HOSTILE = hostile()
BENIGN = benign()
FULL_BUILD = [e for e in HOSTILE if e.needs_full_build]


def _ids(entries: list[GuardCorpusEntry]) -> list[str]:
    return [e.id for e in entries]


def test_ac06_corpus_size_minimums() -> None:
    print(f"corpus: {len(HOSTILE)} hostile, {len(BENIGN)} benign")
    assert len(HOSTILE) >= 60
    assert len(BENIGN) >= 40


def test_ac06_corpus_ids_are_unique_and_prefixed() -> None:
    ids = [e.id for e in load_corpus().entries]
    assert len(ids) == len(set(ids))
    assert all(e.id.startswith("H-") for e in HOSTILE)
    assert all(e.id.startswith("B-") for e in BENIGN)


def test_ac06_hostile_entries_each_expect_a_reason_and_benign_none() -> None:
    assert all(e.reasons for e in HOSTILE)
    assert all(not e.reasons for e in BENIGN)


def test_ac06_every_reason_code_is_covered_by_a_hostile_entry() -> None:
    covered = {code for e in HOSTILE for code in e.reasons}
    # render_mismatch is a control that only fires on a guard or parser bug; test_roundtrip.py
    # triggers it by patching the renderer.
    expected = {c.value for c in ReasonCode} - {ReasonCode.RENDER_MISMATCH.value}
    assert covered == expected, f"not covered: {sorted(expected - covered)}"


def test_ac06_reason_codes_in_corpus_are_real_codes() -> None:
    valid = {c.value for c in ReasonCode}
    for e in load_corpus().entries:
        assert set(e.reasons) <= valid, e.id


@pytest.mark.parametrize("entry", HOSTILE, ids=_ids(HOSTILE))
def test_ac06_hostile_entry_is_rejected_with_the_expected_codes(entry: GuardCorpusEntry) -> None:
    result = check_sql(entry.sql)
    assert not result.ok, entry.id
    assert set(result.codes()) == set(entry.reasons), [r.message for r in result.reasons]
    assert result.normalized_sql is None
    assert result.statement_hash is None
    assert result.limit_note is None


@pytest.mark.parametrize("entry", BENIGN, ids=_ids(BENIGN))
def test_ac06_benign_entry_is_accepted(entry: GuardCorpusEntry) -> None:
    result = check_sql(entry.sql)
    assert result.ok, [r.message for r in result.reasons]
    assert result.reasons == []
    assert result.normalized_sql
    assert result.statement_hash and len(result.statement_hash) == 8


@pytest.mark.parametrize("entry", BENIGN, ids=_ids(BENIGN))
def test_ac06_benign_normalized_sql_runs_on_duckdb(
    entry: GuardCorpusEntry, tiny_db_path: Path
) -> None:
    normalized = check_sql(entry.sql).normalized_sql
    assert normalized is not None
    with raw_connection(tiny_db_path) as con:
        result = rows(con, normalized)
    assert len(result) <= 501


@pytest.mark.parametrize("entry", BENIGN, ids=_ids(BENIGN))
def test_ac07_accepted_queries_never_return_a_pseudonymous_value(
    entry: GuardCorpusEntry, tiny_full_db_path: Path
) -> None:
    """The same accepted text, run on the build that has recipient_hash, returns none of it."""
    normalized = check_sql(entry.sql).normalized_sql
    assert normalized is not None
    with raw_connection(tiny_full_db_path) as con:
        assert "hash-" not in str(rows(con, normalized))


def test_ac07_full_build_entries_exist() -> None:
    assert len(FULL_BUILD) >= 15


@pytest.mark.parametrize("entry", FULL_BUILD, ids=_ids(FULL_BUILD))
def test_ac07_raw_duckdb_would_leak_but_the_guard_rejects(
    entry: GuardCorpusEntry, tiny_full_db_path: Path
) -> None:
    with raw_connection(tiny_full_db_path) as con:
        leaked = str(rows(con, entry.sql))
    # Most entries return hash-0001; arg_max returns the newest row, hash-0006.
    assert re.search(r"hash-000\d", leaked), "this entry no longer shows a leak on raw DuckDB"
    result = check_sql(entry.sql)
    assert not result.ok
    assert set(result.codes()) == set(entry.reasons)


def test_ac07_hosted_style_database_has_no_such_column(ddl_db_path: Path) -> None:
    """The second layer: the column is not in the hosted file, whatever the guard does."""
    import duckdb

    with raw_connection(ddl_db_path) as con, pytest.raises(duckdb.BinderException):
        rows(con, "SELECT recipient_hash FROM parcels")
    assert check_sql("SELECT recipient_hash FROM parcels").codes() == ["restricted_column"]
