---
name: add-metric
description: Add or change a governed metric in semantic/metrics.yaml. Use when someone gives a business definition for a number the assistant should answer (or asks to change an existing definition) and it must be written as a metric with an owner, a grain, dimensions and a gold test case.
---

# Add or change a governed metric

One metric per change. A governed metric is a definition in `semantic/metrics.yaml` that the compiler turns into guarded SQL. It is only done when a gold case proves the compiled result equals a hand-written query.

## Inputs (ask for any that are missing, do not guess)

- Business definition in words: what is counted, what is excluded and why. Check `docs/brief.md` first; the definitions there win.
- Owner: a team name, as in the existing `owner:` fields.
- Grain: what one row of the base data is, and which date the metric is cohorted on.
- Dimensions: which of the existing dimension ids (`site_type`, `region`, `carrier`, `parcel_size`, `compartment_size`) may group it. New dimensions are a separate change.
- Unit: `ratio`, `count` or `hours`.

## Steps
Run every command from the repo root with the project's Python (`.venv/Scripts/python` on Windows, `.venv/bin/python` on macOS and Linux, or prefix with `uv run --no-sync`). Below, `python` means that interpreter.

1. Read two existing metrics in `semantic/metrics.yaml` that are close to the new one, and the `default_filters`, `bases` and `dimensions` blocks. Reuse them. Write the new entry (or the edit) in the same style: `id`, `name`, `description`, `owner`, `grain`, `unit`, `synonyms`, `kind`, `base`, `expression`, `filters`, `time_dimension`, `time_mode`, `dimensions`, `caveats`, `version`.
2. Run the linter. A new metric has no gold case yet, so the first pass is `python -m plainquery.cli lint --no-gold`. Fix every ERROR. A hook runs the full lint after each edit of a YAML file in `semantic/` and sends failures back to you. For a new metric, the hook will report one expected error after step 1, `no_gold_case`, until step 3 adds the case. Any other error is a real problem.
3. Add one case to `evals/gold.yaml`: `id`, `category`, `question`, `metric_query` (the governed query), and `reference_sql`. Write `reference_sql` from `docs/brief.md`, in plain SQL with its own CTEs and its own inline predicates. Do not copy a `default_filters` predicate or the metric's `expression` from the YAML: `tests/evals/test_gold.py` fails on a copied predicate, and a copy would only prove the compiler agrees with itself. Use `round` only if the gold query truly needs it.
4. Run the full lint: `python -m plainquery.cli lint`. It fails with `no_gold_case` while the metric has no case.
5. Run the case: `python -m evals.run_deterministic -k <case id>`. It compiles the metric query, runs both queries through the guard and engine, and compares the result sets. If they differ, decide which side is wrong from the business definition, not from which is easier to change.
6. Run `python -m pytest tests/evals/test_gold.py tests/semantic -q`. A new gold case changes counts that `tests/evals/test_gold.py` pins (for example the total number of cases). Report what fails and ask before you update a pinned count. Do not edit `docs/acceptance.md` unless a criterion really changed, and then say which one and why.

## Output

Return, in this order:
- the diff of `semantic/metrics.yaml` and `evals/gold.yaml`;
- the last lines of `python -m plainquery.cli lint` (`lint: N error(s), N warning(s)`);
- the lines of `python -m evals.run_deterministic -k <case id>` (`ok` or `FAIL` per check, then `N failure(s)`);
- the result of step 6, including every failing test by name;
- one sentence: the definition hash of this metric changed (every metric edit changes it), so a recording in `recordings/` that used this metric will report `diverged` on replay and must be re-made by the person who owns the recordings.

## Limits

- Never edit `data/` (the database, `MANIFEST.json`, `GROUND_TRUTH.json`) and never edit the `policy` or `pii` fields in `semantic/schema.yaml` without asking first.
- Never reference or expose a column whose `pii` is `pseudonymous`, and never set such a column to `allow`.
- Never edit `recordings/` or `evals/results/`.
- One metric per change. Do not rename or retire other metrics, change `default_filters`, or add dimensions in the same change.
- Do not bump `as_of` or `timezone`.
- If the definition is ambiguous in `docs/brief.md`, ask the owner a question instead of choosing.
