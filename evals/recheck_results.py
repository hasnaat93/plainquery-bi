"""Recheck the published model-eval files against the stricter claim checker and the limit probe.
No model call. Run: `python -m evals.recheck_results` (add `--json` for every query). It writes nothing.

What it can and cannot do, stated by the file itself:

* The result files store, per case, the SQL that ran, the outcome kind and the score. They do not
  store the final answer text or its claims. The stricter checker works on those, so it cannot be
  rerun on the stored answers, and the script says so instead of guessing.
* It can rerun every stored SQL text on the hosted data and report any that returned exactly the
  query limit (200 rows) and had more rows behind it. Such a result was scored as complete before
  the limit probe existed. A score is never changed.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

from plainquery.config import EVAL
from plainquery.engine import execute_guarded
from plainquery.errors import PlainqueryError

RESULTS = Path(__file__).resolve().parent / "results"
ARMS = ("governed", "baseline")
LIMIT_TAIL = re.compile(r"\bLIMIT\s+200\s*;?\s*$", re.IGNORECASE)


def _probe(sql: str) -> dict[str, Any]:
    try:
        rows = execute_guarded(sql, EVAL).result
    except PlainqueryError as e:
        return {"status": "not_rerun", "reason": e.code}
    out: dict[str, Any] = {"status": "rerun", "row_count": rows.row_count}
    if LIMIT_TAIL.search(sql) and rows.row_count == 200:
        wider = execute_guarded(LIMIT_TAIL.sub("LIMIT 201", sql.rstrip()), EVAL).result
        out["cut_by_limit_200"] = wider.row_count > 200
    return out


def recheck() -> dict[str, Any]:
    arms: dict[str, Any] = {}
    for arm in ARMS:
        path = next(iter(sorted(RESULTS.glob(f"model-*-{arm}.json"))), None)
        if path is None:
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        cases = []
        for c in data["cases"]:
            has_answer_text = any(k in c for k in ("final_text", "claims", "final"))
            cases.append(
                {
                    "case_id": c["case_id"],
                    "outcome_kind": c["outcome_kind"],
                    "passed": c["passed"],
                    "final_answer_stored": has_answer_text,
                    "queries": [_probe(q) for q in c["sql_executed"]],
                }
            )
        arms[arm] = {"file": path.name, "prompt_hash": data["prompt_hash"], "cases": cases}
    queries = sum(len(c["queries"]) for a in arms.values() for c in a["cases"])
    answers = [c for a in arms.values() for c in a["cases"] if c["outcome_kind"] == "answer"]
    cut = [
        (arm, c["case_id"])
        for arm, a in arms.items()
        for c in a["cases"]
        for q in c["queries"]
        if q.get("cut_by_limit_200")
    ]
    return {
        "what": "recheck of the published model-eval files; scores are never changed",
        "stored_queries": queries,
        "answers_in_files": len(answers),
        "answers_with_final_text_stored": sum(c["final_answer_stored"] for c in answers),
        "stricter_checker_rerun_on_answers": False,
        "why_not": "the result files do not store final answer text or claims",
        "queries_cut_by_the_limit": [f"{a}:{c}" for a, c in cut],
        "largest_row_count_of_any_stored_query": max(
            (
                q.get("row_count", 0)
                for a in arms.values()
                for c in a["cases"]
                for q in c["queries"]
            ),
            default=0,
        ),
        "arms": arms,
    }


def main() -> int:
    report = recheck()
    if "--json" in sys.argv[1:]:
        print(json.dumps(report, indent=2))
    print(
        f"stored queries rerun: {report['stored_queries']}; answers in files: "
        f"{report['answers_in_files']}, with final text stored: "
        f"{report['answers_with_final_text_stored']}; queries cut by the limit: "
        f"{report['queries_cut_by_the_limit'] or 'none'} (largest result "
        f"{report['largest_row_count_of_any_stored_query']} rows)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
