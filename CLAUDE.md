# plainquery: working notes for Claude Code

Portfolio project by Hasnat Ahmed. Governed natural-language analytics over an invented parcel-locker dataset (Larkbox, Northmere). All data is synthetic. A guard checks every SQL string, a semantic layer holds the business definitions, and an agent loop answers questions with numbers bound to result cells. Design decisions: `docs/design.md`. Business definitions: `docs/brief.md`. Acceptance criteria: `docs/acceptance.md`.

## Commands
Run them from the repo root with the project's Python: `.venv/Scripts/python` on Windows, `.venv/bin/python` on macOS and Linux, or prefix with `uv run --no-sync`.
- `python -m pytest tests/<dir>` runs one test folder. The full suite is `python -m pytest` and is slow.
- `python -m ruff check .`, `python -m ruff format --check .` and `python -m mypy` (strict) are the static checks.
- `python -m plainquery.cli lint` checks `semantic/metrics.yaml` (exit 1 on any error; `--no-gold` skips the check that every metric has a gold case).
- `python -m plainquery.cli data check` verifies `data/larkbox.duckdb` against `data/MANIFEST.json`.
- `python -m evals.run_deterministic [-k <gold case id>]` is the model-free eval that CI runs (same as `python -m plainquery.cli eval det`).
- `python -m plainquery.cli readme-facts` prints the numbers a README or UI may state, taken from files in the repo.
- `python -m plainquery.cli serve` serves the local UI and API with no model calls (`--help` for host and port).
- `python -m plainquery.mcp_server` starts the MCP server on stdio and exits when stdin closes. Tests: `python -m pytest tests/mcp tests/test_hook.py`.

Model calls cost money. `python -m plainquery.cli record r1|r2|r3`, `python -m plainquery.cli ask "<question>"` with a real driver, and `python -m evals.run_model --arm governed|baseline|baseline_defs` call a real model and add to the US$5 ledger in `evals/results/spend.json`. Do not run them unless asked. `run_model --dry-run` prints the projected cost and calls nothing. `ask --replay <recording>` calls no model.

## MCP server and Claude Code setup
- `plainquery/mcp_server.py` is a read-only stdio server built with the official `mcp` 2.x SDK (`MCPServer`). Tools: `list_metrics`, `describe_metric`, `query_metric`, `validate_sql` (guard only, runs nothing) and `run_sql`. Resources: `semantic://metrics` and `semantic://schema`. Prompt: `ask_metric_question`. Every tool call builds a new `DefaultToolBox`, so results equal the in-process tools. It has no HTTP transport and must not get one.
- `.mcp.json` registers it for Claude Code as `uv run --no-sync python -m plainquery.mcp_server`. That needs `uv` on PATH and the project's environment already installed.
- `.claude/skills/add-metric/SKILL.md` is the procedure for adding or changing a metric.
- `.claude/settings.json` allows the test, lint and deterministic-eval commands, denies reading `.env*`, and runs `.claude/hooks/lint_semantic.py` after Edit or Write on a YAML file under `semantic/`. A failing lint comes back to you as the hook's error output.

## Rules that hold in this repo
- One execution path: every SQL string reaches DuckDB through `plainquery.engine.execute_guarded`. Do not call `.execute(` anywhere else in `plainquery/` (a test greps for it). The data builder and the gold-SQL scorer in `evals/case_scoring.py` use trusted text on their own connections.
- The executed text is the guard's re-rendered SQL, never the submitted text.
- `parcels.recipient_hash` is restricted. It exists only in the full test build, never in `data/larkbox.duckdb`. Never ask for it, select it or mark a pseudonymous column `allow`.
- Never hand-write or edit anything in `recordings/` or `evals/results/`. Re-run the command that makes it.
- Recordings replay the model's decisions and run the tools for real. After a change to `semantic/metrics.yaml`, tool note wording or the prompts, an old recording can report `diverged`. That is the check working: re-record, do not patch.
- `data/larkbox.duckdb` changes only in its own commit with the new `data/MANIFEST.json` and a `data-v<N>` tag.
- Tool shapes are defined once (`plainquery/tools/schemas.py`, `plainquery/semantic/contracts.py`, `plainquery/api_models.py`) and shared by the agent loop, the MCP server and the API. Change a shape there and update every user and test.
- Dependencies are not added casually. `pyproject.toml` keeps runtime dependencies in `[project]` and the drivers and MCP in the `agent` group.
- Import `anthropic`, `mcp` and the drivers lazily. Only `plainquery/mcp_server.py` imports `mcp`. Neither belongs on the hosted request path (`plainquery/api.py`).
- DuckDB shares one instance per file in a process and the engine locks its configuration. A test that needs its own `memory_limit` or `threads` copies the fixture file (`tests/engine/helpers.py: copy_db`) and calls `close()` on the `Database`. Use `reset_database_cache()` when a test touches the cached one.
- Heavy tests (`tests/data`, anything using `full_db_path`) build 380k rows. Run them one at a time on a small machine. CI runs them all on Linux, and that run is the Linux check of the data digests (AC1).
