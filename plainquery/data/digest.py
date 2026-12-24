"""Content digests and the manifest. OWNER: data order (wave 1). Plan 3.3 "Generation".

Per-table digest = sha256 over rows sorted by primary key rendered as canonical CSV (integers as
decimal, timestamps as `YYYY-MM-DD HH:MM:SS`, null as empty, LF line endings). Whole-second
timestamps and no floats, so Windows and Linux agree. data/MANIFEST.json is a `Manifest`.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict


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


def compute_manifest(db_path: Path, *, build: str = "hosted") -> Manifest:
    """Digest every table of a built database file."""
    raise NotImplementedError("data order")


def load_manifest(path: Path | None = None) -> Manifest:
    raise NotImplementedError("data order")
