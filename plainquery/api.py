"""Hosted API (FastAPI). OWNER: API order (wave 2). Plan 3.6 "Hosted API" and AC19.

Routes (all under /api, no static files here; `public/` is served by the platform CDN):
  GET /api/health  GET /api/catalog  POST /api/guard  POST /api/compile  POST /api/run
  GET /api/runs  GET /api/runs/{id}  POST /api/runs/{id}/replay  GET /api/evals
Bodies and responses: plainquery/api_models.py. Imports of drivers, anthropic and mcp are forbidden here.
"""

from __future__ import annotations

from fastapi import FastAPI

app = FastAPI(title="plainquery", docs_url=None, redoc_url=None, openapi_url=None)
