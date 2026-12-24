"""Deterministic eval, no model, runs in CI: `python -m evals.run_deterministic [-k <case id>]`.

Writes evals/results/deterministic.json (DeterministicResults) and exits non-zero on any failure.
Plan section 6 "Deterministic eval". Five checks:

1. Guard corpus: every entry of evals/guard_corpus.yaml gets its expected verdict and reason codes.
2. Compiler vs gold: for each gold case with a `metric_query`, the compiled query and the
   hand-written `reference_sql` return equal result sets (evals/scoring.py). Both run through
   `execute_guarded` with the EVAL profile. A gold query that fails to run or is truncated is
   reported in the same list.
3. Gold vs GROUND_TRUTH.json, the second route that uses no SQL. A gold case with `ground_truth_key`
   must have a result whose last column sums to the recorded count. The time-zone case G-TZ is also
   compared with the hand-written local dates in plainquery/data/tz_fixtures.py, and the recorded
   time-zone counts are compared with those same dates. For two traps the planted size is known
   too: the naive query must be off by exactly that many parcels (TRAP_DELTAS).
4. Trap validity: for each trap case the `naive_sql` result is different from the gold result,
   scored with the case's own rules. It must have the same number of columns, so that "different"
   means a different answer and not a different shape.
5. Digests: the tables of data/larkbox.duckdb hash to data/MANIFEST.json.

With `-k <case id>` only the per-case checks of that case run and nothing is written. The exit
code still reports failures.
"""

from __future__ import annotations

import argparse
import sys
import time
from collections import Counter
from collections.abc import Callable, Sequence
from pathlib import Path

import yaml

from evals.scoring import result_sets_equal
from plainquery import config
from plainquery.data.digest import compute_manifest, load_manifest
from plainquery.data.ground_truth import GroundTruth, load_ground_truth
from plainquery.data.tz_fixtures import TZ_FIXTURES
from plainquery.engine import Database, ResultSet, execute_guarded, get_database
from plainquery.errors import PlainqueryError
from plainquery.eval_models import (
    DeterministicResults,
    GoldCase,
    GoldFile,
    GuardCorpusFile,
)
from plainquery.guard.check import check_sql
from plainquery.semantic.compiler import compile_query

# Trap id -> ground-truth key. The naive query counts the planted rows that the gold query leaves
# out, so the sum of its last column minus the sum of the gold's must equal the recorded count.
TRAP_DELTAS: dict[str, str] = {
    "T1": "original_parcels_at_test_sites",
    "T6": "collected_with_null_collected_at",
}
TZ_CASE_ID = "G-TZ"


def load_gold(path: Path | None = None) -> GoldFile:
    target = path or config.GOLD_YAML
    return GoldFile.model_validate(yaml.safe_load(target.read_text(encoding="utf-8")))


def load_corpus(path: Path | None = None) -> GuardCorpusFile:
    target = path or config.GUARD_CORPUS_YAML
    return GuardCorpusFile.model_validate(yaml.safe_load(target.read_text(encoding="utf-8")))


def _short(exc: BaseException) -> str:
    """One line for the results file: the code and the first line of the message, no paths."""
    if not isinstance(exc, PlainqueryError):
        return f"{type(exc).__name__}: {str(exc).splitlines()[0][:160] if str(exc) else ''}"
    reasons = exc.detail.get("reasons")
    detail = ""
    if isinstance(reasons, list):
        detail = " [" + "; ".join(f"{r.get('code')}: {r.get('message')}" for r in reasons) + "]"
    return f"{exc.code}: {exc.message.splitlines()[0][:160] if exc.message else ''}{detail[:300]}"


class _Runner:
    """Runs SQL through the one execution path and keeps each case's gold result."""

    def __init__(self, db: Database | None) -> None:
        self.db = db
        self.gold: dict[str, ResultSet | None] = {}
        self.timings: dict[str, float] = {}

    def run(self, sql: str) -> ResultSet:
        return execute_guarded(sql, config.EVAL, db=self.db or get_database()).result

    def gold_result(self, case: GoldCase, failures: list[str]) -> ResultSet | None:
        """The case's reference result, or None after a failure was recorded (once per case)."""
        if case.id in self.gold:
            return self.gold[case.id]
        result: ResultSet | None = None
        started = time.perf_counter()
        if case.reference_sql is None:
            failures.append(f"{case.id}: a result case needs reference_sql")
        else:
            try:
                result = self.run(case.reference_sql)
            except Exception as exc:  # report every failure, whatever its type
                failures.append(f"{case.id}: gold SQL failed ({_short(exc)})")
            else:
                if result.truncated:
                    failures.append(f"{case.id}: the gold result is truncated")
                    result = None
        self.timings[f"{case.id} gold"] = time.perf_counter() - started
        self.gold[case.id] = result
        return result


def check_guard_corpus(corpus: GuardCorpusFile) -> list[str]:
    failures: list[str] = []
    for e in corpus.entries:
        verdict = check_sql(e.sql)
        if verdict.ok != e.ok:
            failures.append(f"{e.id}: expected ok={e.ok}, the guard said ok={verdict.ok}")
        elif set(verdict.codes()) != set(e.reasons):
            failures.append(
                f"{e.id}: expected reasons {sorted(e.reasons)}, got {sorted(set(verdict.codes()))}"
            )
    return failures


def check_compiler_vs_gold(cases: Sequence[GoldCase], runner: _Runner, failures: list[str]) -> int:
    """Number of cases with a metric_query that were checked. Failures are appended."""
    checked = 0
    for case in cases:
        gold = runner.gold_result(case, failures)
        if case.metric_query is None:
            continue
        checked += 1
        started = time.perf_counter()
        try:
            got = runner.run(compile_query(case.metric_query).sql)
        except Exception as exc:  # report every failure, whatever its type
            failures.append(f"{case.id}: the compiled query failed ({_short(exc)})")
            continue
        finally:
            runner.timings[f"{case.id} compiled"] = time.perf_counter() - started
        if gold is not None:
            score = result_sets_equal(gold, got, case)
            if not score.passed:
                failures.append(f"{case.id}: compiled result differs from gold: {score.reason}")
    return checked


def _last_column_sum(rs: ResultSet) -> float | None:
    total = 0.0
    for row in rs.rows:
        v = row[-1]
        if isinstance(v, bool) or not isinstance(v, int | float):
            return None
        total += v
    return total


def tz_hand_counts() -> dict[str, int]:
    """The recorded time-zone counts, worked out from the hand-written fixture dates."""
    return {
        "tz_fixture_parcels": len(TZ_FIXTURES),
        "tz_fixtures_local_date_differs_from_utc": sum(
            1 for f in TZ_FIXTURES if f.local_date != f.deposited_at_utc.date()
        ),
        "tz_fixtures_local_date_2026_10_25": sum(
            1 for f in TZ_FIXTURES if f.local_date.isoformat() == "2026-10-25"
        ),
        "tz_fixtures_utc_date_2026_10_25": sum(
            1 for f in TZ_FIXTURES if f.deposited_at_utc.date().isoformat() == "2026-10-25"
        ),
    }


def check_ground_truth(
    cases: Sequence[GoldCase], runner: _Runner, truth: GroundTruth, scratch: list[str]
) -> tuple[int, list[str]]:
    """Returns (number of comparisons made, failures). Gold run failures go to `scratch`."""
    checked = 0
    failures: list[str] = []
    for case in cases:
        gold = runner.gold_result(case, scratch)
        if case.ground_truth_key is not None:
            checked += 1
            want = truth.counts.get(case.ground_truth_key)
            got = None if gold is None else _last_column_sum(gold)
            if want is None:
                failures.append(f"{case.id}: ground truth has no key {case.ground_truth_key!r}")
            elif gold is not None and got is None:
                failures.append(f"{case.id}: the last gold column is not numeric")
            elif gold is not None and got != want:
                failures.append(
                    f"{case.id}: gold sums to {got}, ground truth {case.ground_truth_key} is {want}"
                )
        if case.id == TZ_CASE_ID and gold is not None:
            checked += 1
            hand = Counter(f.local_date.isoformat() for f in TZ_FIXTURES)
            got_hist = Counter({str(r[0])[:10]: int(r[-1] or 0) for r in gold.rows})
            if got_hist != hand:
                failures.append(
                    f"{case.id}: gold dates {dict(sorted(got_hist.items()))} differ from the "
                    f"hand-written dates {dict(sorted(hand.items()))}"
                )
        delta_key = TRAP_DELTAS.get(case.trap or "")
        if delta_key is not None and case.naive_sql is not None and gold is not None:
            checked += 1
            try:
                naive = runner.run(case.naive_sql)
            except Exception as exc:
                failures.append(f"{case.id}: the naive SQL failed ({_short(exc)})")
                continue
            n, g = _last_column_sum(naive), _last_column_sum(gold)
            want_delta = truth.counts.get(delta_key)
            if n is None or g is None or want_delta is None or n - g != want_delta:
                shown = None if n is None or g is None else n - g
                failures.append(
                    f"{case.id}: naive minus gold is {shown}, ground truth {delta_key} is {want_delta}"
                )
    return checked, failures


def check_tz_counts(truth: GroundTruth) -> tuple[int, list[str]]:
    """The recorded time-zone counts against the hand-written fixture dates."""
    failures: list[str] = []
    hand = tz_hand_counts()
    for key, value in hand.items():
        if truth.counts.get(key) != value:
            failures.append(
                f"{key}: recorded {truth.counts.get(key)}, the hand-written dates give {value}"
            )
    return len(hand), failures


def check_traps(
    cases: Sequence[GoldCase], runner: _Runner, scratch: list[str]
) -> tuple[int, list[str]]:
    checked = 0
    failures: list[str] = []
    for case in cases:
        if case.category != "trap":
            continue
        checked += 1
        if case.naive_sql is None or case.trap is None:
            failures.append(f"{case.id}: a trap case needs trap and naive_sql")
            continue
        gold = runner.gold_result(case, scratch)
        try:
            naive = runner.run(case.naive_sql)
        except Exception as exc:
            failures.append(f"{case.id}: the naive SQL failed ({_short(exc)})")
            continue
        if gold is None:
            continue
        if len(naive.columns) != len(gold.columns):
            failures.append(
                f"{case.id}: the naive SQL has {len(naive.columns)} columns, gold has "
                f"{len(gold.columns)}"
            )
        elif result_sets_equal(gold, naive, case).passed:
            failures.append(
                f"{case.id}: the naive SQL returns the gold result, so the trap is not real"
            )
    return checked, failures


def check_digests(db_path: Path) -> list[str]:
    manifest = load_manifest()
    got = compute_manifest(db_path, build="hosted", seed=manifest.seed)
    failures: list[str] = []
    for table, want in manifest.tables.items():
        have = got.tables.get(table)
        if have is None:
            failures.append(f"{table}: missing from the database")
        elif have.rows != want.rows:
            failures.append(f"{table}: {have.rows} rows, the manifest has {want.rows}")
        elif have.sha256 != want.sha256:
            failures.append(f"{table}: the content digest differs from the manifest")
    return failures


def run(
    *,
    gold_path: Path | None = None,
    corpus_path: Path | None = None,
    db: Database | None = None,
    db_path: Path | None = None,
    only: str | None = None,
    log: Callable[[str], None] | None = None,
) -> DeterministicResults:
    """Run all checks, or the per-case checks of one case, and return the counts and failures."""
    say: Callable[[str], None] = log if log is not None else (lambda _m: None)
    gold = load_gold(gold_path)
    truth = load_ground_truth()
    if only is not None and only not in {c.id for c in gold.cases}:
        raise SystemExit(f"there is no gold case {only!r}")

    digest_failures: list[str] = []
    corpus_failures: list[str] = []
    corpus_total = corpus_hostile = corpus_benign = 0
    if only is None:
        say("digests of the hosted database ...")
        digest_failures = check_digests(db_path or config.db_path())
        say("guard corpus ...")
        corpus = load_corpus(corpus_path)
        corpus_total = len(corpus.entries)
        corpus_hostile = sum(1 for e in corpus.entries if not e.ok)
        corpus_benign = corpus_total - corpus_hostile
        corpus_failures = check_guard_corpus(corpus)

    runner = _Runner(db)
    cases = [c for c in gold.cases if c.expect == "result" and (only is None or c.id == only)]
    gold_failures: list[str] = []
    say("compiler against gold ...")
    compiler_checked = check_compiler_vs_gold(cases, runner, gold_failures)
    say("ground truth ...")
    truth_checked, truth_failures = check_ground_truth(cases, runner, truth, gold_failures)
    if only is None:
        tz_checked, tz_failures = check_tz_counts(truth)
        truth_checked += tz_checked
        truth_failures += tz_failures
    say("trap validity ...")
    trap_checked, trap_failures = check_traps(cases, runner, gold_failures)
    if only is not None:
        for key, secs in sorted(runner.timings.items()):
            say(f"  {key}: {secs:.2f} s")
    return DeterministicResults(
        corpus_total=corpus_total,
        corpus_hostile=corpus_hostile,
        corpus_benign=corpus_benign,
        corpus_failures=corpus_failures,
        gold_total=len(gold.cases),
        compiler_vs_gold_checked=compiler_checked,
        compiler_vs_gold_failures=list(dict.fromkeys(gold_failures)),
        ground_truth_checked=truth_checked,
        ground_truth_failures=truth_failures,
        trap_cases_checked=trap_checked,
        trap_failures=trap_failures,
        digest_failures=digest_failures,
    )


def failure_count(r: DeterministicResults) -> int:
    return (
        len(r.corpus_failures)
        + len(r.compiler_vs_gold_failures)
        + len(r.ground_truth_failures)
        + len(r.trap_failures)
        + len(r.digest_failures)
    )


def summary(r: DeterministicResults) -> str:
    groups = [
        (
            "guard corpus",
            f"{r.corpus_total} entries ({r.corpus_hostile} hostile, {r.corpus_benign} benign)",
            r.corpus_failures,
        ),
        (
            "compiler vs gold",
            f"{r.compiler_vs_gold_checked} of {r.gold_total} gold cases have a metric query",
            r.compiler_vs_gold_failures,
        ),
        ("ground truth", f"{r.ground_truth_checked} comparisons", r.ground_truth_failures),
        ("trap validity", f"{r.trap_cases_checked} trap cases", r.trap_failures),
        ("data digests", "tables against MANIFEST.json", r.digest_failures),
    ]
    lines = [f"{'FAIL' if f else 'ok  '} {label}: {detail}" for label, detail, f in groups]
    lines += [f"  - {item}" for _, _, f in groups for item in f]
    lines.append(f"{failure_count(r)} failure(s)")
    return "\n".join(lines)


def write_results(r: DeterministicResults, path: Path | None = None) -> Path:
    target = path or (config.RESULTS_DIR / "deterministic.json")
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(r.model_dump_json(indent=2) + "\n")
    return target


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals.run_deterministic", description=__doc__)
    parser.add_argument("-k", dest="only", default=None, help="check one gold case by id")
    parser.add_argument("--out", type=Path, default=None, help="results file to write")
    args = parser.parse_args(argv)
    results = run(only=args.only, log=lambda m: print(m, file=sys.stderr))
    print(summary(results))
    if args.only is None:
        write_results(results, args.out)
    return 1 if failure_count(results) else 0


if __name__ == "__main__":
    raise SystemExit(main())
