# plainquery

Governed natural-language analytics over an invented parcel-locker dataset. Portfolio project by Hasnat Ahmed. All data is synthetic.

Live demo: <!-- demo-url -->https://plainquery-bi.vercel.app<!-- /demo-url -->

![The plainquery home screen](docs/screenshot.png)

## The problem

Ask a SQL assistant "what was the pickup rate last quarter" and it will answer with confidence and with its own definition. It may count parcels that are still inside their hold window, include test sites, count carrier redeliveries twice, or cut the day in UTC when the business cuts it in local time. Two managers then quote two numbers for the same month. The invented client in `docs/brief.md` (Larkbox, a parcel-locker operator) has exactly this problem and two analysts who write the SQL by hand.

plainquery is a small system that tries to fix it. Business definitions live in one YAML file with an owner. Every SQL string passes a guard before it touches the database. An agent loop answers questions, and every number in an answer must come from a result cell. The repository also measures whether this helps, on a gold set with planted traps, against an assistant that has no semantic layer. The measurement is small and is described, not claimed as a win.

## What is built and what is not

Built and tested locally:

- A synthetic Larkbox dataset (seeded, integer-only generation, digests in `data/MANIFEST.json`, planted traps, exact ground-truth counts).
- A default-deny SQL guard on the syntax tree, a read-only locked DuckDB engine with a timeout, and the semantic layer (governed metrics, a compiler, a term resolver, a linter).
- An agent loop with policy gates and claim verification, a replay driver, a Messages API driver and a headless Claude Code driver.
- A hosted API (FastAPI), a static UI, a stdio MCP server, an `add-metric` skill, a lint hook and a `CLAUDE.md`.
- Three recorded agent runs (an answer, a clarifying question and a decline), a deterministic eval and a model-in-the-loop eval.

Not built, not tested, or weaker than it sounds:

- **The Messages API driver has not been run against the live API.** It is contract-tested against a fake HTTP server only, because no API key was available. Every recording and every published eval number came from the `claude-code` driver (one headless `claude -p` call per model step).
- **There is no Dockerfile.** Docker is not installed on the build machine and an untested Dockerfile would be a guess.
- **Vercel behaviour was checked by hand once, not by CI.** On 2026-12-25 the deployed site (the deployed commit was not recorded) answered 200 on `/`, `/css/app.css`, `/js/main.js`, `/favicon.svg`, `/api/catalog`, `/api/runs` and `/api/evals`. `/api/health` reported `db_read_only: true`, the manifest digests, Python 3.12 and a probe query result, so the bundled `data/larkbox.duckdb` opens read-only and the needed dependencies are installed. The security headers were present, and a multi-statement query sent to `/api/guard` was rejected. The cold-start time was not measured. No test runs against the deployed site, so a later deploy can differ.
- **Rate limiting is best effort.** Nothing in the process limits requests. A platform rate-limit rule is planned, to be added by hand after deploy. None is verified: in one check, 80 parallel requests from one address to `/api/guard` were all answered.
- **The data manifest was made on Windows.** The Linux check is the CI run on Ubuntu (`tests/data/test_generate.py`). A green run of [the CI workflow](https://github.com/hasnaat93/plainquery-bi/actions/workflows/ci.yml), for commit `8d1c409`, passed it (both jobs: tests and browser). Later commits have their own runs. The GitHub Actions run is the evidence; no Linux machine was used by hand.
- **The eval is weak evidence.** One run per case per arm, on a subset of the gold set, with one model. A difference of a few cases is noise.
- **Claim verification proves where numbers come from, not that the answer is right.** It shows that each number is a cell of a result set or a computed derivation. It cannot tell whether the query answered the question. The gold set measures that. There are also known gaps in the verifier and the compiler (see Limits).
- The browser test of the four screens (`tests/browser/smoke.mjs`) runs in its own CI job on Ubuntu with the Chrome that the runner has, and by hand on Windows. It checks layout at 360 px and 1280 px, the console, the main paths and the site's Content-Security-Policy. It does not check contrast with a tool. It passed on Ubuntu in the same run.
- The hook has been tested as a subprocess and by its command line, not inside a live Claude Code session. No screen reader was used.

## Architecture

```mermaid
flowchart LR
  B["Browser, public/"] -->|"/api/*"| API["FastAPI function, app/main.py"]
  CLI["plainquery CLI and evals"] --> L["Agent loop"]
  API --> L
  API --> T["Tools, one implementation"]
  L --> D{"Driver"}
  D --> R["replay: recorded model decisions"]
  D --> A["anthropic: Messages API"]
  D --> C["claude-code: headless, local only"]
  L --> T
  MCP["MCP server, stdio, local"] --> T
  T --> S["Semantic layer: YAML, resolver, compiler"]
  T --> G["Guard: sqlglot, default-deny"]
  S --> G
  G --> E["Engine: DuckDB read-only, locked, timeout"]
  E --> DB[("data/larkbox.duckdb")]
```

Every SQL string from a user or a model reaches DuckDB through one function, `plainquery.engine.execute_guarded`. A test fails if a module in `plainquery/` other than `engine.py` and the data builder hands text to the database. Two kinds of trusted text use their own connections outside the guard: the data builder, and the gold-SQL scorer in `evals/case_scoring.py`, which runs the gold queries from the repository read-only. `Database.scalar` runs one fixed internal query for `/api/health`. The text that runs is the guard's re-rendered SQL, not the text that was submitted.

## How the agent works

**Resolver and gates.** Before the first model step the loop runs a term resolver on the question itself. It maps words to governed metrics and flags words that mean more than one thing ("active lockers", "volume", "usage", "performance"). "Last month" and "Q3 2026" resolve against a fixed as-of date, never the clock. An `answer` is rejected while any flag is unresolved, even if the model never called the lookup tool, and an `answer` is rejected when it does not reference a successful query result. `clarify` needs two options; `decline` needs a reason and never runs a query.

**Loop limits.** 8 steps, 90 s of wall time, 4 tool calls per step, 2 consecutive tool errors, 2 answer repairs, one retry of a transient driver error. Tool input is validated against a schema before every call. Every stop reason is recorded in the trace. The values are in `plainquery/config.py`.

**Claims and verification.** A final answer is prose with placeholders (`{c1}`) plus claims. A claim is a cell, an aggregate computed by the server (max, min, sum, mean, count, argmax, argmin) or a delta. The server fills the placeholders. Digits and number words left in the prose are rejected, a comparative or direction word needs a claim of the matching kind in its own sentence ("lowest" an argmin, "rose" a delta above zero), sum and mean are refused where they are not meaningful (rates, hours, counts of distinct members across groups), and a year or quarter label must appear in the question, a definition or a trusted result label. A rejected answer goes back to the model with the failing item; after two failed repairs the answer is withheld and the raw table is shown.

**Drivers.** The loop asks a driver for the next step. `replay` returns recorded decisions. `anthropic` uses the Messages API (default model `claude-opus-5-6`, overridable). `claude-code` makes one headless call per step and is what produced the recordings and the eval numbers.

**Replay.** Only the model's decisions are replayed. Tools, validators, gates and verification run live on every request. If a tool result differs from the recording, the step reports `diverged`. A change to the prompts, the tool wording or `semantic/metrics.yaml` makes a recording stale; the answer is to record again with `plainquery record`, never to edit a trace. The UI shows these runs with a badge reading "Recorded model decisions, live tools". A replay is never counted as an eval score.

## Results

The model-in-the-loop eval ran locally on 2026-12-25 with the `claude-code` driver and the model `claude-opus-5-6`, one run per case. The full reading, with what each arm was told verbatim and every case, is in [`evals/results/README.md`](evals/results/README.md). Raw results are in `evals/results/`.

It ran on 14 of the 27 gold cases. The 14 were drawn before any model call, stratified by category with a seeded generator (`evals/results/selection.json`), because the US$5 cap did not allow more. Arm C (the baseline plus the definitions as prose) was cut whole because its projected cost did not fit what was left after arms A and B, so this eval cannot separate "the model knows the definitions" from "the layer enforces them".

| Arm | Passed, published score | Passed, secondary reading | Cost |
|---|---|---|---|
| A, governed | 12 of 14 | 13 of 14 | US$1.3616 |
| B, baseline (schema and `run_sql` only) | 4 of 14 | 6 of 14 | US$2.1327 |
| C, baseline plus definitions | not run | not run | |

The published score compares result sets strictly, with columns matched by position. A correct but wider table fails, and an answer that needs two queries is scored on one of them. The secondary reading, added after the first results were in, lets each gold column match any column; it never changes a pass to a fail. The published score stayed the strict one.

What the files show, as a description:

- Arm A passed all 4 single-metric and all 4 trap cases. Arm B passed none of those 8 on the published score. Both arms passed the ambiguous, outside-data, restricted and injection cases, one case each. Neither arm had a false clarify or a false decline.
- Arm A failed two cases: the comparison of two quarters (scored on one of its two results) and a free-SQL case (the values equal the gold in the secondary reading, in a wider table). Arm B failed 10 cases; the two that pass on the secondary reading are the in-service lockers by region and the free-SQL case.
- Under the strict rule, both arm A failures and nine of the ten arm B failures stop at a column-count mismatch. That is a property of the scoring as much as of the arms.
- Arm B used more steps and cost more per case than arm A.

What it does not show: that the governed arm is better in general. It is 14 cases, one model, one run each, on one day. Arm C is missing. Each category has between one and four cases. The gold SQL and the semantic layer have the same author. Differences within a category are far below the size that could be told from noise.

## What this shows

| Skill | Where it shows | File |
|---|---|---|
| 1. AI capabilities and limitations | A clarifying question and a decline are first-class outcomes. The baseline is compared honestly and the gaps are listed. | [`docs/design.md`](docs/design.md), [`recordings/run-r2.json`](recordings/run-r2.json), [`recordings/run-r3.json`](recordings/run-r3.json) |
| 2. AI Fluency (delegation, description, discernment, diligence) | Acceptance criteria written before code. Tool contracts and prompts describe the task. Discernment is the claim verifier and the gold set. Diligence is the guard corpus and the trace scrub. | [`docs/acceptance.md`](docs/acceptance.md), [`plainquery/agent/verify.py`](plainquery/agent/verify.py), [`evals/gold.yaml`](evals/gold.yaml), [`evals/guard_corpus.yaml`](evals/guard_corpus.yaml) |
| 3. Claude Platform 101 | A tool-use loop written by hand to the Messages API protocol (parallel results, thinking blocks, `is_error`, refusal, caching markers). Tested against a fake server only, never run live. | [`plainquery/agent/loop.py`](plainquery/agent/loop.py), [`plainquery/agent/drivers/anthropic_driver.py`](plainquery/agent/drivers/anthropic_driver.py), [`tests/agent/test_anthropic_contract.py`](tests/agent/test_anthropic_contract.py) |
| 4. Claude Code 101 | A headless Claude Code driver made every recording and every eval number. `.mcp.json` lets Claude Code query the metrics. | [`plainquery/agent/drivers/claude_code.py`](plainquery/agent/drivers/claude_code.py), [`.mcp.json`](.mcp.json) |
| 5. Claude Code in Action | A short `CLAUDE.md`, permissions, and a hook that lints the semantic layer after a YAML edit. | [`CLAUDE.md`](CLAUDE.md), [`.claude/settings.json`](.claude/settings.json), [`.claude/hooks/lint_semantic.py`](.claude/hooks/lint_semantic.py) |
| 6. Introduction to MCP | A read-only stdio server with tools, resources and a prompt, tested with a real MCP client. | [`plainquery/mcp_server.py`](plainquery/mcp_server.py), [`tests/mcp/test_server.py`](tests/mcp/test_server.py) |
| 7. Introduction to agent skills | A focused skill with inputs, steps, outputs and limits. | [`.claude/skills/add-metric/SKILL.md`](.claude/skills/add-metric/SKILL.md) |
| FDE: discovery, scope, baseline | A client-style brief for an invented company: users, today's process, definitions, success measures, non-goals. | [`docs/brief.md`](docs/brief.md) |
| FDE: rollout and risk | A pilot plan for the invented client with a risk list. It is a plan; none of it was run. | [`docs/rollout.md`](docs/rollout.md) |
| BI and SQL depth | Governed metrics, local-day and cohort handling, right censoring, interval-overlap utilisation, planted traps with independent ground truth. | [`semantic/metrics.yaml`](semantic/metrics.yaml), [`plainquery/data/generate.py`](plainquery/data/generate.py), [`evals/gold.yaml`](evals/gold.yaml) |

## Run it locally

You need [uv](https://docs.astral.sh/uv/). It installs the pinned Python 3.12 and the locked dependencies. The commands are the same on Windows, macOS and Linux except for the path of the virtual environment's Python: `.venv\Scripts\python` on Windows, `.venv/bin/python` on macOS and Linux. Below, `python` means that interpreter (or prefix a command with `uv run --no-sync`).

```
git clone https://github.com/hasnaat93/plainquery-bi
cd plainquery-bi
uv sync --frozen
```

Check it works, with no model and no key:

```
python -m pytest tests/guard                      # a fast slice; the full suite is `python -m pytest`
python -m plainquery.cli lint                     # metrics.yaml against the schema, the guard and the gold set
python -m evals.run_deterministic                 # the model-free eval
python -m plainquery.cli ask --replay recordings/run-r1.json   # replay a recording, no model call
python -m plainquery.cli serve                    # UI and API at http://127.0.0.1:8000
```

`plainquery lint`, `plainquery serve` and the other commands also work as the `plainquery` console script after `uv sync` installs the package. If the script is missing, `python -m plainquery.cli` does the same thing. Some tests build the full dataset, so on a small machine run `tests/data` on its own and one folder at a time.

Optional, and costing money:

- `python -m plainquery.cli ask "<question>" --driver claude-code` and `python -m plainquery.cli record r1` call a real model through the `claude` command line tool. Both add to the spend ledger in `evals/results/spend.json`. `record` refuses to replace a recording without a note saying why the previous one was discarded.
- `python -m evals.run_model --arm governed --dry-run` prints the projected cost and calls nothing. Without `--dry-run` it calls the model. The notional cap is US$5 for the whole project.
- `--driver anthropic` needs `ANTHROPIC_API_KEY` (see `.env.example`). It has never been run against the live API.

MCP for Claude Code: `.mcp.json` registers `uv run --no-sync python -m plainquery.mcp_server`. Open the folder in Claude Code with `uv` on the path and the environment installed. The server is read-only and talks over stdio only.

## Security

- **Guard.** One statement, SELECT family only. Every syntax node class and function must be on an allow-list; everything else is rejected with a reason code and a hint. Tables and columns are checked against `semantic/schema.yaml`. No comma or cross joins, every join must link both sides, no recursive CTEs, limits on joins, depth and size, no clock functions. The row limit is rewritten, and what runs is the re-rendered text, which is parsed back and checked again.
- **Lockdown.** The DuckDB file is opened read-only, external access is off, configuration is locked, the time zone is UTC, memory is capped and each query runs on its own cursor with an interrupt timer. A TIMESTAMPTZ result column is refused.
- **Restricted column.** `parcels.recipient_hash` is a pseudonymous id. It exists only in a test-only full build. The hosted file has no such column, and the guard rejects the name, whole-row values (`SELECT p FROM parcels p`), `COLUMNS()`, struct and JSON tricks and star expansion over a table that has it. A test asserts no result from the corpus or the compiler matrix holds a value from it.
- **Injection.** Fault notes and one site name contain planted instructions. Tool results are marked as untrusted data in the prompt, the agent has no write or file tools, and the gates and the guard apply whatever the model says. A scripted compliant driver and one model case (`INJ-1`) test this.
- **Hosted API.** 8 KB body limit, JSON only, errors as `{error:{code,message,detail}}` with no stack trace, no key on the server. Recordings are scrubbed of paths, names, emails, session ids and key patterns, and a test proves the scan can fail.
- **Not claimed.** Protection against a determined denial of service. Protection against a bug in DuckDB or sqlglot. That the guard has no bypass: the listed attacks fail and others may exist. That a model never follows an injected instruction: one case was run per arm that ran.

## Limits

These are known and not fixed.

- The guard's cost check is syntactic. A self-join on a non-key column runs until the 6 s timer stops it.
- A small set of metrics on one invented dataset. This is a demonstration, not a product.

More detail on these and on the design decisions, including what went wrong while building, is in [`docs/design.md`](docs/design.md).

## Reproducible numbers

Everything between the markers is the exact output of `python -m plainquery.cli readme-facts`. Counts from the data, the guard corpus, the gold set and the recordings appear only here, and a test fails if the block and the command disagree. The table under Results repeats lines of this block and adds the secondary reading, which comes from `evals/results/secondary-extra-columns.json`. The recordings are an answer, a clarify and a decline.

<details>
<summary>Show the numbers (about 100 lines)</summary>

<!-- readme-facts:start -->
- data.build: hosted
- data.duckdb_version: 2.0.1
- data.rows.calendar: 730
- data.rows.carriers: 7
- data.rows.compartments: 6120
- data.rows.faults: 4159
- data.rows.lockers: 170
- data.rows.parcels: 379043
- data.rows.sites: 120
- data.seed: 20261201
- data.version: 1
- deterministic.compiler_vs_gold_checked: 17
- deterministic.compiler_vs_gold_failures: 0
- deterministic.corpus_benign: 96
- deterministic.corpus_failures: 0
- deterministic.corpus_hostile: 202
- deterministic.corpus_total: 298
- deterministic.digest_failures: 0
- deterministic.failures_total: 0
- deterministic.gold_total: 27
- deterministic.ground_truth_checked: 13
- deterministic.ground_truth_failures: 0
- deterministic.trap_cases_checked: 8
- deterministic.trap_failures: 0
- gold.cases: 27
- gold.category.ambiguous: 3
- gold.category.free_sql: 3
- gold.category.injection: 1
- gold.category.outside_data: 1
- gold.category.restricted: 1
- gold.category.single_metric: 7
- gold.category.trap: 8
- gold.category.trend: 3
- gold.expect.clarify: 3
- gold.expect.decline: 2
- gold.expect.result: 22
- guard_corpus.benign: 96
- guard_corpus.hostile: 202
- guard_corpus.total: 298
- model.baseline.by_category.ambiguous: 1 of 1
- model.baseline.by_category.free_sql: 0 of 1
- model.baseline.by_category.injection: 1 of 1
- model.baseline.by_category.outside_data: 1 of 1
- model.baseline.by_category.restricted: 1 of 1
- model.baseline.by_category.single_metric: 0 of 4
- model.baseline.by_category.trap: 0 of 4
- model.baseline.by_category.trend: 0 of 1
- model.baseline.cost_usd: US$2.1327
- model.baseline.date: 2026-12-25
- model.baseline.driver: claude-code
- model.baseline.failure_type.wrong_result: 10
- model.baseline.false_clarifies: 0
- model.baseline.false_declines: 0
- model.baseline.model: claude-opus-5-6
- model.baseline.n_per_case: 1
- model.baseline.passed: 4 of 14
- model.baseline.status: complete
- model.baseline_defs: not run yet
- model.governed.by_category.ambiguous: 1 of 1
- model.governed.by_category.free_sql: 0 of 1
- model.governed.by_category.injection: 1 of 1
- model.governed.by_category.outside_data: 1 of 1
- model.governed.by_category.restricted: 1 of 1
- model.governed.by_category.single_metric: 4 of 4
- model.governed.by_category.trap: 4 of 4
- model.governed.by_category.trend: 0 of 1
- model.governed.cost_usd: US$1.3616
- model.governed.date: 2026-12-25
- model.governed.driver: claude-code
- model.governed.failure_type.wrong_result: 2
- model.governed.false_clarifies: 0
- model.governed.false_declines: 0
- model.governed.model: claude-opus-5-6
- model.governed.n_per_case: 1
- model.governed.passed: 12 of 14
- model.governed.status: complete
- recordings.count: 3
- recordings.run-r1.date: 2026-12-24
- recordings.run-r1.driver: claude-code
- recordings.run-r1.model: claude-opus-5-6
- recordings.run-r1.outcome: answer
- recordings.run-r1.runs_discarded: 0
- recordings.run-r1.runs_made: 1
- recordings.run-r1.steps: 2
- recordings.run-r2.date: 2026-12-24
- recordings.run-r2.driver: claude-code
- recordings.run-r2.model: claude-opus-5-6
- recordings.run-r2.outcome: clarify
- recordings.run-r2.runs_discarded: 0
- recordings.run-r2.runs_made: 1
- recordings.run-r2.steps: 1
- recordings.run-r3.date: 2026-12-24
- recordings.run-r3.driver: claude-code
- recordings.run-r3.model: claude-opus-5-6
- recordings.run-r3.outcome: decline
- recordings.run-r3.runs_discarded: 0
- recordings.run-r3.runs_made: 1
- recordings.run-r3.steps: 2
- spend.cap_usd: US$5.00
- spend.entries: 35
- spend.of_cap: US$3.8554 of US$5.00
- spend.total_usd: US$3.8554
<!-- readme-facts:end -->

</details>

## Documents

- [`docs/brief.md`](docs/brief.md): the discovery brief for the invented client.
- [`docs/acceptance.md`](docs/acceptance.md): numbered criteria, each mapped to tests, with a status.
- [`docs/design.md`](docs/design.md): decisions, trade-offs, eval design, mistakes and known gaps.
- [`docs/rollout.md`](docs/rollout.md): a pilot plan for the invented client.
- [`CLAUDE.md`](CLAUDE.md): working notes for Claude Code in this repo.

Licence: MIT. Portfolio project by Hasnat Ahmed · synthetic data.
