"""`plainquery serve [--port 8000]`: run the hosted API and the `public/` UI on this machine.

The server binds to 127.0.0.1 unless `--host` says otherwise. It uses the same routes, guard and
database as the hosted app (read-only DuckDB file), and it makes no model call.
"""

from __future__ import annotations

import argparse
import sys
from typing import Any

DEFAULT_PORT = 8000
DEFAULT_HOST = "127.0.0.1"


def add_parser(sub: Any) -> None:
    p = sub.add_parser("serve", help="serve the UI and the API on this machine (no model calls)")
    p.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"port (default {DEFAULT_PORT})")
    p.add_argument("--host", default=DEFAULT_HOST, help=f"address to bind (default {DEFAULT_HOST})")
    p.set_defaults(command="serve")


def run(args: argparse.Namespace) -> int:
    port = int(args.port)
    if not 1 <= port <= 65535:
        print("plainquery serve: --port must be between 1 and 65535", file=sys.stderr)
        return 2
    from plainquery.serve_local import build_local_app

    try:
        app = build_local_app()
    except FileNotFoundError as exc:
        print(f"plainquery serve: {exc}", file=sys.stderr)
        return 1
    import uvicorn  # imported here: the hosted path never needs it

    print(f"plainquery: http://{args.host}:{port}/  (synthetic data, read-only; Ctrl+C to stop)")
    uvicorn.run(app, host=str(args.host), port=port, log_level="warning")
    return 0
