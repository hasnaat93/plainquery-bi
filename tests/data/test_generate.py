"""AC1: the dataset regenerates from the seed and the per-table digests equal data/MANIFEST.json.

Also unit tests of the canonical digest renderer. The Windows-made manifest is checked on Linux by
CI running this file; the checks marked heavy rebuild the whole dataset.
"""

from __future__ import annotations

import argparse
import json
import shutil
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pytest

from plainquery import config
from plainquery.commands import data as data_command
from plainquery.data import schema as S
from plainquery.data.build import build_database
from plainquery.data.digest import (
    Manifest,
    compute_manifest,
    digest_rows,
    load_manifest,
    manifest_from_rows,
)
from plainquery.data.generate import Generated, generate_tables
from plainquery.data.ground_truth import GroundTruthRecorder, load_ground_truth

pytestmark = pytest.mark.heavy


def test_ac01_generated_rows_digest_equals_manifest(generated: Generated) -> None:
    committed = load_manifest()
    fresh = manifest_from_rows(generated.tables, seed=config.SEED, full=True)
    assert committed.build == "hosted" and committed.seed == config.SEED
    assert set(committed.tables) == set(S.TABLE_ORDER)
    for table in S.TABLE_ORDER:
        assert fresh.tables[table] == committed.tables[table], table


def test_ac01_generated_ground_truth_equals_committed_file(generated: Generated) -> None:
    assert generated.truth == load_ground_truth()


def test_ac01_hosted_rows_are_the_full_rows_without_the_restricted_column() -> None:
    hosted = generate_tables(full=False)
    names = S.column_names("parcels", full=False)
    assert "recipient_hash" not in names and len(names) == 12
    assert all(len(r) == 12 for r in hosted["parcels"][:100])
    committed = load_manifest()
    for table in S.TABLE_ORDER:
        assert digest_rows(table, hosted[table]) == committed.tables[table], table


def test_ac01_rebuild_to_tmp_path_equals_manifest(tmp_path: Path) -> None:
    db = build_database(tmp_path, write_metadata=True)
    committed = load_manifest()
    rebuilt = compute_manifest(db, seed=config.SEED)
    assert rebuilt.tables == committed.tables
    assert load_manifest(tmp_path / "MANIFEST.json") == committed
    assert load_ground_truth(tmp_path / "GROUND_TRUTH.json") == load_ground_truth()
    left = sorted(p.name for p in tmp_path.iterdir())
    assert left == ["GROUND_TRUTH.json", "MANIFEST.json", "larkbox.duckdb"]  # no side files
    # JSON files are stable text: LF endings, trailing newline
    for name in ("MANIFEST.json", "GROUND_TRUTH.json"):
        raw = (tmp_path / name).read_bytes()
        assert b"\r" not in raw and raw.endswith(b"\n")
        assert raw == (config.DATA_DIR / name).read_bytes()


def test_data_check_command_passes_on_the_committed_files(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert data_command.run(argparse.Namespace(data_command="check", dir=config.DATA_DIR)) == 0
    out = capsys.readouterr().out
    assert "FAIL" not in out and "all matched" in out


def test_data_check_command_fails_when_the_manifest_is_wrong(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for name in ("larkbox.duckdb", "MANIFEST.json", "GROUND_TRUTH.json"):
        shutil.copy(config.DATA_DIR / name, tmp_path / name)
    doc = json.loads((tmp_path / "MANIFEST.json").read_text(encoding="utf-8"))
    doc["tables"]["faults"]["sha256"] = "0" * 64
    (tmp_path / "MANIFEST.json").write_text(json.dumps(doc), encoding="utf-8")
    assert data_command.run(argparse.Namespace(data_command="check", dir=tmp_path)) == 1
    out = capsys.readouterr().out
    assert "FAIL file faults" in out and "FAIL regenerated faults" in out and "MISMATCH" in out


# ---------------------------------------------------------------------------------------------
# Unit tests of the renderer (fast)
# ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("bad", [1.5, b"x", ["a"], ""])
def test_digest_rejects_values_that_cannot_be_stored_exactly(bad: Any) -> None:
    row = (1, "Carrier", bad)
    with pytest.raises((TypeError, ValueError)):
        digest_rows("carriers", [row])


def test_digest_is_order_independent_and_content_sensitive() -> None:
    rows = [(2, "B", "priority"), (1, "A", "standard")]
    a = digest_rows("carriers", rows)
    assert a == digest_rows("carriers", list(reversed(rows)))
    assert a.rows == 2
    assert a != digest_rows("carriers", [(2, "B", "priority"), (1, "A", "priority")])
    assert a != digest_rows("carriers", [(2, "B", "priority")])


def test_digest_renders_each_type_canonically() -> None:
    import hashlib

    row = (
        1,
        7,
        3,
        5,
        "M",
        datetime(2026, 7, 1, 23, 30, 0),
        datetime(2026, 7, 4, 23, 30, 0),
        None,
        None,
        "in_locker",
        0,
        None,
    )
    expected = b"1,7,3,5,M,2026-07-01 23:30:00,2026-07-04 23:30:00,,,in_locker,0,\n"
    assert digest_rows("parcels", [row]).sha256 == hashlib.sha256(expected).hexdigest()
    cal = (date(2026, 1, 1), date(2025, 12, 29), date(2026, 1, 1), date(2026, 1, 1), False, True)
    assert (
        digest_rows("calendar", [cal]).sha256
        == hashlib.sha256(b"2026-01-01,2025-12-29,2026-01-01,2026-01-01,false,true\n").hexdigest()
    )
    quoted = (1, 'He said "hi", twice', "standard")
    assert (
        digest_rows("carriers", [quoted]).sha256
        == hashlib.sha256(b'1,"He said ""hi"", twice",standard\n').hexdigest()
    )


def test_digest_covers_the_restricted_column_only_when_asked() -> None:
    base = (
        1,
        7,
        3,
        5,
        "M",
        datetime(2026, 1, 1),
        datetime(2026, 1, 3),
        None,
        None,
        "in_locker",
        0,
        None,
    )
    one = (*base, "rcp_aaaaaaaaaaaa")
    two = (*base, "rcp_bbbbbbbbbbbb")
    assert digest_rows("parcels", [one], full=True) == digest_rows("parcels", [two], full=True)
    assert digest_rows("parcels", [one], full=True) == digest_rows("parcels", [base])
    assert digest_rows("parcels", [one], full=True, include_restricted=True) != digest_rows(
        "parcels", [two], full=True, include_restricted=True
    )


def test_manifest_model_round_trip(tmp_path: Path) -> None:
    m = load_manifest()
    path = tmp_path / "m.json"
    path.write_text(m.model_dump_json(), encoding="utf-8")
    assert Manifest.model_validate_json(path.read_text(encoding="utf-8")) == m


def test_recorder_refuses_keys_without_a_note() -> None:
    rec = GroundTruthRecorder(1)
    with pytest.raises(KeyError):
        rec.add("not_a_documented_count")
    rec.add("redeliveries", 3)
    assert rec.result().counts["redeliveries"] == 3
