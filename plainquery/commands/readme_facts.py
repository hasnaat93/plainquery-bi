"""`plainquery readme-facts [--site]`: print every number the README and UI may state.

The facts go to stdout as `- <label>: <value>` lines, sorted. With `--site` the evals summary JSON is
also written to data/evals_summary.json and public/evals.json, and the paths are reported on stderr
so stdout stays equal to the facts block.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

from plainquery.readme_facts import (
    FactsPaths,
    ReadmeFactsError,
    collect_facts,
    render_facts,
    write_site,
)


def add_parser(sub: Any) -> None:
    p = sub.add_parser(
        "readme-facts", help="print the numbers the README and UI may state, taken from files"
    )
    p.add_argument(
        "--site",
        action="store_true",
        help="also write data/evals_summary.json and public/evals.json",
    )
    p.add_argument("--root", type=Path, default=None, help=argparse.SUPPRESS)
    p.set_defaults(command="readme-facts")


def run(args: argparse.Namespace) -> int:
    root: Path | None = getattr(args, "root", None)
    paths = FactsPaths.from_root(root) if root is not None else FactsPaths.default()
    sys.stdout.write(render_facts(collect_facts(paths)))
    if getattr(args, "site", False):
        try:
            written = write_site(paths)
        except ReadmeFactsError as exc:
            print(f"readme-facts: {exc}", file=sys.stderr)
            return 1
        for target in written:
            print(f"wrote {target.relative_to(target.parent.parent).as_posix()}", file=sys.stderr)
    return 0
