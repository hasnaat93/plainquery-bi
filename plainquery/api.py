"""Hosted API (FastAPI), AC19.

Routes (all under /api; no static files here, `public/` is served by the platform CDN):
  GET /api/health  GET /api/catalog  POST /api/guard  POST /api/compile  POST /api/run
  GET /api/runs  GET /api/runs/{id}  POST /api/runs/{id}/replay  GET /api/evals
Bodies and responses: plainquery/api_models.py. Errors are always
`{"error": {"code", "message", "detail"}}`, never a traceback.

Rules this module keeps:
  * Endpoints are plain `def`: FastAPI runs them in its thread pool, and the engine bounds
    concurrent queries per instance (semaphore) and per query (timer).
  * Every query goes through plainquery.engine.execute_guarded with the LIVE profile. This module
    never opens DuckDB itself.
  * Nothing here imports anthropic, mcp or a model driver. The replay route imports the agent loop
    lazily, and the loop only needs the replay driver. A subprocess test checks sys.modules.
  * No in-process rate limiter (it would be per instance and nearly useless on serverless). The
    README says rate limiting is best effort on the platform.
  * Package versions come from importlib.metadata, so this file has no `import duckdb`.
  * `app` never serves `public/`. plainquery/serve_local.py wraps these routes for local use.
"""

from __future__ import annotations

import json
import logging
import os
import platform
from collections.abc import Awaitable, Callable, MutableMapping
from functools import lru_cache
from importlib import metadata
from pathlib import Path
from typing import Any

from fastapi import APIRouter, FastAPI, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from plainquery import config
from plainquery.agent.trace import ReplayResult, Trace
from plainquery.api_models import (
    ApiError,
    CatalogResponse,
    CompileResponse,
    ErrorBody,
    GuardRequest,
    HealthResponse,
    RunListItem,
    RunRequest,
    RunResponse,
)
from plainquery.config import LIVE
from plainquery.data.digest import Manifest, load_manifest
from plainquery.engine import Database, execute_guarded, get_database, sanitise_message
from plainquery.errors import (
    DatabaseError,
    GuardRejected,
    PlainqueryError,
    QueryMemoryExceeded,
    QueryTimeout,
    SemanticError,
    TimestamptzResult,
)
from plainquery.eval_models import EvalsSummary
from plainquery.examples import EXAMPLES, GUARD_SAMPLES
from plainquery.guard.check import check_sql
from plainquery.guard.reasons import GuardResult
from plainquery.recordings import RecordingError, list_recordings, load_recording
from plainquery.semantic.compiler import compile_query
from plainquery.semantic.contracts import DimensionInfo, MetricDetail, MetricQuery
from plainquery.semantic.loader import describe_metric, semantic
from plainquery.tools.impl import run_metric_query
from plainquery.tools.registry import build_toolbox
from plainquery.tools.schemas import DescribeSchemaOutput

log = logging.getLogger("plainquery.api")

CATALOG_CACHE_CONTROL = "public, max-age=300"
EVALS_SUMMARY_ENV = "PLAINQUERY_EVALS_SUMMARY"


# ---- errors -------------------------------------------------------------------------------------
class UnknownRun(PlainqueryError):
    code = "unknown_run"


class DatabaseUnavailable(PlainqueryError):
    """The hosted database file could not be opened. The message is the engine's sanitised one."""

    code = "database_unavailable"


def error_response(
    status: int, code: str, message: str, detail: dict[str, Any] | None = None
) -> JSONResponse:
    body = ApiError(error=ErrorBody(code=code, message=message, detail=detail or {}))
    return JSONResponse(status_code=status, content=jsonable_encoder(body.model_dump(mode="json")))


def _status_for(exc: PlainqueryError) -> int:
    if isinstance(exc, UnknownRun):
        return 404
    if isinstance(exc, GuardRejected | SemanticError):
        return 422
    if isinstance(exc, QueryTimeout):
        return 408  # code `timeout` (the profile timer) or `busy` (no free query slot)
    if isinstance(exc, QueryMemoryExceeded | TimestamptzResult | DatabaseError):
        return 422
    return 500  # includes DatabaseUnavailable and RecordingError, which keep their own code


def _plainquery_handler(_: Request, exc: Exception) -> Response:
    assert isinstance(exc, PlainqueryError)
    status = _status_for(exc)
    if status == 500 and not isinstance(exc, RecordingError | DatabaseUnavailable):
        log.error("unexpected %s: %s", type(exc).__name__, sanitise_message(exc))
        return error_response(500, "internal_error", "Something went wrong on the server.")
    detail = dict(exc.detail)
    if isinstance(exc, SemanticError) and "reasons" not in detail:
        detail["reasons"] = [{"code": exc.code, "message": exc.message}]
    return error_response(status, exc.code, exc.message, detail)


def _validation_handler(_: Request, exc: Exception) -> Response:
    assert isinstance(exc, RequestValidationError)
    problems = [
        {
            "loc": [p for p in e.get("loc", ()) if isinstance(p, str | int)],
            "message": str(e.get("msg", "invalid")),
            "type": str(e.get("type", "")),
        }
        for e in exc.errors()[:10]
    ]
    return error_response(
        400, "invalid_request", "The request body is not valid.", {"errors": problems}
    )


def _http_handler(_: Request, exc: Exception) -> Response:
    assert isinstance(exc, StarletteHTTPException)
    codes = {404: "not_found", 405: "method_not_allowed"}
    messages = {404: "There is no such route.", 405: "That method is not allowed here."}
    return error_response(
        exc.status_code,
        codes.get(exc.status_code, "http_error"),
        messages.get(exc.status_code, "The request could not be handled."),
    )


# ---- request guardrails (pure ASGI) -------------------------------------------------------------
Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]


def _is_json(content_type: bytes) -> bool:
    media = content_type.split(b";", 1)[0].strip().lower()
    return media == b"application/json"


class Guardrails:
    """Body size, JSON only, and the last-resort 500.

    The size limit is checked twice: against the Content-Length header before reading anything,
    and against the bytes actually received (a client can lie, or send chunked). The body is
    buffered (at most MAX_BODY_BYTES) and handed to the app, so the app never sees more.
    Anything that escapes a route becomes a generic 500 body here, not a server traceback.
    """

    def __init__(self, app: ASGIApp, max_body: int = config.MAX_BODY_BYTES) -> None:
        self.app = app
        self.max_body = max_body

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.lower(): v for k, v in scope.get("headers", [])}
        declared = headers.get(b"content-length")
        if declared is not None:
            try:
                size = int(declared)
            except ValueError:
                size = -1
            if size < 0:
                await self._reply(
                    scope, receive, send, 400, "invalid_request", "Bad Content-Length."
                )
                return
            if size > self.max_body:
                await self._too_large(scope, receive, send)
                return
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body.extend(message.get("body", b""))
            if len(body) > self.max_body:
                await self._too_large(scope, receive, send)
                return
            if not message.get("more_body", False):
                break
        if body and not _is_json(headers.get(b"content-type", b"")):
            await self._reply(
                scope,
                receive,
                send,
                400,
                "json_required",
                "Send the body as JSON with Content-Type: application/json.",
            )
            return

        delivered = False

        async def replay() -> Message:
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}
            return await receive()

        started = False

        async def watch(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, replay, watch)
        except Exception as exc:
            log.error("unhandled %s: %s", type(exc).__name__, sanitise_message(exc))
            if started:
                raise
            await self._reply(
                scope, receive, send, 500, "internal_error", "Something went wrong on the server."
            )

    async def _too_large(self, scope: Scope, receive: Receive, send: Send) -> None:
        await self._reply(
            scope,
            receive,
            send,
            413,
            "body_too_large",
            f"The request body is over {self.max_body} bytes.",
            {"max_bytes": self.max_body},
        )

    @staticmethod
    async def _reply(
        scope: Scope,
        receive: Receive,
        send: Send,
        status: int,
        code: str,
        message: str,
        detail: dict[str, Any] | None = None,
    ) -> None:
        await error_response(status, code, message, detail)(scope, receive, send)


# ---- helpers ------------------------------------------------------------------------------------
def _database() -> Database:
    """The process-wide Database, or DatabaseUnavailable. Opening is lazy and cached by the engine."""
    try:
        return get_database()
    except PlainqueryError as exc:
        raise DatabaseUnavailable(exc.message) from None


@lru_cache(maxsize=1)
def _manifest() -> Manifest:
    return load_manifest()


def _version(package: str) -> str:
    try:
        return metadata.version(package)
    except metadata.PackageNotFoundError:
        return "unknown"


@lru_cache(maxsize=1)
def _catalog() -> CatalogResponse:
    model = semantic()
    outcome = build_toolbox("governed").call("describe_schema", {})
    if not outcome.ok:
        raise RuntimeError("describe_schema failed")
    metrics: list[MetricDetail] = [describe_metric(m.id, model) for m in model.metrics]
    dimensions = [
        DimensionInfo(
            id=d, label=model.dimensions[d].label, description=model.dimensions[d].description
        )
        for d in model.public_dimension_ids()
    ]
    return CatalogResponse(
        company=config.COMPANY_NAME,
        region=config.REGION_NAME,
        as_of=model.as_of.isoformat(),
        timezone=model.timezone,
        metrics=metrics,
        dimensions=dimensions,
        schema_=DescribeSchemaOutput.model_validate(outcome.output),
        examples=list(EXAMPLES),
        guard_samples=list(GUARD_SAMPLES),
    )


def _evals_path() -> Path:
    override = os.environ.get(EVALS_SUMMARY_ENV, "").strip()
    return Path(override) if override else config.DATA_DIR / "evals_summary.json"


# ---- routes -------------------------------------------------------------------------------------
router = APIRouter(prefix="/api")


@router.get("/health", response_model=HealthResponse)
def health() -> HealthResponse:
    db = _database()
    manifest = _manifest()
    probe = db.scalar("SELECT count(*) FROM sites")
    expected = manifest.tables["sites"].rows if "sites" in manifest.tables else None
    return HealthResponse(
        ok=probe is not None and probe == expected,
        as_of=semantic().as_of.isoformat(),
        db_read_only=db.read_only,
        probe=probe,
        manifest={name: t.model_dump(mode="json") for name, t in manifest.tables.items()},
        versions={
            "duckdb": _version("duckdb"),
            "sqlglot": _version("sqlglot"),
            "fastapi": _version("fastapi"),
            "pydantic": _version("pydantic"),
            "python": platform.python_version(),
        },
        data_version=manifest.data_version,
    )


@router.get("/catalog", response_model=CatalogResponse)
def catalog(response: Response) -> CatalogResponse:
    response.headers["Cache-Control"] = CATALOG_CACHE_CONTROL
    return _catalog()


@router.post("/guard", response_model=GuardResult)
def guard(req: GuardRequest) -> GuardResult:
    return check_sql(req.sql, LIVE)


@router.post("/compile", response_model=CompileResponse)
def compile_metric(query: MetricQuery) -> CompileResponse:
    compiled = compile_query(query)
    return CompileResponse(compiled=compiled, guard=check_sql(compiled.sql, LIVE))


@router.post("/run", response_model=RunResponse)
def run(req: RunRequest) -> RunResponse:
    db = _database()
    if req.metric_query is not None:
        compiled, executed, cut_notes = run_metric_query(req.metric_query, LIVE, db=db)
        response = RunResponse(
            kind="metric",
            sql=executed.guard.normalized_sql or "",
            columns=executed.result.columns,
            rows=executed.result.rows,
            row_count=executed.result.row_count,
            truncated=executed.result.truncated,
            elapsed_ms=executed.result.elapsed_ms,
            guard=executed.guard,
            limit=LIVE.max_rows,
            metric_ref=compiled.metric_ref,
            column_specs=compiled.columns,
            notes=[*compiled.notes, *cut_notes],
        )
    else:
        assert req.sql is not None  # RunRequest guarantees exactly one of the two
        executed = execute_guarded(req.sql, LIVE, db=db)
        response = RunResponse(
            kind="sql",
            sql=executed.guard.normalized_sql or "",
            columns=executed.result.columns,
            rows=executed.result.rows,
            row_count=executed.result.row_count,
            truncated=executed.result.truncated,
            elapsed_ms=executed.result.elapsed_ms,
            guard=executed.guard,
            limit=LIVE.max_rows,
        )
    return response


def _list_item(trace: Trace) -> RunListItem:
    h = trace.header
    return RunListItem(
        id=h.run_id,
        question=h.question,
        outcome=trace.outcome.kind,
        date=h.date,
        model=h.model,
        driver=h.driver,
        steps=h.steps,
        runs_made=h.runs_made,
        runs_discarded=h.runs_discarded,
    )


@router.get("/runs", response_model=list[RunListItem])
def runs() -> list[RunListItem]:
    return [_list_item(t) for t in list_recordings()]


@router.get("/runs/{run_id}", response_model=Trace)
def get_run(run_id: str) -> Trace:
    trace = load_recording(run_id)
    if trace is None:
        raise UnknownRun("There is no recording with that id.")
    return trace


@router.post("/runs/{run_id}/replay", response_model=ReplayResult)
def replay(run_id: str) -> ReplayResult:
    """Feed the recorded model decisions through the real loop with a fresh toolbox.

    A new toolbox per request matters: it owns the run_sql call counter and the result store."""
    trace = load_recording(run_id)
    if trace is None:
        raise UnknownRun("There is no recording with that id.")
    _database()
    from plainquery.agent.loop import replay_run  # lazy: keeps cold starts of other routes short

    return replay_run(trace, build_toolbox(trace.header.arm))


@router.get("/evals", response_model=EvalsSummary)
def evals() -> EvalsSummary:
    """The summary file written by `plainquery readme-facts --site` (bundled in data/).
    It reads nothing under evals/, which the hosted function does not ship."""
    path = _evals_path()
    if not path.is_file():
        return EvalsSummary(available=False)
    try:
        return EvalsSummary.model_validate(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, ValidationError):
        log.error("the evals summary file could not be read")
        return EvalsSummary(
            available=False, extra={"error": "The evals summary file could not be read."}
        )


# ---- app ----------------------------------------------------------------------------------------
def configure(target: FastAPI) -> FastAPI:
    """Add the guardrails, the error handlers and the /api routes to `target`."""
    target.add_middleware(Guardrails)
    target.add_exception_handler(PlainqueryError, _plainquery_handler)
    target.add_exception_handler(RequestValidationError, _validation_handler)
    target.add_exception_handler(StarletteHTTPException, _http_handler)
    target.include_router(router)
    return target


def create_app() -> FastAPI:
    return configure(FastAPI(title="plainquery", docs_url=None, redoc_url=None, openapi_url=None))


app = create_app()

__all__ = ["CATALOG_CACHE_CONTROL", "Guardrails", "app", "configure", "create_app", "router"]
