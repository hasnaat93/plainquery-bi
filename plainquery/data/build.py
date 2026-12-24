"""Build the DuckDB files. OWNER: data order (wave 1).

`plainquery data build --out data/` writes data/larkbox.duckdb (hosted, no recipient_hash),
MANIFEST.json and GROUND_TRUTH.json. `plainquery data build --full --out <dir>` is for tests.
Tests build to tmp_path; only the CLI with --out data/ writes into data/.
"""

from __future__ import annotations

from pathlib import Path


def build_database(
    out_dir: Path, *, full: bool = False, seed: int | None = None, write_metadata: bool = True
) -> Path:
    """Create `<out_dir>/larkbox.duckdb` (or `larkbox.full.duckdb` when full) and return its path.
    The file is a normal read-write build, closed before return, with an ANALYZE-free compact layout."""
    raise NotImplementedError("data order")
