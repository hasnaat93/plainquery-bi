"""Single place for limits, paths and names. Change a value here, nowhere else."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Names (renamed in this one place if the invented company name ever clashes).
COMPANY_NAME = "Larkbox"
REGION_NAME = "Northmere"
SITE_TIMEZONE = "Europe/Dublin"

# Data window and the fixed "today" every question resolves against.
DATA_START = date(2025, 1, 1)
DATA_END_EXCLUSIVE = date(2026, 12, 1)  # last deposit date is 2026-11-30
AS_OF = date(2026, 12, 1)
SEED = 20261201

# Paths. PLAINQUERY_DB overrides the database file (tests use tmp_path files instead).
SEMANTIC_DIR = ROOT / "semantic"
METRICS_YAML = SEMANTIC_DIR / "metrics.yaml"
SCHEMA_YAML = SEMANTIC_DIR / "schema.yaml"
DATA_DIR = ROOT / "data"
HOSTED_DB = DATA_DIR / "larkbox.duckdb"
MANIFEST_JSON = DATA_DIR / "MANIFEST.json"
GROUND_TRUTH_JSON = DATA_DIR / "GROUND_TRUTH.json"
EVALS_DIR = ROOT / "evals"
RESULTS_DIR = EVALS_DIR / "results"
GOLD_YAML = EVALS_DIR / "gold.yaml"
GUARD_CORPUS_YAML = EVALS_DIR / "guard_corpus.yaml"
BASELINE_DEFINITIONS_MD = EVALS_DIR / "baseline_definitions.md"
RECORDINGS_DIR = ROOT / "recordings"
PUBLIC_DIR = ROOT / "public"


def db_path() -> Path:
    override = os.environ.get("PLAINQUERY_DB", "").strip()
    return Path(override) if override else HOSTED_DB


# Engine.
MEMORY_LIMIT = "256MB"
THREADS = 2
MAX_CONCURRENT_QUERIES = 3
MAX_SQL_CHARS = 4000
MAX_JOINS = 4
MAX_SUBQUERY_DEPTH = 3
MAX_NODES = 400
MAX_BODY_BYTES = 8 * 1024


@dataclass(frozen=True)
class Profile:
    """Row and time limits for one caller class. The guard fetches max_rows + 1."""

    name: str
    max_rows: int
    timeout_s: float


# The slowest governed metric takes about 3 s on the hosted function, so 3 s was too tight.
LIVE = Profile("live", max_rows=500, timeout_s=6.0)
AGENT = Profile("agent", max_rows=1000, timeout_s=5.0)
EVAL = Profile("eval", max_rows=1000, timeout_s=8.0)
PROFILES: dict[str, Profile] = {p.name: p for p in (LIVE, AGENT, EVAL)}
TIMEOUT_GRACE_S = 0.5  # AC10: interrupt within timeout + this

# Agent loop limits.
MAX_STEPS = 8
MAX_WALL_S = 90.0
MAX_TOOL_CALLS_PER_STEP = 4
MAX_CONSECUTIVE_TOOL_ERRORS = 2
MAX_ANSWER_REPAIRS = 2
STEP_MAX_TOKENS = 1500
DRIVER_RETRIES = 1
MAX_RUN_SQL_CALLS = 4
MODEL_VISIBLE_ROWS = 50
MODEL_VISIBLE_CHARS = 6000
MAX_FINAL_TEXT_CHARS = 900

DEFAULT_MODEL = os.environ.get("PLAINQUERY_MODEL", "").strip() or "claude-opus-5-6"

# Model-in-the-loop spending cap (notional US dollars, whole project).
SPEND_CAP_USD = 5.0
