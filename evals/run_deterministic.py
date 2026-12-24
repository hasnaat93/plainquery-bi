"""Deterministic eval, no model, runs in CI: `python -m evals.run_deterministic [-k <case id>]`.
OWNER: gold order (wave 2). Writes evals/results/deterministic.json (DeterministicResults) and exits
non-zero on any failure. Plan section 6 "Deterministic eval".
"""

from __future__ import annotations


def main(argv: list[str] | None = None) -> int:
    raise NotImplementedError("gold order")


if __name__ == "__main__":
    raise SystemExit(main())
