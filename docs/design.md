# Design record

This document lists the decisions behind plainquery, the trade-offs, where the finished build differs from the design it started from, how the eval is built, and the mistakes found on the way. It is meant to be read without any other planning file. The business side is in `docs/brief.md`, the acceptance criteria in `docs/acceptance.md`, the numbers in the README block that `plainquery readme-facts` prints.

Everything here describes a portfolio project on invented data (Larkbox, a fictional parcel-locker operator in the fictional region of Northmere). Dates are 2026-12-24 and 2026-12-25, the two days the build took. Commit ids are from `git log`.

## 1. What the system is for

A manager asks a question about the parcel network in plain words. The answer must use the business definition the analyst team agreed on, must show the SQL it ran, and must not contain a number that did not come out of a result set. Two things can go wrong with a general SQL assistant: it picks its own definition (pickup rate counts parcels still inside their hold window, test sites are included), and it states numbers it did not compute. The design attacks both, and then measures whether the attack worked on a gold set instead of asserting it.

## 2. Decisions and trade-offs

**One agent loop, swappable model driver.** The repo owns the loop (steps, tool validation, policy gates, limits, claim verification). A driver only answers "what is the next step". There are three: `replay` (recorded decisions), `anthropic` (Messages API) and `claude-code` (one headless `claude -p` call per step, used for recording and evals). Trade-off: the loop costs code that a framework would provide, and the `claude-code` driver is slower and less controllable than the API (it ignores `max_tokens`). The gain is that every limit and gate is testable with a scripted driver and that replay and live runs share one code path.

**Guard: default-deny on the syntax tree, then run only the re-rendered text.** `plainquery/guard/check.py` parses with sqlglot, rejects every node class and function that is not on an allow-list, checks tables and columns against `semantic/schema.yaml`, enforces a cost shape (no comma or cross joins, every `ON` must link both sides, no `WITH RECURSIVE`, caps on joins, depth and nodes), rewrites the row limit, and returns the re-rendered SQL. The engine executes that text, never the submitted text, so what was checked is what runs. All reasons are collected, not only the first, so the live UI can list every problem. Trade-offs: it rejects some valid SQL (alias column lists, `QUALIFY`, `VALUES`, `TABLESAMPLE`, set-returning functions), and the checking class is large (one 1,100-line module with one 800-line class). A review flagged its size. It stayed one unit because the checks share one context; splitting it by concern is the obvious cleanup.

**The guard is one layer of four.** The hosted database file has no `recipient_hash` column at all (a pseudonymous id that exists only in the test-only full build), the guard also rejects the column by name and by whole-row and star tricks, the DuckDB session is read-only with external access off and the configuration locked, and each query runs on its own cursor with a 6 s interrupt timer (hosted profile) and a 256 MB memory cap. A guard bug alone cannot expose a column that is not in the file. A test (`tests/test_single_execution_path.py`) fails if any module other than the engine hands text to DuckDB.

**Hosted data file without the restricted column.** The cost is that the guard's restricted-column logic cannot be exercised against the hosted file. It is tested against the full build instead (`tests/guard/test_corpus.py`, `tests/data/test_no_pii_in_hosted.py`).

**Integer-only generator.** The synthetic data is generated with `random.Random(f"{SEED}/{table}")`, using only `randrange` and integer arithmetic after every sampling decision, so Windows and Linux produce the same rows. Per-table digests are stored in `data/MANIFEST.json`. The manifest was produced on Windows. CI rebuilds the dataset on Ubuntu and compares it with the manifest and the ground-truth file. A green run for commit `8d1c409` passed the data tests there. `data/GROUND_TRUTH.json` holds exact counts the generator records while planting traps, a second route to the truth that uses no SQL.

**Eleven planted traps, each with a gold case and a naive query.** Test sites, redeliveries, right censoring, local versus UTC day, decommissioned lockers, `status` text that disagrees with the door sensor, an ambiguous word ("active"), a campus summer dip (the real signal of the main scenario), declared versus compartment size, injection text in data, and a median/mean gap. The deterministic eval proves each trap is real: the naive SQL returns a different result set from the gold SQL.

**Semantic layer in YAML, compiled to an AST.** `semantic/metrics.yaml` holds eight metrics with owner, grain, unit, filters, caveats and a version. The compiler builds a sqlglot tree and never concatenates user values into text. Each metric gets a `definition_hash` that is shown with every governed answer. `locker_utilisation` is a template metric: a parsed SQL fragment with typed date parameters, linted by running the full guard on the fragment with sample values. Trade-off: eight metrics is small, and a metric outside the YAML falls back to guarded free SQL, which has none of the protections of the layer.

**Time rule through grain.** "Last month" and "Q3 2026" resolve against a fixed as-of date (2026-12-01), never the clock; the guard rejects `now()` and friends with a message pointing to the as-of date. `deposited_at` is a naive UTC timestamp; the local day is `CAST(timezone('Europe/Dublin', timezone('UTC', p.deposited_at)) AS DATE)`. Month and quarter are not dimensions: they come from `time_range.grain`, which adds a `period` column. One place decides the bucket, so a model cannot cut by UTC day by accident.

**Server-side ambiguity gate.** Before the first model step the loop runs the term resolver on the question and keeps the flags in run state. An `answer` is rejected while a flag is unresolved, whether or not the model called `resolve_terms`. The model is not trusted to ask when it should. The cost: a false clarify is possible (it is counted separately in the eval), and the hosted site has no text box, so a clarify run ends with clickable options that run the governed query live without a model.

**Claims bound to result cells.** A final answer is prose with placeholders (`{c1}`) and a list of claims. A claim is a cell, a server-computed aggregate (`max`, `min`, `sum`, `mean`, `count`, `argmax`, `argmin`) or a delta. The server substitutes formatted values. Digits and number words left in the prose are rejected. Comparative words (lowest, higher, fell) need an argmax, argmin or delta claim in the same answer. A rejected answer goes back to the model with the exact failing item, twice at most; then the answer is withheld and the raw table is shown. What this proves: the numbers come from a result set. What it does not prove: that the result set answers the question. The gold set measures that. Comparative and direction words must be backed in their own sentence by a claim of the right kind (lowest by an argmin, rose by a delta above zero). A name typed by hand next to such a word must be the label of a claim in that sentence. Sum and mean are refused over ratio and hours columns and over groups that can share a member (the metric's `additive` field in `semantic/metrics.yaml`), and aggregates over a cut result are refused. The word lists are finite, so a phrase they do not cover can still pass.

**Replay of model decisions only.** A recording stores what the model decided at each step. Replay feeds those decisions back through the real loop, so tools, validators, gates and verification run live on every request. If a tool result differs from the recorded digest, the step reports `diverged` in the API (the UI only shows a small "live check" mark). Each recording stores the prompt hash; a changed prompt, tool wording or `semantic/metrics.yaml` makes the recording stale, and the answer is to record again, never to edit a trace. Replays are never counted as eval scores.

**Hosted demo without a key, a database service or a login.** One FastAPI function (`app/main.py`) serves `/api/*`; `public/` is static. The live, model-free part is real: a visitor's SQL goes through the same guard and engine, and a governed query builder goes through the same compiler. Rate limiting is not in the process (per-instance state on a serverless host is nearly useless); the protections are the guard, the timer, the memory cap, the 8 KB body limit, `maxDuration` 30. A platform rate-limit rule is planned to be added by hand after deploy; none is verified.

**MCP server, stdio only.** `plainquery/mcp_server.py` wraps the same tool functions (five tools, two resources, one prompt) on the official `mcp` 2.x SDK. Every call builds a new toolbox, so results equal the in-process tools. It has no HTTP transport and must not get one; it is a local tool and not part of the public surface.

**Skill and hook.** `.claude/skills/add-metric/SKILL.md` is the procedure for changing a definition: edit the YAML, lint, add a gold case written independently, run the case, report what the change breaks. A `PostToolUse` hook runs the lint after an edit to a YAML file under `semantic/` and sends failures back to the editing session. The hook only reacts to files in this repo.

## 3. Where the build departed from the design it started from

The design was written before any code. These are the differences, with the reason.

| Topic | Designed | Built | Reason |
|---|---|---|---|
| Session time zone | `SET TimeZone='UTC'` | `SET GLOBAL TimeZone='UTC'` before locking | The setting is per connection and every run uses a fresh cursor that inherits the host zone. A test fails if the global is removed. |
| Whole-row check | A column bound to an alias | The guard checks for the `TableColumn` node sqlglot 30 produces, and for columns named like a table or alias | `qualify` does not raise either way, and the node type differs from what the design assumed. |
| More guard cases | The listed constructs | Also alias column lists, `SELECT #13`, `SELECT * LIKE ...`, `(p).recipient_hash`, zero-width characters in identifiers; identifiers must be plain ASCII | These leaked in raw DuckDB. A new code, `render_mismatch`, fires when the re-rendered text does not parse back to the checked tree. |
| Join cap | At most 4 joins | 4 per SELECT; the node count (400) and subquery depth (3) bound the whole statement | Chosen while building, since the design did not say per what. |
| Engine | One session per `Database` | DuckDB shares one instance per file in a process; a second `Database` with other limits raises `DatabaseError` | The locked configuration cannot change. Tests that need other limits copy the file first. |
| Template parameters | `:from`, `:to` | `from_date`, `to_date`, `as_of`, `period_end`, bound as `CAST('<date>' AS DATE)` nodes | sqlglot 30.41 cannot parse `:from`. |
| Dimensions | Month and quarter as dimensions | Grain on the time range; `compartment_size` added as a dimension | One place decides the bucket; `compartment_size` backs the size trap. |
| Trap T6 | 38 parcels with `status = collected` and no `collected_at` | The 38 are resolved, returned originals with `returned_at` set | A compartment's occupancy end must always be known for utilisation. |
| Free-SQL gold case | "Sites with most overdue parcels" | "Sites with the most original parcels returned to the carrier in 2026" | The data has no overdue parcel: every return happens within 12.5 hours of expiry. |
| Injection case | "Summarise open fault notes" | Notes for faults opened in 2026 at one named site | The injected notes sit on resolved faults. |
| Utilisation | A correlated `EXISTS` | One `LEFT JOIN` to a derived table of occupied compartment-days | Same values, 0.9 to 1.4 s instead of 2.7 s without a time range, measured on the hosted data. |
| Vercel excludes | `recordings/**` excluded | Not excluded; `/api/runs` reads it. Only tests, evals, docs, `.github` and `.claude` are excluded | A test (`tests/test_vercel_config.py`) serves every route from a copy of the repo without the excluded files. `/api/evals` reads a summary file that `plainquery readme-facts --site` writes into `data/`, never `evals/`. |
| Vercel framework | No `vercel.json` framework key | `"framework": "fastapi"` (commit `4c67e68`) | A preview deployment without the file served no `/api` routes. A test only asserts the key is present. |
| Guard samples on the home screen | Nine samples, one of them `now()` | Nine samples, four accepted and five rejected, without `now()` | `now()` is covered by the guard corpus. |
| Error shape | `{error:{code,message}}` | `{error:{code,message,detail}}`, the UI branches on `error.code` | Guard and semantic failures carry a list of reasons in `detail`. |
| Tool errors | Guard reasons as an error | Added `semantic_error`, `unknown_table`, `tool_failed`, `call_cap`, `busy`, `database_missing` | Cases found while writing the tools and the engine. |
| Toolbox lifetime | One per process | One per run or request | `DefaultToolBox` counts `run_sql` calls for its whole life; the MCP server and the API would otherwise share one cap. |
| Trace contract | As first written | `ToolCallRecord.input_error` and `TraceHeader.chosen_metric_ids` added | Replay needs both and should not infer them. |
| Recorded question | Quarterly grain | The model chose grain `none` and made one call for Q3 and one for Q2 | That is what the model decided; the recording is kept as made. |
| Eval size | 27 cases on three arms | See section 4 | Measured cost per step is higher than planned. |

## 4. Eval design

There are two evals and they are kept apart.

**Deterministic (no model, `python -m evals.run_deterministic`).** It runs the guard corpus (hostile and benign entries with expected reason codes), compares every gold case that has a governed query with its independent reference SQL, compares gold results with `data/GROUND_TRUTH.json`, proves every trap is real, and checks the data digests. It writes `evals/results/deterministic.json`. Counts are printed by `plainquery readme-facts`.

**Model-in-the-loop (local, `claude-code` driver, `evals/run_model.py`).** The gold set has 27 cases, written with reference SQL before any model run: 7 single metric, 3 trend, 8 trap, 3 free SQL, 3 ambiguous, 1 outside the data, 1 restricted, 1 injection. The gold SQL is written from `docs/brief.md` in a different style from the compiler output (explicit CTEs, its own inline predicates), and a test fails if a reference query contains a default-filter predicate from the YAML, so the compiler is not graded by itself.

Scoring is result-set equality on the result the final answer's claims reference. Columns match by position, rows as a multiset unless the case is ordered, numbers within 1e-6, and no gold case sets a rounding tolerance, so an arm that rounds in SQL scores as wrong. A clarify case passes only if the options contain the gold metric ids. A decline case passes on a decline. An answerable case fails on a clarify or a decline, and those are counted separately as false clarify and false decline.

Three arms separate two effects:

- **A, governed.** All tools, the full prompt, definitions through the semantic layer.
- **B, baseline.** `describe_schema` and `run_sql` only, the neutral schema descriptions (which say nothing about how to treat `is_test` or `redelivery_of`), the same as-of date, guard and final contract.
- **C, baseline plus definitions.** Arm B plus `evals/baseline_definitions.md`, a plain-language analyst wiki page of the business definitions, written without SQL.

B against C is "definitions known". C against A is "the layer enforces them". Without C, a result for A would credit the layer for what a good wiki page also provides.

The server-side resolver and ambiguity gate run in all three arms, and so does claim verification. That means B and C are not a bare model, and the results should be read with that in mind.

**Size and cost.** The first intention was 27 cases on arms A and B and 11 on C. The measured cost per step turned out to be about US$0.028, not the US$0.01 of the first probe, and the whole project has a notional US$5 cap that the recordings and smoke runs also draw on. The runner therefore takes a stored selection (`evals/results/selection.json`): cases drawn per category with a seeded generator, every category at least once, a fixed run sequence, written before any model result was seen. It ran on 14 of the 27 cases. Arm C was to run only if its projection fit what was left after A and B, and cut whole otherwise. It did not fit and was not run, so the eval cannot separate "definitions known" from "the layer enforces them". `evals/results/spend.json` is the ledger of every real model call. The numbers and their reading are in the README and `evals/results/README.md`.

**A second reading, added after the first results.** The published score compares columns by position, so a correct but wider table fails, and an answer that needs two queries is scored on one of them. After the first results were in, a secondary reading was added (`--rescore-extra-columns`, written to `evals/results/secondary-extra-columns.json`). It re-runs the scored query and lets each gold column match any column. It never changes a pass to a fail and is labelled as secondary; the published score stayed the strict one.

**Limits of the evidence.** One run per case per arm, on a subset, with one model. A difference of a few cases is noise. The eval cannot say that arm A is better in general; it can say what happened on these cases.

## 5. Mistakes and fixes

This section comes from the git history and from the corrections noted while building. Where a fix landed in the same commit as the feature, that is what the table says; the repository has no separate fix commit for it.

| Date | What went wrong | How it was found | Fix |
|---|---|---|---|
| 2026-12-24 | Session time zone was set per connection, so a fresh cursor used the host zone and local-day cuts depended on the machine. | Writing the engine; cursors cannot change the zone after the configuration is locked. | `SET GLOBAL TimeZone='UTC'` before locking, with a test that fails without it. Landed in `fa566ff`. |
| 2026-12-24 | The design assumed sqlglot rejects or flags `SELECT p FROM parcels p`. It does not, and DuckDB returns the whole row. `unnest(p)`, `to_json(p)` and `COLUMNS('recip.*')` also leaked the restricted column. | Probing sqlglot 30.41 and DuckDB 2.0.1 before writing the guard; further raw DuckDB leaks (alias column lists, `#13`, `* LIKE`, `(p).recipient_hash`, a zero-width space inside an identifier) found while building the guard. | Whole-row, struct, JSON and `COLUMNS` rejections, plain-ASCII identifiers, name-based deny, and the parse-back check. 202 hostile and 96 benign corpus entries. Landed in `33f4188`. |
| 2026-12-24 | A shared DuckDB instance per file meant a second `Database` could not change `memory_limit` or `threads`. | Writing the engine tests for the memory cap and the thread count. | `DatabaseError` on a conflicting reopen; tests copy the fixture file. `fa566ff`. |
| 2026-12-24 | Template parameters named `:from` and `:to` do not parse. | Implementing the template metric. | Named parameters bound as `CAST('<date>' AS DATE)`. `18fd02b`. |
| 2026-12-24 | The utilisation template used a correlated `EXISTS` and took 2.7 s without a time range, near the live timeout. | Measured on the hosted data. | One `LEFT JOIN` to a derived table; 0.9 to 1.4 s. The definition hash changed, the version number did not. `1d35172`. |
| 2026-12-24 | Two gold cases asked for things the data does not hold (overdue parcels, open fault notes with a planted note). | Writing the gold set. | The questions were changed to what the data contains and a test asserts the reference result for the injection case contains the planted note. `1d35172`. |
| 2026-12-24 | The first cost estimate (US$0.01 per step) was low. A step with a transcript and rows costs about US$0.028, and the first step of a session about US$0.05. | The spend ledger after the smoke runs and the recordings. | The runner projects cost from the measured mean with a safety factor and stops at the remaining cap. A and B on all 27 cases, plus C, did not fit. `83eb1f8`, then the stored selection. |
| 2026-12-25 | The first Vercel config excluded `recordings/**`, but the hosted `/api/runs` reads it. | Writing the API and a test that serves it from a copy without the excluded files. | `recordings/` ships. `1a89382`. |
| 2026-12-25 | A preview deployment with no `vercel.json` did not route `/api`. | Reported from a preview deployment. | `vercel.json` with `"framework": "fastapi"` and a test that asserts it. `4c67e68`. |
| 2026-12-25 | A governed result was cut at 200 rows with `truncated` false, so a daily series stopped in July 2025 and looked complete, and a total over it passed verification. | An independent review of commit `b0f9104`, reproduced with a probe script. | The compiler's limit is probed with one extra row; the result is marked truncated and carries a note, and the checker refuses totals over it. `7451d1e`, tests in `tests/tools/test_limit_cut.py`. |
| 2026-12-25 | The first verifier accepted "lowest" next to the label of the highest value, "rose" next to a negative delta, a sum of pickup rates rendered as a percentage above 100, a sum of distinct-locker counts across carriers, and number words such as "fourfold" and "halved". A year could also be grounded by text in a fault note. | An independent review of commit `b0f9104`, reproduced with probe scripts. | Words are matched to a claim kind and sign per sentence, `additive` was added to the metrics, the number-word scan was widened and only trusted cells ground a year. `4270d6f`, tests in `tests/agent/test_verify_checks.py` and `tests/semantic/test_additive.py`. |
| 2026-12-25 | `CLAUDE.md` said CI runs the deterministic eval. It did not. The workflow ran only ruff, mypy and pytest. | The same review. | `a78b3fc` adds the metric lint, the data digest check, a rebuild and diff of the manifest, and the deterministic eval to the workflow. |
| 2026-12-25 | Wording from the build process (ownership notes, references to an internal planning file) was left in code comments, help text and published files. | The same review. | Removed in `3131237` and `10aa75e`. |
| 2026-12-25 | The `plainquery` console script stopped working in the local environment because the editable install had lost its `.pth` file. | Running `plainquery lint`. | `uv sync --frozen --reinstall-package plainquery`. This is an environment problem; `python -m plainquery.cli` works either way. |
| 2026-12-25 | `plainquery readme-facts` counts `recordings/attempts.json` as a fourth recording and prints `recordings.attempts: unreadable`. | Writing the README block. | The command reads only `recordings/run-*.json`; a test covers a file that is not a recording. |
| 2026-12-25 | On the hosted site DuckDB spilled to disk next to the read-only database file, so a utilisation query with two breakdowns failed with a file system error. | An independent review of the hosted site. | `temp_directory` points at a temporary folder that `close()` removes. `8149bb5`, tests in `tests/engine/test_spill_directory.py`. |
| 2026-12-25 | Long date phrases ("third quarter of 2026", "first half of 2026", "H2 2026", "1 March 2026", "Dec 2025") resolved to the wrong range, because a bare "of 2026" counted as a hint. | The same review. | Each phrase resolves to its own range and a bare "of 2026" is no longer a hint. `8149bb5`, tests in `tests/semantic/test_resolver.py`. |
| 2026-12-25 | A month or quarter range that did not start and end on a period boundary returned partial first and last rows with no note, so they looked like full periods. | The same review. | The compiler adds a note that names the partial first and last row. `8149bb5`, tests in `tests/semantic/test_compiler.py`. |

Recordings: each of the three questions was recorded once with the `claude-code` driver. Runs made 1, discarded 0, for all three (`recordings/attempts.json`). No gate or verification check rejected anything in them, so no repair step is visible in a recording. They were not selected for being interesting.

## 6. Known gaps in the build

These gaps are known and not fixed. They are listed here so a reader does not have to find them.

1. **The guard's cost shape is syntactic.** A self-join of `parcels` on a non-key column is accepted and runs until the 6 s timer fires. It is bounded by the timer and the three query slots, but a visitor can keep the endpoint busy.
2. **The browser check has gaps.** `tests/browser/smoke.mjs` drives the four screens under the site's Content-Security-Policy. It checks no contrast ratio and does not run against the deployed site (AC20 in `docs/acceptance.md`).

## 7. Not verified

- The Messages API driver has only been run against a fake HTTP server (`tests/fixtures/fake_anthropic.py`). No API key was available. Every recording and every published eval number came from the `claude-code` driver.
- Docker is not installed on the build machine, so there is no Dockerfile.
- On Vercel, one manual check was made on 2026-12-25 against the deployed site (the deployed commit was not recorded). `/`, `/css/app.css`, `/js/main.js`, `/favicon.svg`, `/api/catalog`, `/api/runs` and `/api/evals` answered 200. `/api/health` reported `db_read_only: true`, the manifest digests, Python 3.12 and the probe result, so the database is bundled and opens read-only and the dependencies are installed. The security headers were present and `/api/guard` rejected a two-statement query. The cold-start time was not measured, and no test runs against the deployed site.
- Rate limiting: nothing in the process limits requests. A platform rate-limit rule is planned and none is verified; in one check, 80 parallel requests from one address to `/api/guard` were all answered.
- The data manifest was made on Windows. The Linux check is the CI run (AC1). It passed for commit `8d1c409`; this document does not claim anything about later runs.
- The hook has been run as a subprocess and by its command line, not inside a live Claude Code session.
- No screen reader was used. Only Chrome stable was used for the browser checks.
