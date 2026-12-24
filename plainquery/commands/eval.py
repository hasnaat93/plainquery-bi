"""`plainquery eval` command. See plainquery/cli.py for the owner order. Stub: implement add_parser and run."""

from __future__ import annotations

import argparse
from typing import Any


def add_parser(sub: Any) -> None:
    p = sub.add_parser("eval", help="not implemented yet")
    p.set_defaults(command="eval")


def run(args: argparse.Namespace) -> int:
    raise NotImplementedError("eval: command not implemented yet")
