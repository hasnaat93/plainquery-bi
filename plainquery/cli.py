"""Command line entry point (`plainquery <command>`).

Each command lives in plainquery/commands/<name>.py and exposes
    add_parser(sub: argparse._SubParsersAction) -> None   # defines flags
    run(args: argparse.Namespace) -> int                  # exit code
so each command is its own file. The hosted path never loads this module.
"""

from __future__ import annotations

import argparse
import importlib
import sys
from collections.abc import Sequence

# command name -> module.
COMMANDS: dict[str, str] = {
    "data": "plainquery.commands.data",  # data build [--full] [--out DIR] | data check
    "lint": "plainquery.commands.lint",  # lint
    "serve": "plainquery.commands.serve",  # serve [--port] local UI + API   (API order)
    "ask": "plainquery.commands.ask",  # ask "<question>" --driver ...
    "record": "plainquery.commands.record",  # record r1|r2|r3
    "eval": "plainquery.commands.eval",  # eval det | eval model --arm ...
    "readme-facts": "plainquery.commands.readme_facts",  # readme-facts [--site]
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
