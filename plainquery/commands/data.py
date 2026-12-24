"""`plainquery data` command: build the dataset and check it against the committed manifest.

    plainquery data build [--full] [--out DIR] [--seed N]
    plainquery data check [--dir DIR]

`build` writes `larkbox.duckdb` (hosted, no recipient_hash) plus MANIFEST.json and GROUND_TRUTH.json,
or with `--full` the test-only `larkbox.full.duckdb` (metadata files are not written for it).
`check` recomputes the digests of the committed database, then regenerates the dataset into a
temporary folder and compares digests and ground truth. It exits 0 only when everything matches.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from plainquery import config
from plainquery.data import schema as S
from plainquery.data.build import build_database, table_columns
from plainquery.data.digest import compute_manifest, load_manifest
from plainquery.data.ground_truth import load_ground_truth


def add_parser(sub: Any) -> None:
    p = sub.add_parser("data", help="build the synthetic dataset or check it against the manifest")
    p.set_defaults(command="data")
    ps = p.add_subparsers(dest="data_command", required=True)
    b = ps.add_parser("build", help="generate the dataset and write the DuckDB file")
    b.add_argument("--full", action="store_true", help="include recipient_hash (test-only build)")
    b.add_argument(
        "--out", type=Path, default=config.DATA_DIR, help="output folder (default data/)"
    )
    b.add_argument("--seed", type=int, default=None, help=f"seed (default {config.SEED})")
    c = ps.add_parser("check", help="verify data/larkbox.duckdb and regenerate to compare")
    c.add_argument("--dir", type=Path, default=config.DATA_DIR, help="folder holding the files")


def peak_memory_mb() -> float | None:
    """Peak resident memory of this process in MB, or None when it cannot be read."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class Counters(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        counters = Counters()
        counters.cb = ctypes.sizeof(Counters)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.K32GetProcessMemoryInfo.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(Counters),
            wintypes.DWORD,
        ]
        ok = kernel32.K32GetProcessMemoryInfo(
            kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb
        )
        return counters.PeakWorkingSetSize / 2**20 if ok else None
    try:
        import resource

        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    except (ImportError, OSError):
        return None
    return peak / 1024 if sys.platform != "darwin" else peak / 2**20


def _build(args: argparse.Namespace) -> int:
    started = time.monotonic()
    path = build_database(args.out, full=args.full, seed=args.seed, write_metadata=not args.full)
    elapsed = time.monotonic() - started
    print(f"built {path.name} in {elapsed:.1f} s, {path.stat().st_size / 2**20:.1f} MB on disk")
    peak = peak_memory_mb()
    if peak is not None:
        print(f"peak memory of the build process: {peak:.0f} MB")
    if not args.full:
        print(f"wrote {config.MANIFEST_JSON.name} and {config.GROUND_TRUTH_JSON.name}")
    return 0


def _compare_tables(label: str, got: Any, want: Any) -> bool:
    ok = True
    for table in S.TABLE_ORDER:
        g, w = got.tables.get(table), want.tables.get(table)
        same = g == w
        ok = ok and same
        shown = g.rows if g else "-"
        print(f"  {'ok  ' if same else 'FAIL'} {label} {table}: {shown} rows")
    return ok


def _check(args: argparse.Namespace) -> int:
    directory: Path = args.dir
    db = directory / config.HOSTED_DB.name
    manifest = load_manifest(directory / config.MANIFEST_JSON.name)
    truth = load_ground_truth(directory / config.GROUND_TRUTH_JSON.name)
    ok = True

    print(f"1. digests of {db.name} against {config.MANIFEST_JSON.name}")
    columns = table_columns(db, "parcels")
    no_hash = "recipient_hash" not in columns
    print(f"  {'ok  ' if no_hash else 'FAIL'} parcels has no recipient_hash column")
    ok = ok and no_hash
    ok = (
        _compare_tables("file", compute_manifest(db, build="hosted", seed=manifest.seed), manifest)
        and ok
    )

    print(f"2. regenerate with seed {manifest.seed} and compare")
    with tempfile.TemporaryDirectory(prefix="larkbox-check-") as tmp:
        fresh_db = build_database(Path(tmp), seed=manifest.seed, write_metadata=True)
        fresh = compute_manifest(fresh_db, build="hosted", seed=manifest.seed)
        ok = _compare_tables("regenerated", fresh, manifest) and ok
        fresh_truth = load_ground_truth(Path(tmp) / config.GROUND_TRUTH_JSON.name)
    same_truth = fresh_truth == truth
    print(f"  {'ok  ' if same_truth else 'FAIL'} ground truth counts and notes")
    ok = ok and same_truth

    print("data check: " + ("all matched" if ok else "MISMATCH"))
    return 0 if ok else 1


def run(args: argparse.Namespace) -> int:
    if args.data_command == "build":
        return _build(args)
    return _check(args)
