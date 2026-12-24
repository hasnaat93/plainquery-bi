"""Build the DuckDB files.

`plainquery data build --out data/` writes data/larkbox.duckdb (hosted, no recipient_hash),
MANIFEST.json and GROUND_TRUTH.json. `plainquery data build --full --out <dir>` is for tests.
Tests build to tmp_path; only the CLI with --out data/ writes into data/.

This module and engine.py are the only code that opens DuckDB. The helpers at the bottom
(`iter_table_rows`, `table_columns`) are read-only and serve digest.py and the data command.
"""

from __future__ import annotations

import csv
import tempfile
from collections.abc import Iterator, Sequence
from datetime import date, datetime
from pathlib import Path
from typing import Any

import duckdb

from plainquery import config
from plainquery.data import schema as S
from plainquery.data.digest import compute_manifest, write_manifest
from plainquery.data.generate import Generated, generate
from plainquery.data.ground_truth import write_ground_truth

HOSTED_NAME = "larkbox.duckdb"
FULL_NAME = "larkbox.full.duckdb"
_FETCH_ROWS = 20000


def _csv_cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _write_csv(path: Path, rows: Sequence[Sequence[Any]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        for row in rows:
            writer.writerow([_csv_cell(v) for v in row])


def _load(db_path: Path, data: Generated, *, full: bool) -> None:
    pk_of = {t: S.schema_doc().tables[t].primary_key for t in S.TABLE_ORDER}
    layout = {t: S.column_names(t, full=full) for t in S.TABLE_ORDER}
    with tempfile.TemporaryDirectory(prefix="larkbox-build-") as tmp:
        con = duckdb.connect(str(db_path))
        try:
            for stmt in S.ddl(full=full):
                con.execute(stmt)
            for table in S.TABLE_ORDER:
                pk_pos = layout[table].index(pk_of[table])
                rows = sorted(data.tables[table], key=lambda r: r[pk_pos])
                csv_path = Path(tmp) / f"{table}.csv"
                _write_csv(csv_path, rows)
                sql_path = str(csv_path).replace("'", "''")
                con.execute(
                    f"COPY \"{table}\" FROM '{sql_path}' "
                    "(FORMAT csv, HEADER false, DELIMITER ',', QUOTE '\"', ESCAPE '\"', "
                    "NULLSTR '', AUTO_DETECT false)"
                )
                csv_path.unlink()
            con.execute("CHECKPOINT")
        finally:
            con.close()


def build_database(
    out_dir: Path, *, full: bool = False, seed: int | None = None, write_metadata: bool = True
) -> Path:
    """Create `<out_dir>/larkbox.duckdb` (or `larkbox.full.duckdb` when full) and return its path.

    The file is a normal read-write build, closed before return, with no side files left behind.
    With `write_metadata`, also writes MANIFEST.json and GROUND_TRUTH.json into `out_dir`.
    The manifest digests are read back from the file, so they prove the load as well as the
    generator.
    """
    used_seed = config.SEED if seed is None else seed
    out_dir.mkdir(parents=True, exist_ok=True)
    db_path = out_dir / (FULL_NAME if full else HOSTED_NAME)
    for stale in (db_path, db_path.with_name(db_path.name + ".wal")):
        if stale.exists():
            stale.unlink()
    data = generate(full=full, seed=used_seed)
    _load(db_path, data, full=full)
    if write_metadata:
        manifest = compute_manifest(db_path, build="full" if full else "hosted", seed=used_seed)
        write_manifest(manifest, out_dir / config.MANIFEST_JSON.name)
        write_ground_truth(data.truth, out_dir / config.GROUND_TRUTH_JSON.name)
    return db_path


def iter_table_rows(
    db_path: Path, table: str, columns: Sequence[str], *, order_by: str | None = None
) -> Iterator[tuple[Any, ...]]:
    """Stream rows of one table from a database file, read-only."""
    cols = ", ".join(f'"{c}"' for c in columns)
    order = f' ORDER BY "{order_by}"' if order_by else ""
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        cur = con.execute(f'SELECT {cols} FROM "{table}"{order}')
        while True:
            batch = cur.fetchmany(_FETCH_ROWS)
            if not batch:
                return
            yield from batch
    finally:
        con.close()


def table_columns(db_path: Path, table: str) -> list[str]:
    """Column names of a table in a database file, in order, read-only."""
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        rows = con.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = ? ORDER BY ordinal_position",
            [table],
        ).fetchall()
    finally:
        con.close()
    return [r[0] for r in rows]
