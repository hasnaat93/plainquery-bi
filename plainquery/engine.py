"""DuckDB access. OWNER: engine order (wave 1). Plan section 3.6 "Engine" is the specification.

There is exactly ONE path to the database: `execute_guarded`. The compiler, run_sql, the MCP
server and the live API all call it. `Database.run` is the low level half and takes text that the
guard already normalised; tests may call it directly to prove the lockdown holds without the guard.
A test greps the package for `.execute(` outside this file.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from plainquery.config import LIVE, Profile
from plainquery.errors import GuardRejected
from plainquery.guard.check import check_sql
from plainquery.guard.policy import GuardPolicy
from plainquery.guard.reasons import GuardResult

JsonValue = str | int | float | bool | None


class ColumnInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    type: str  # DuckDB type name, e.g. "BIGINT", "DOUBLE", "DATE", "VARCHAR"


class ResultSet(BaseModel):
    """Rows as JSON-safe scalars: dates and timestamps are ISO strings, Decimal becomes float."""

    model_config = ConfigDict(extra="forbid")

    columns: list[ColumnInfo]
    rows: list[list[JsonValue]]
    row_count: int  # rows returned (after trimming the extra probe row)
    truncated: bool = False  # True when more than profile.max_rows rows existed
    elapsed_ms: float = 0.0


class ExecutionResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    result: ResultSet
    guard: GuardResult
    profile: str


class Database:
    """One process-wide read-only handle with a locked-down session.

    open: duckdb.connect(path, read_only=True), then SET TimeZone='UTC',
    enable_external_access=false, memory_limit, threads, lock_configuration=true.
    run: own cursor per call, Timer(timeout, cur.interrupt), semaphore(MAX_CONCURRENT_QUERIES),
    fetch max_rows + 1, refuse TIMESTAMPTZ result columns (TimestamptzResult), typed errors
    QueryTimeout / QueryMemoryExceeded / DatabaseError (messages never carry paths or tracebacks).
    """

    def __init__(self, path: Path | None = None) -> None:
        raise NotImplementedError("engine order")

    def run(
        self, normalized_sql: str, profile: Profile = LIVE, params: list[Any] | None = None
    ) -> ResultSet:
        raise NotImplementedError("engine order")

    def close(self) -> None:
        raise NotImplementedError("engine order")

    def scalar(self, sql: str) -> Any:
        """Run a trusted internal one-row read-only query (used by /api/health). Not for user SQL."""
        raise NotImplementedError("engine order")


def get_database() -> Database:
    """Process-wide Database for config.db_path(), opened lazily, cached."""
    raise NotImplementedError("engine order")


def execute_guarded(
    sql: str,
    profile: Profile = LIVE,
    *,
    db: Database | None = None,
    policy: GuardPolicy | None = None,
) -> ExecutionResult:
    """guard.check_sql, then run the re-rendered SQL. Raises GuardRejected (detail["reasons"])."""
    g = check_sql(sql, profile, policy)
    if not g.ok or g.normalized_sql is None:
        raise GuardRejected(
            "The guard rejected this SQL.",
            detail={"reasons": [r.model_dump(mode="json") for r in g.reasons]},
        )
    database = db if db is not None else get_database()
    rs = database.run(g.normalized_sql, profile)
    return ExecutionResult(result=rs, guard=g, profile=profile.name)


__all__ = [
    "ColumnInfo",
    "Database",
    "ExecutionResult",
    "JsonValue",
    "ResultSet",
    "execute_guarded",
    "get_database",
]
