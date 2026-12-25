"""The local app: the hosted /api routes plus `public/` served at `/`.

The hosted `plainquery.api.app` never mounts `public/` (on Vercel the CDN serves it). This module
builds a separate app for `plainquery serve`, using the same `configure` function, so the local
API behaves exactly like the hosted one: same guardrails, same errors, same routes.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.staticfiles import StaticFiles

from plainquery import config
from plainquery.api import configure, error_response

_ALL_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"]


def build_local_app(public_dir: Path | None = None) -> FastAPI:
    """A FastAPI app with the hosted routes and `public_dir` (default: the repo's public/) at /.

    Raises FileNotFoundError when the directory does not exist."""
    directory = Path(public_dir) if public_dir is not None else config.PUBLIC_DIR
    if not directory.is_dir():
        raise FileNotFoundError(f"The folder {directory.name!r} was not found.")
    local = configure(
        FastAPI(title="plainquery (local)", docs_url=None, redoc_url=None, openapi_url=None)
    )

    @local.api_route("/api/{path:path}", methods=_ALL_METHODS, include_in_schema=False)
    def unknown_api_route(request: Request, path: str) -> Response:
        # A mount at "/" would otherwise answer an unknown /api path with a plain-text 404.
        return error_response(404, "not_found", "There is no such route.")

    local.mount("/", StaticFiles(directory=str(directory), html=True), name="public")
    return local
