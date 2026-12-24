"""AC7(a): the hosted file has no recipient_hash column; the full build has it and the same other
columns. Row counts and digests of both equal the manifest."""

from __future__ import annotations

from pathlib import Path

import pytest

from plainquery import config
from plainquery.data import schema as S
from plainquery.data.build import iter_table_rows, table_columns
from plainquery.data.digest import compute_manifest, digest_rows, load_manifest
from plainquery.data.generate import Generated

pytestmark = pytest.mark.heavy


def test_ac07a_hosted_file_has_no_restricted_column(hosted_db_path: Path) -> None:
    for table in S.TABLE_ORDER:
        assert table_columns(hosted_db_path, table) == S.column_names(table, full=False), table
    assert "recipient_hash" not in table_columns(hosted_db_path, "parcels")
    for table in S.TABLE_ORDER:  # no denied column in any table under any spelling
        lowered = [c.lower() for c in table_columns(hosted_db_path, table)]
        assert not set(lowered) & S.schema_doc().denied_columns()


def test_hosted_row_counts_and_digests_equal_the_manifest(hosted_db_path: Path) -> None:
    manifest = load_manifest()
    assert manifest.build == "hosted" and manifest.data_version == 1
    actual = compute_manifest(hosted_db_path, seed=manifest.seed)
    assert actual.tables == manifest.tables
    assert actual.duckdb_version == manifest.duckdb_version


def test_hosted_file_is_small_enough_to_commit(hosted_db_path: Path) -> None:
    assert hosted_db_path == config.HOSTED_DB
    assert hosted_db_path.stat().st_size < 25 * 2**20
    assert not list(hosted_db_path.parent.glob("*.wal"))


def test_full_build_has_the_column_and_equal_other_digests(
    full_db_path: Path, generated: Generated
) -> None:
    manifest = load_manifest()
    assert table_columns(full_db_path, "parcels") == S.column_names("parcels", full=True)
    assert table_columns(full_db_path, "parcels")[-1] == "recipient_hash"
    for table in S.TABLE_ORDER:
        if table != "parcels":
            assert table_columns(full_db_path, table) == S.column_names(table, full=False)
    full_manifest = compute_manifest(full_db_path, build="full", seed=manifest.seed)
    assert full_manifest.tables == manifest.tables  # hosted columns only: equal to the hosted file
    # the restricted column itself round-trips through the build
    columns = S.column_names("parcels", full=True)
    from_file = digest_rows(
        "parcels",
        iter_table_rows(full_db_path, "parcels", columns, order_by="parcel_id"),
        full=True,
        include_restricted=True,
        presorted=True,
    )
    from_rows = digest_rows(
        "parcels", generated.tables["parcels"], full=True, include_restricted=True
    )
    assert from_file == from_rows


def test_full_build_leaves_only_the_database_file(full_db_path: Path) -> None:
    assert full_db_path.name == "larkbox.full.duckdb"
    assert [p.name for p in full_db_path.parent.iterdir()] == ["larkbox.full.duckdb"]
