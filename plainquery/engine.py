"""DuckDB access.

There is exactly ONE path to the database: `execute_guarded`. The compiler, run_sql, the MCP
server and the live API all call it. `Database.run` is the low level half and takes text that the
guard already normalised; tests may call it directly to prove the lockdown holds without the guard.
A test greps the package for `.execute(` outside this file.
"""

from __future__ import annotations

import atexit
import contextlib
import math
import re
import shutil
import tempfile
import threading
import time
from datetime import date, datetime
from datetime import time as dtime
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb
from pydantic import BaseModel, ConfigDict

from plainquery import config
from plainquery.config import LIVE, MAX_CONCURRENT_QUERIES, MEMORY_LIMIT, THREADS, Profile
from plainquery.errors import (
    DatabaseError,
    GuardRejected,
    PlainqueryError,
    QueryMemoryExceeded,
    QueryTimeout,
    TimestamptzResult,
)
from plainquery.guard.check import check_sql
from plainquery.guard.policy import GuardPolicy
from plainquery.guard.reasons import GuardResult

JsonValue = str | int | float | bool | None

_SIZE_RE = re.compile(r"^\d+(\.\d+)?\s?(KB|MB|GB|KiB|MiB|GiB)$", re.IGNORECASE)
# A quoted span that holds a slash or backslash is a path (they may contain spaces): drop it whole.
_QUOTED_PATH_RES = (
    re.compile(r'"[^"\n]*[\\/][^"\n]*"'),
    re.compile(r"'[^'\n]*[\\/][^'\n]*'"),
)
_WIN_PATH_RE = re.compile(r"[A-Za-z]:[\\/][^\s\"'<>|]*")
_POSIX_PATH_RE = re.compile(r"(?<![\w.])/(?:[^\s\"'/]+/)+[^\s\"'/]*")
_MAX_MESSAGE_CHARS = 200
# Wait this long for a free query slot, as a multiple of the profile timeout.
_SLOT_WAIT_FACTOR = 1.0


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


_MAX_SAFE_INT = 2**53  # the largest integer a double holds exactly


def to_json_value(value: Any) -> JsonValue:
    """Convert one DuckDB Python value to a JSON-safe scalar. Exotic values become strings.

    A browser reads every JSON number as a double, so an integer beyond 2**53 or a decimal a double
    cannot hold exactly is written as a string (the column type still says what it is). inf and nan
    have no JSON form and become null, so a numeric column never holds text."""
    if value is None or isinstance(value, bool | str):
        return value
    if isinstance(value, int):
        return value if abs(value) <= _MAX_SAFE_INT else str(value)
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Decimal):
        if not value.is_finite():
            return None
        as_float = float(value)
        return (
            as_float if math.isfinite(as_float) and Decimal(repr(as_float)) == value else str(value)
        )
    if isinstance(value, datetime | date | dtime):
        return value.isoformat()
    return str(value)


def sanitise_message(exc: BaseException) -> str:
    """First line only, file paths replaced, capped in length. No traceback, no later lines."""
    text = str(exc).strip()
    first = text.splitlines()[0] if text else type(exc).__name__
    for quoted in _QUOTED_PATH_RES:
        first = quoted.sub('"<path>"', first)
    first = _WIN_PATH_RE.sub("<path>", first)
    first = _POSIX_PATH_RE.sub("<path>", first)
    if len(first) > _MAX_MESSAGE_CHARS:
        first = first[: _MAX_MESSAGE_CHARS - 3] + "..."
    return first


def _is_filesystem_open_error(exc: BaseException) -> bool:
    """Any I/O, permission or OS failure while opening an existing file triggers the copy fallback.

    The exact DuckDB message on a read-only mount cannot be reproduced here, so this does not
    match message text. A false positive costs one file copy; a miss would leave the demo dead.
    """
    return isinstance(exc, OSError | duckdb.IOException | duckdb.PermissionException)


def _setting(con: duckdb.DuckDBPyConnection, name: str) -> str:
    row = con.execute("SELECT current_setting(?)", [name]).fetchone()
    return str(row[0]) if row else ""


class Database:
    """One process-wide read-only handle with a locked-down session.

    open: duckdb.connect(path, read_only=True), then SET GLOBAL TimeZone='UTC',
    enable_external_access=false, memory_limit, threads, lock_configuration=true.
    (GLOBAL matters: TimeZone is per connection, and every run uses a new cursor that cannot
    change it once the configuration is locked.)
    run: own cursor per call, Timer(timeout, cur.interrupt), semaphore(MAX_CONCURRENT_QUERIES),
    fetch max_rows + 1, refuse TIMESTAMPTZ result columns (TimestamptzResult), typed errors
    QueryTimeout / QueryMemoryExceeded / DatabaseError (messages never carry paths or tracebacks).

    DuckDB shares one instance per file inside a process, and a locked configuration cannot be
    changed again. A second Database on a file that is still open elsewhere in this process
    therefore reuses the locked session (after checking the lockdown holds) and may not ask for a
    different memory_limit or threads. Close a Database to release the file.
    """

    def __init__(
        self,
        path: Path | None = None,
        *,
        memory_limit: str | None = None,
        threads: int | None = None,
    ) -> None:
        if memory_limit is not None and not _SIZE_RE.match(memory_limit):
            raise ValueError(f"memory_limit must look like '256MB', got {memory_limit!r}")
        if threads is not None and threads < 1:
            raise ValueError("threads must be at least 1")
        self._source = Path(path) if path is not None else config.db_path()
        self._memory_limit = memory_limit or MEMORY_LIMIT
        self._threads = threads or THREADS
        self._slots = threading.BoundedSemaphore(MAX_CONCURRENT_QUERIES)
        self._lock = threading.Lock()
        self._copy_dir: Path | None = None
        self._spill_dir: Path | None = None
        self._closed = False
        self._base = self._open(explicit=memory_limit is not None or threads is not None)

    # ----- opening ---------------------------------------------------------------------------

    @property
    def read_only(self) -> bool:
        return True  # there is no other mode; kept so /api/health can say so from one place

    @property
    def used_copy_fallback(self) -> bool:
        """True when the file could not be opened in place and a temp copy is in use."""
        return self._copy_dir is not None

    def _open(self, *, explicit: bool) -> duckdb.DuckDBPyConnection:
        if not self._source.is_file():
            raise DatabaseError("The database file was not found.", code="database_missing")
        try:
            con = duckdb.connect(str(self._source), read_only=True)
        except Exception as exc:
            if not _is_filesystem_open_error(exc):
                raise DatabaseError(
                    f"Could not open the database: {sanitise_message(exc)}",
                    detail={"exception": type(exc).__name__},
                ) from None
            con = self._open_copy()
        try:
            self._lock_down(con, explicit=explicit)
        except BaseException:
            con.close()
            self._remove_copy()
            self._remove_spill()
            raise
        return con

    def _open_copy(self) -> duckdb.DuckDBPyConnection:
        """Risk 1 fallback: copy the file to a temp dir and open the copy read-only."""
        try:
            directory = Path(tempfile.mkdtemp(prefix="plainquery-db-"))
            self._copy_dir = directory
            atexit.register(self._remove_copy)
            target = directory / "copy.duckdb"
            shutil.copyfile(self._source, target)
            return duckdb.connect(str(target), read_only=True)
        except Exception as exc:
            self._remove_copy()
            raise DatabaseError(
                f"Could not open the database: {sanitise_message(exc)}",
                detail={"exception": type(exc).__name__},
            ) from None

    def _remove_copy(self) -> None:
        if self._copy_dir is not None:
            shutil.rmtree(self._copy_dir, ignore_errors=True)
            self._copy_dir = None

    def _lock_down(self, con: duckdb.DuckDBPyConnection, *, explicit: bool) -> None:
        if _setting(con, "lock_configuration").lower() == "true":
            # Same file already open in this process: the first Database set everything.
            if (
                explicit
                or _setting(con, "TimeZone") != "UTC"
                or _setting(con, "enable_external_access").lower() != "false"
            ):
                raise DatabaseError(
                    "This database file is already open in this process with a locked session. "
                    "Close the other Database first."
                )
            return
        con.execute("SET GLOBAL TimeZone='UTC'")
        self._set_spill_directory(con)
        con.execute("SET enable_external_access=false")
        con.execute(f"SET memory_limit='{self._memory_limit}'")
        con.execute(f"SET threads={int(self._threads)}")
        con.execute("SET lock_configuration=true")

    def _set_spill_directory(self, con: duckdb.DuckDBPyConnection) -> None:
        """Point DuckDB's spill files at a writable temp folder.

        By default DuckDB spills next to the database file, and that folder is read-only on the
        hosted site. A query that passes the memory cap then failed with a file system error
        instead of finishing. This must run before enable_external_access=false.
        """
        try:
            directory = Path(tempfile.mkdtemp(prefix="plainquery-spill-"))
        except OSError as exc:
            raise DatabaseError(
                f"Could not open the database: {sanitise_message(exc)}",
                detail={"exception": type(exc).__name__},
            ) from None
        self._spill_dir = directory
        atexit.register(self._remove_spill)
        con.execute("SET temp_directory=?", [directory.as_posix()])

    def _remove_spill(self) -> None:
        if self._spill_dir is not None:
            shutil.rmtree(self._spill_dir, ignore_errors=True)
            self._spill_dir = None

    # ----- running ---------------------------------------------------------------------------

    def run(
        self, normalized_sql: str, profile: Profile = LIVE, params: list[Any] | None = None
    ) -> ResultSet:
        if self._closed:
            raise DatabaseError("The database is closed.")
        if not self._slots.acquire(timeout=max(profile.timeout_s * _SLOT_WAIT_FACTOR, 0.1)):
            raise QueryTimeout(
                "Too many queries are running at once. Try again in a moment.",
                code="busy",
            )
        try:
            return self._run_on_cursor(normalized_sql, profile, params)
        finally:
            self._slots.release()

    def _run_on_cursor(self, sql: str, profile: Profile, params: list[Any] | None) -> ResultSet:
        cur = self._base.cursor()
        fired = threading.Event()

        def _interrupt() -> None:
            fired.set()
            with contextlib.suppress(Exception):  # the cursor may already be closed
                cur.interrupt()

        timer = threading.Timer(profile.timeout_s, _interrupt)
        timer.daemon = True
        started = time.perf_counter()
        timer.start()
        try:
            try:
                cur.execute(sql, params) if params else cur.execute(sql)
                description = cur.description or []
                columns = [ColumnInfo(name=str(d[0]), type=str(d[1])) for d in description]
                bad = [c for c in columns if "WITH TIME ZONE" in c.type.upper()]
                if bad:
                    raise TimestamptzResult(
                        f"Column {bad[0].name!r} has type {bad[0].type}, which depends on the "
                        "session time zone.",
                        detail={"column": bad[0].name, "hint": "cast to a timestamp or date"},
                    )
                raw = cur.fetchmany(profile.max_rows + 1) if description else []
            except PlainqueryError:
                raise
            except duckdb.InterruptException:
                raise self._timeout(profile) from None
            except duckdb.OutOfMemoryException:
                raise QueryMemoryExceeded(
                    f"The query needs more than the {self._memory_limit} memory limit."
                ) from None
            except Exception as exc:
                if fired.is_set():
                    raise self._timeout(profile) from None
                raise DatabaseError(
                    sanitise_message(exc), detail={"exception": type(exc).__name__}
                ) from None
        finally:
            timer.cancel()
            with contextlib.suppress(Exception):
                cur.close()
        truncated = len(raw) > profile.max_rows
        kept = raw[: profile.max_rows]
        rows = [[to_json_value(v) for v in row] for row in kept]
        return ResultSet(
            columns=columns,
            rows=rows,
            row_count=len(rows),
            truncated=truncated,
            elapsed_ms=round((time.perf_counter() - started) * 1000, 3),
        )

    @staticmethod
    def _timeout(profile: Profile) -> QueryTimeout:
        return QueryTimeout(f"Stopped at {profile.timeout_s:g} s")

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                self._base.close()
            finally:
                self._remove_copy()
                self._remove_spill()

    def scalar(self, sql: str) -> Any:
        """Run a trusted internal one-row read-only query (used by /api/health). Not for user SQL."""
        rs = self.run(sql, Profile("internal", max_rows=1, timeout_s=3.0))
        if not rs.rows or not rs.rows[0]:
            return None
        return rs.rows[0][0]


_databases: dict[Path, Database] = {}
_databases_lock = threading.Lock()


def get_database() -> Database:
    """Process-wide Database for config.db_path(), opened lazily, cached."""
    path = config.db_path()
    with _databases_lock:
        db = _databases.get(path)
        if db is None or db._closed:
            db = Database(path)
            _databases[path] = db
        return db


def reset_database_cache() -> None:
    """Close and forget every cached Database (tests, and a changed PLAINQUERY_DB)."""
    with _databases_lock:
        for db in _databases.values():
            db.close()
        _databases.clear()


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
    "reset_database_cache",
    "sanitise_message",
    "to_json_value",
]
