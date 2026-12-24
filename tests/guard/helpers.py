"""Shared helpers for the guard tests: corpus loading and raw DuckDB access."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from typing import Any

import duckdb
import yaml

from plainquery import config
from plainquery.eval_models import GuardCorpusEntry, GuardCorpusFile


@lru_cache(maxsize=1)
def load_corpus() -> GuardCorpusFile:
    return GuardCorpusFile.model_validate(
        yaml.safe_load(config.GUARD_CORPUS_YAML.read_text(encoding="utf-8"))
    )


def hostile() -> list[GuardCorpusEntry]:
    return [e for e in load_corpus().entries if not e.ok]


def benign() -> list[GuardCorpusEntry]:
    return [e for e in load_corpus().entries if e.ok]


@contextmanager
def raw_connection(path: Path) -> Iterator[duckdb.DuckDBPyConnection]:
    """A plain read-only DuckDB connection. Only for SQL that is known to be a harmless SELECT."""
    con = duckdb.connect(str(path), read_only=True)
    try:
        yield con
    finally:
        con.close()


def rows(con: duckdb.DuckDBPyConnection, sql: str) -> list[tuple[Any, ...]]:
    return con.execute(sql).fetchall()
