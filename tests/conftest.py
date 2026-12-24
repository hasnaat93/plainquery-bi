"""Shared fixtures. Owned by the lead; orders may ADD fixtures in their own conftest files.

schema          SchemaDoc from semantic/schema.yaml
ddl_db_path     empty hosted-style database (tables only), session scoped
tiny_db_path    hosted-style database with a few hand-written rows (tests/fixtures/tiny.py)
tiny_full_db_path  same with parcels.recipient_hash filled
hosted_db_path  data/larkbox.duckdb (skips when the data order has not committed it yet)
full_db_path    the full build (with recipient_hash), built ONCE and cached under .tmp/ keyed by a
                hash of plainquery/data/*.py; never regenerate 380k rows per test (RAM is scarce)
"""

from __future__ import annotations

import hashlib
import os
import shutil
from pathlib import Path

import duckdb
import pytest

from plainquery import config
from plainquery.data import schema as S
from tests.fixtures.tiny import make_tiny_db


@pytest.fixture(scope="session")
def schema() -> S.SchemaDoc:
    return S.schema_doc()


@pytest.fixture(scope="session")
def ddl_db_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("ddl") / "empty.duckdb"
    con = duckdb.connect(str(path))
    for stmt in S.ddl(full=False):
        con.execute(stmt)
    con.close()
    return path


@pytest.fixture(scope="session")
def tiny_db_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return make_tiny_db(tmp_path_factory.mktemp("tiny") / "tiny.duckdb")


@pytest.fixture(scope="session")
def tiny_full_db_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return make_tiny_db(tmp_path_factory.mktemp("tinyfull") / "tiny-full.duckdb", full=True)


@pytest.fixture(scope="session")
def hosted_db_path() -> Path:
    if not config.HOSTED_DB.exists():
        pytest.skip("data/larkbox.duckdb has not been built yet")
    return config.HOSTED_DB


def _data_code_key() -> str:
    h = hashlib.sha256()
    h.update(f"{config.SEED}/{duckdb.__version__}".encode())
    for p in sorted((config.ROOT / "plainquery" / "data").glob("*.py")):
        h.update(p.name.encode())
        h.update(p.read_bytes())
    h.update(config.SCHEMA_YAML.read_bytes())
    return h.hexdigest()[:16]


@pytest.fixture(scope="session")
def full_db_path() -> Path:
    """Full build (with recipient_hash), cached in <repo>/.tmp/full-<key>/larkbox.full.duckdb."""
    from plainquery.data.build import build_database

    cache = config.ROOT / ".tmp" / f"full-{_data_code_key()}"
    target = cache / "larkbox.full.duckdb"
    if target.exists():
        return target
    staging = config.ROOT / ".tmp" / f"staging-{os.getpid()}"
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    try:
        built = build_database(staging, full=True, write_metadata=False)
        cache.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.replace(staging, cache)  # atomic; loses the race harmlessly if another process won
        except OSError:
            if not target.exists():
                raise
        return target if target.exists() else built
    finally:
        shutil.rmtree(staging, ignore_errors=True)
