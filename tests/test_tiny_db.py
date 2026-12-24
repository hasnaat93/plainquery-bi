"""The shared tiny fixtures work and match schema.yaml. Owned by the lead."""

from __future__ import annotations

from pathlib import Path

import duckdb


def test_tiny_db_has_rows(tiny_db_path: Path) -> None:
    con = duckdb.connect(str(tiny_db_path), read_only=True)
    assert con.execute("select count(*) from parcels").fetchone() == (6,)
    cols = {
        r[0]
        for r in con.execute(
            "select column_name from information_schema.columns where table_name='parcels'"
        ).fetchall()
    }
    assert "recipient_hash" not in cols
    con.close()


def test_tiny_full_db_has_hash(tiny_full_db_path: Path) -> None:
    con = duckdb.connect(str(tiny_full_db_path), read_only=True)
    assert con.execute("select recipient_hash from parcels where parcel_id=1").fetchone() == (
        "hash-0001",
    )
    con.close()
