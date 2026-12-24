"""`plainquery eval`: the two evals.

    plainquery eval det [-k CASE]                   deterministic eval, no model (evals/run_deterministic.py)
    plainquery eval model --arm governed ...        model-in-the-loop eval (evals/run_model.py), local only

`eval model` takes exactly the flags of `python -m evals.run_model` (they are defined once, there).
The `evals` folder is not part of the installed package, so both commands need the repository root
as the working folder.
"""

from __future__ import annotations

import argparse
from typing import Any


def add_parser(sub: Any) -> None:
    p = sub.add_parser("eval", help="run the deterministic eval or the model-in-the-loop eval")
    p.set_defaults(command="eval")
    ps = p.add_subparsers(dest="eval_command", required=True)
    det = ps.add_parser("det", help="deterministic eval (no model, runs in CI)")
    det.add_argument("-k", dest="case", default=None, help="only this gold case id")
    model = ps.add_parser("model", help="model-in-the-loop eval (local, claude-code driver)")
    try:
        from evals.run_model import add_arguments
    except ImportError:  # run outside the repository: report it when the command runs
        model.set_defaults(model_flags_missing=True)
    else:
        add_arguments(model)


def run(args: argparse.Namespace) -> int:
    if args.eval_command == "det":
        try:
            from evals.run_deterministic import main as det_main
        except ImportError:
            print("eval det: the evals folder was not found; run this from the repository root")
            return 2
        return int(det_main(["-k", args.case] if args.case else []))
    if getattr(args, "model_flags_missing", False):
        print("eval model: the evals folder was not found; run this from the repository root")
        return 2
    from evals.run_model import run as run_model

    return int(run_model(args))
