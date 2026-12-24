"""`plainquery ask` command. See plainquery/cli.py for the owner order. Stub: implement add_parser and run."""

from __future__ import annotations

import argparse
from typing import Any


def add_parser(sub: Any) -> None:
    p = sub.add_parser("ask", help="not implemented yet")
    p.set_defaults(command="ask")


def run(args: argparse.Namespace) -> int:
    raise NotImplementedError("ask: command not implemented yet")
