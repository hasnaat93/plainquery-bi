"""Content digests and the manifest. Plan 3.3 "Generation".

Per-table digest = sha256 over rows sorted by primary key rendered as canonical CSV (integers as
decimal, booleans as true/false, dates as YYYY-MM-DD, timestamps as `YYYY-MM-DD HH:MM:SS`, null as
empty, LF line endings). Whole-second timestamps and no floats, so Windows and Linux agree.
data/MANIFEST.json is a `Manifest`.

One renderer serves both inputs: rows generated in memory and rows read back from a DuckDB file.
Digests always cover the hosted columns only (no `recipient_hash`), so a hosted file and a full
file built from the same seed have equal manifests. The restricted column has its own digest via
`digest_rows(..., include_restricted=True)`, used by tests only.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
from collections.abc import Iterable, Sequence
from datetime import date, datetime
from pathlib import Path
from typing import Any

import duckdb
from pydantic import BaseModel, ConfigDict

from plainquery import config
from plainquery.data import schema as S

DATA_VERSION = 1  # matches git tag data-v<N>
_CHUNK_ROWS = 20000


class TableDigest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rows: int
    sha256: str


class Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    seed: int
    build: str  # "hosted" (no recipient_hash) | "full"
    duckdb_version: str
    data_version: int  # matches git tag data-v<N>
    tables: dict[str, TableDigest]


def _cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):  # before int: bool is an int subclass
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, datetime):  # before date: datetime is a date subclass
        if value.microsecond:
            raise ValueError(f"timestamp with sub-second part: {value!r}")
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str):
        if value == "":
            raise ValueError("empty string cell: it would read back as NULL")
        return value
    raise TypeError(f"cannot render {type(value).__name__} in a digest (floats are not stored)")


def digest_rows(
    table: str,
    rows: Iterable[Sequence[Any]],
    *,
    full: bool = False,
    include_restricted: bool = False,
    presorted: bool = False,
) -> TableDigest:
    """Digest rows laid out in the column order of `table` (with recipient_hash when `full`).

    The digest covers the hosted columns, or every column when `include_restricted` is true.
    """
    layout = S.column_names(table, full=full)
    out_cols = S.column_names(table, full=include_restricted)
    index = [layout.index(c) for c in out_cols]
    pk_pos = index[out_cols.index(S.schema_doc().tables[table].primary_key)]
    ordered = rows if presorted else sorted(rows, key=lambda r: r[pk_pos])
    h = hashlib.sha256()
    count = 0
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    for row in ordered:
        writer.writerow([_cell(row[i]) for i in index])
        count += 1
        if count % _CHUNK_ROWS == 0:
            h.update(buf.getvalue().encode("utf-8"))
            buf.seek(0)
            buf.truncate(0)
    h.update(buf.getvalue().encode("utf-8"))
    return TableDigest(rows=count, sha256=h.hexdigest())


def manifest_from_rows(
    tables: dict[str, list[Sequence[Any]]], *, seed: int, full: bool = False
) -> Manifest:
    """Manifest of in-memory generated tables (what `generate_tables` returned)."""
    return Manifest(
        seed=seed,
        build="full" if full else "hosted",
        duckdb_version=duckdb.__version__,
        data_version=DATA_VERSION,
        tables={t: digest_rows(t, tables[t], full=full) for t in S.TABLE_ORDER},
    )


def compute_manifest(db_path: Path, *, build: str = "hosted", seed: int | None = None) -> Manifest:
    """Digest every table of a built database file (hosted columns only)."""
    from plainquery.data.build import iter_table_rows  # build.py owns every duckdb call

    digests: dict[str, TableDigest] = {}
    for table in S.TABLE_ORDER:
        columns = S.column_names(table, full=False)
        pk = S.schema_doc().tables[table].primary_key
        digests[table] = digest_rows(
            table,
            iter_table_rows(db_path, table, columns, order_by=pk),
            presorted=True,
        )
    return Manifest(
        seed=config.SEED if seed is None else seed,
        build=build,
        duckdb_version=duckdb.__version__,
        data_version=DATA_VERSION,
        tables=digests,
    )


def load_manifest(path: Path | None = None) -> Manifest:
    target = path or config.MANIFEST_JSON
    return Manifest.model_validate(json.loads(target.read_text(encoding="utf-8")))


def write_manifest(manifest: Manifest, path: Path) -> None:
    """Stable JSON: two-space indent, LF line ends, trailing newline."""
    text = json.dumps(manifest.model_dump(), indent=2) + "\n"
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
