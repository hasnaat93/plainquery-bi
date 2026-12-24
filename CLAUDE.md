# plainquery: working notes for Claude Code

Synthetic portfolio project: governed natural-language analytics over an invented parcel-locker dataset (Larkbox, Northmere). Specification: `docs/plan.md`. Business definitions: `docs/brief.md`. Acceptance criteria: `docs/acceptance.md`.

## Commands (Windows: `.venv/Scripts/python`, macOS/Linux: `.venv/bin/python`; or prefix with `uv run --no-sync`)
- `python -m pytest tests/<dir>/<file>.py` run a test file; full suite is `python -m pytest`.
- `python -m ruff check . && python -m ruff format --check .` then `python -m mypy`.
- `python -m plainquery.cli lint` (or `plainquery lint`) checks `semantic/metrics.yaml`.
- `python -m evals.run_deterministic` is the model-free eval that CI runs.
- Model evals and recordings (`plainquery record`, `python -m evals.run_model`) run locally only.

## Rules that hold in this repo
- One execution path: every SQL string reaches DuckDB through `plainquery.engine.execute_guarded`. Do not call `.execute(` anywhere else (a test greps for it).
- The executed text is the guard's re-rendered SQL, never the submitted text.
- `parcels.recipient_hash` is restricted. It exists only in the full test build, never in `data/larkbox.duckdb`.
- Never hand-write or edit anything in `recordings/` or `evals/results/`. Re-run the command that makes it.
- `data/larkbox.duckdb` changes only in its own commit with the new `data/MANIFEST.json` and a `data-v<N>` tag.
- `pyproject.toml` dependencies are fixed by the lead: runtime dependencies only in `[project]`, drivers and MCP in the `agent` group. Do not add packages.
- Import `anthropic`, `mcp` and the drivers lazily; never on the hosted request path (`plainquery/api.py`).
- Frozen contracts (change only with the lead): `plainquery/semantic/contracts.py`, `plainquery/tools/{schemas,registry,results}.py`, `plainquery/agent/{schemas,trace}.py`, `plainquery/agent/drivers/base.py`, `plainquery/api_models.py`, `plainquery/eval_models.py`, `plainquery/guard/reasons.py`, `plainquery/config.py`, `semantic/schema.yaml`.
