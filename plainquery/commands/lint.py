"""`plainquery lint`: check semantic/metrics.yaml. Exit 1 if any error is found."""

from __future__ import annotations

import argparse
from typing import Any

from plainquery.semantic.lint import lint, skipped_checks


def add_parser(sub: Any) -> None:
    p = sub.add_parser("lint", help="check semantic/metrics.yaml (exit 1 on any error)")
    p.add_argument(
        "--no-gold", action="store_true", help="skip the check that every metric has a gold case"
    )
    p.set_defaults(command="lint")


def run(args: argparse.Namespace) -> int:
    check_gold = not getattr(args, "no_gold", False)
    issues = lint(check_gold=check_gold)
    for i in issues:
        print(f"{i.severity.upper():7} {i.code:22} {i.where}: {i.message}")
    errors = sum(1 for i in issues if i.severity == "error")
    warnings = len(issues) - errors
    for skipped in skipped_checks(check_gold=check_gold):
        print(f"SKIPPED {skipped}")
    print(f"lint: {errors} error(s), {warnings} warning(s)")
    return 1 if errors else 0
