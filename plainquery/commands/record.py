"""`plainquery record` command. See plainquery/cli.py for the owner order. Stub: implement add_parser and run."""

from __future__ import annotations

import argparse
from typing import Any


def add_parser(sub: Any) -> None:
    p = sub.add_parser("record", help="not implemented yet")
    p.set_defaults(command="record")


def run(args: argparse.Namespace) -> int:
    raise NotImplementedError("record: command not implemented yet")
