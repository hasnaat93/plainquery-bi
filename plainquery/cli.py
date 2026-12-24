"""Command line entry point (`plainquery <command>`). FROZEN dispatcher by the lead.

Each command lives in plainquery/commands/<name>.py and exposes
    add_parser(sub: argparse._SubParsersAction) -> None   # defines flags
    run(args: argparse.Namespace) -> int                  # exit code
so orders own separate files. Commands are imported lazily (the hosted path never loads this).
"""

from __future__ import annotations

import argparse
import importlib
import sys
from collections.abc import Sequence

# command name -> module. Owner order in the comment.
COMMANDS: dict[str, str] = {
    "data": "plainquery.commands.data",  # data build [--full] [--out DIR] | data check   (data order)
    "lint": "plainquery.commands.lint",  # lint   (semantic-core order)
    "serve": "plainquery.commands.serve",  # serve [--port] local UI + API   (API order)
    "ask": "plainquery.commands.ask",  # ask "<question>" --driver ...   (eval-runner order)
    "record": "plainquery.commands.record",  # record r1|r2|r3   (recordings order)
    "eval": "plainquery.commands.eval",  # eval det | eval model --arm ...   (eval-runner order)
    "readme-facts": "plainquery.commands.readme_facts",  # readme-facts [--site]   (eval-runner order)
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="plainquery", description="Governed analytics over synthetic Larkbox data."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    for module in COMMANDS.values():
        mod = importlib.import_module(module)
        mod.add_parser(sub)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    mod = importlib.import_module(COMMANDS[args.command])
    return int(mod.run(args))


if __name__ == "__main__":
    sys.exit(main())
