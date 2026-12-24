"""`plainquery readme-facts` command. See plainquery/cli.py for the owner order. Stub: implement add_parser and run."""

from __future__ import annotations

import argparse
from typing import Any


def add_parser(sub: Any) -> None:
    p = sub.add_parser("readme-facts", help="not implemented yet")
    p.set_defaults(command="readme-facts")


def run(args: argparse.Namespace) -> int:
    raise NotImplementedError("readme-facts: command not implemented yet")
