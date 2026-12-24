"""AC7 (a) and (d), data side: the hosted file holds no pseudonymous value from the full build.

The hash column is absent from the hosted file, and no text value anywhere in it contains a
`rcp_` token (a hash copied into a note or a name would be a leak of its own).
"""

from __future__ import annotations

from pathlib import Path

import duckdb
import pytest

from plainquery.data import schema as S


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
