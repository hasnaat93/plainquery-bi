"""`plainquery lint` command. See plainquery/cli.py for the owner order. Stub: implement add_parser and run."""

from __future__ import annotations

import argparse
from typing import Any


def add_parser(sub: Any) -> None:
    p = sub.add_parser("lint", help="not implemented yet")
    p.set_defaults(command="lint")


def run(args: argparse.Namespace) -> int:
    raise NotImplementedError("lint: command not implemented yet")
