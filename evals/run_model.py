"""Model-in-the-loop eval: `python -m evals.run_model --arm governed|baseline|baseline_defs`.
OWNER: eval-runner order (wave 2). Plan section 6 "Model-in-the-loop eval", "Arms", "n and budget".
Local only (claude-code driver), never in CI. Refuses to start when projected cost would break the
remaining cap. Writes evals/results/model-<date>-<arm>.json (ArmResults) and updates spend.json.
"""

from __future__ import annotations


def main(argv: list[str] | None = None) -> int:
    raise NotImplementedError("eval-runner order")


if __name__ == "__main__":
    raise SystemExit(main())
