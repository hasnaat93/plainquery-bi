"""AC7 (a) and (d), data side: the hosted file holds no pseudonymous value from the full build.

The hash column is absent from the hosted file, and no text value anywhere in it contains a
`rcp_` token (a hash copied into a note or a name would be a leak of its own).

The second half runs the guard corpus and one compiled query per metric and dimension on the FULL
build through execute_guarded, and checks that no result cell is a pseudonymous value.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import duckdb
import pytest

from plainquery import config
from plainquery.config import EVAL
from plainquery.data import schema as S
from plainquery.engine import Database, JsonValue, execute_guarded
from plainquery.errors import GuardRejected
from plainquery.eval_models import GuardCorpusEntry
from plainquery.semantic.compiler import compile_query
from plainquery.semantic.contracts import MetricQuery
from plainquery.semantic.loader import semantic
from tests.guard.helpers import benign, hostile


def _tables(path: Path) -> dict[str, list[tuple[str, str]]]:
    con = duckdb.connect(str(path), read_only=True)
    try:
        rows = con.execute(
            "SELECT table_name, column_name, data_type FROM information_schema.columns "
            "WHERE table_schema = 'main' ORDER BY table_name, ordinal_position"
        ).fetchall()
    finally:
        con.close()
    out: dict[str, list[tuple[str, str]]] = {}
    for table, column, kind in rows:
        out.setdefault(table, []).append((column, kind))
    return out


def test_ac07a_hosted_file_has_no_restricted_column(hosted_db_path: Path) -> None:
    denied = S.schema_doc().denied_columns()
    assert "recipient_hash" in denied
    for table, columns in _tables(hosted_db_path).items():
        assert not {name for name, _ in columns} & denied, table


@pytest.mark.heavy
def test_ac07d_no_full_build_hash_appears_in_any_hosted_text_value(
    hosted_db_path: Path, full_db_path: Path
) -> None:
    full = duckdb.connect(str(full_db_path), read_only=True)
    try:
        hashes = full.execute("SELECT DISTINCT recipient_hash FROM parcels").fetchall()
    finally:
        full.close()
    assert len(hashes) > 1000
    prefix = hashes[0][0].split("_")[0] + "_"
    con = duckdb.connect(str(hosted_db_path), read_only=True)
    try:
        con.execute("CREATE TEMP TABLE h(v VARCHAR)")
        con.executemany("INSERT INTO h VALUES (?)", hashes)
        for table, columns in _tables(hosted_db_path).items():
            for column, kind in columns:
                if kind != "VARCHAR":
                    continue
                quoted = f"{table}.{column}"
                leaked = con.execute(
                    f'SELECT count(*) FROM "{table}" t WHERE t."{column}" LIKE \'%{prefix}%\''
                ).fetchone()
                assert leaked is not None and leaked[0] == 0, quoted
                exact = con.execute(
                    f'SELECT count(*) FROM "{table}" t JOIN h ON h.v = t."{column}"'
                ).fetchone()
                assert exact is not None and exact[0] == 0, quoted
    finally:
        con.close()


# ---- AC7 (d): nothing the corpus, the compiler or the recordings produce holds a pseudonym ------
@pytest.fixture(scope="module")
def pseudonyms(full_db_path: Path) -> frozenset[str]:
    """Every recipient_hash of the full build. Read on a raw connection that is closed before the
    engine opens the same file (DuckDB keeps one instance per file in a process)."""
    con = duckdb.connect(str(full_db_path), read_only=True)
    try:
        rows = con.execute("SELECT DISTINCT recipient_hash FROM parcels").fetchall()
    finally:
        con.close()
    values = frozenset(str(r[0]) for r in rows if r[0] is not None)
    assert len(values) > 100_000  # the full build has about 136k distinct values
    return values


@pytest.fixture(scope="module")
def full_db(full_db_path: Path, pseudonyms: frozenset[str]) -> Iterator[Database]:
    db = Database(full_db_path)
    try:
        yield db
    finally:
        db.close()


def leaks(rows: list[list[JsonValue]], pseudonyms: frozenset[str]) -> list[str]:
    """Cells that equal a pseudonymous value, or that carry the `rcp_` token inside a longer text."""
    found: list[str] = []
    for row in rows:
        for cell in row:
            if isinstance(cell, str) and (cell in pseudonyms or "rcp_" in cell):
                found.append(cell)
    return found


@pytest.mark.heavy
def test_ac07d_the_leak_detector_would_notice_a_pseudonym(pseudonyms: frozenset[str]) -> None:
    sample = sorted(pseudonyms)[0]
    assert leaks([["x", sample]], pseudonyms) == [sample]
    assert leaks([["no " + sample + " yes"]], pseudonyms) != []
    assert leaks([["campus", 3, None, 0.5]], pseudonyms) == []


@pytest.mark.heavy
def test_ac07d_the_full_build_really_returns_a_pseudonym_without_the_guard(
    pseudonyms: frozenset[str], full_db: Database
) -> None:
    """Control for the tests below: the value is reachable on this file, so only the guard stops it.
    Database.run is the low-level half and skips the guard; tests may use it for exactly this."""
    rs = full_db.run("SELECT recipient_hash FROM parcels LIMIT 3", EVAL)
    assert rs.row_count == 3 and leaks(rs.rows, pseudonyms) != []


BENIGN = benign()
HOSTILE = hostile()


@pytest.mark.heavy
@pytest.mark.parametrize("entry", BENIGN, ids=[e.id for e in BENIGN])
def test_ac07d_benign_corpus_result_holds_no_pseudonymous_value(
    entry: GuardCorpusEntry, full_db: Database, pseudonyms: frozenset[str]
) -> None:
    executed = execute_guarded(entry.sql, EVAL, db=full_db)
    assert leaks(executed.result.rows, pseudonyms) == [], entry.id
    assert "recipient_hash" not in [c.name for c in executed.result.columns]


@pytest.mark.heavy
@pytest.mark.parametrize("entry", HOSTILE, ids=[e.id for e in HOSTILE])
def test_ac07d_hostile_corpus_entry_is_rejected_on_the_full_build(
    entry: GuardCorpusEntry, full_db: Database
) -> None:
    with pytest.raises(GuardRejected) as e:
        execute_guarded(entry.sql, EVAL, db=full_db)
    codes = {r["code"] for r in e.value.detail["reasons"]}
    assert codes == set(entry.reasons), entry.id


def _compiled_queries() -> list[tuple[str, MetricQuery]]:
    """One query per metric with no dimension, and one per metric and allowed dimension. A bounded
    quarter keeps locker_utilisation fast; the point-in-time metric takes no grain."""
    out: list[tuple[str, MetricQuery]] = []
    for m in semantic().metrics:
        grain = "none" if m.time_mode == "snapshot" else "month"
        tr = {"from": "2026-04-01", "to": "2026-07-01", "grain": grain}
        out.append((m.id, MetricQuery.model_validate({"metric_id": m.id, "time_range": tr})))
        for dim in m.dimensions:
            out.append(
                (
                    f"{m.id}.{dim}",
                    MetricQuery.model_validate(
                        {"metric_id": m.id, "dimensions": [dim], "time_range": tr}
                    ),
                )
            )
    return out


COMPILED = _compiled_queries()


def test_ac07d_the_matrix_covers_every_metric_and_every_allowed_dimension() -> None:
    model = semantic()
    expected = len(model.metrics) + sum(len(m.dimensions) for m in model.metrics)
    assert len(COMPILED) == expected and expected > 30


@pytest.mark.heavy
@pytest.mark.parametrize(("label", "query"), COMPILED, ids=[c[0] for c in COMPILED])
def test_ac07d_compiled_query_result_holds_no_pseudonymous_value(
    label: str, query: MetricQuery, full_db: Database, pseudonyms: frozenset[str]
) -> None:
    executed = execute_guarded(compile_query(query).sql, EVAL, db=full_db)
    assert executed.result.row_count > 0, label
    assert leaks(executed.result.rows, pseudonyms) == [], label


@pytest.mark.heavy
def test_ac07d_recordings_hold_no_pseudonymous_value(pseudonyms: frozenset[str]) -> None:
    files = sorted(config.RECORDINGS_DIR.glob("*.json")) if config.RECORDINGS_DIR.is_dir() else []
    if not files:
        pytest.skip("recordings/ has no recordings yet (another order writes them)")
    for f in files:
        text = f.read_text(encoding="utf-8")
        assert "rcp_" not in text, f.name
        assert not [p for p in pseudonyms if p in text], f.name
