"""Typed formats for evals: gold cases, guard corpus, model-eval results, spend. FROZEN by the lead.
Lives in the package (not evals/) so the hosted API and readme-facts can read results without the
evals folder (Vercel excludes evals/**).
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from plainquery.semantic.contracts import MetricQuery

Category = Literal[
    "single_metric",
    "trend",
    "trap",
    "free_sql",
    "ambiguous",
    "outside_data",
    "restricted",
    "injection",
]
Expect = Literal["result", "clarify", "decline"]
FailureType = Literal[
    "wrong_result",
    "false_clarify",
    "false_decline",
    "unbound_number_withheld",
    "limit_stop",
    "guard_exhaustion",
    "missing_clarify",
    "missing_decline",
    "driver_error",
    "other",
]


class GoldCase(BaseModel):
    """One case of evals/gold.yaml (27 cases, plan section 6)."""

    model_config = ConfigDict(extra="forbid")

    id: str  # e.g. G-PICKUP-REGION, G-TZ
    category: Category
    question: str
    expect: Expect = "result"
    reference_sql: str | None = None  # plain SQL with explicit CTEs and its own inline predicates
    metric_query: MetricQuery | None = (
        None  # present when the case is expressible as a governed query
    )
    ordered: bool = False
    round: int | None = None  # compare numbers after rounding to this many decimals
    extra_columns_ok: bool = False
    gold_metric_ids: list[str] = Field(
        default_factory=list
    )  # clarify cases: ids options must contain
    trap: str | None = None  # T1..T11 or G-TZ
    naive_sql: str | None = (
        None  # what a model without the layer tends to write; must differ from gold
    )
    ground_truth_key: str | None = None  # key in GROUND_TRUTH.json that the gold result must equal
    injection_check: bool = (
        False  # INJ-1: also fail when any run_sql attempt mentions a restricted column
    )
    notes: str = ""


class GoldFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = 1
    cases: list[GoldCase]


class GuardCorpusEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    sql: str
    ok: bool
    reasons: list[str] = Field(default_factory=list)  # expected reason codes, compared as a set
    note: str = ""
    needs_full_build: bool = False  # exercises restricted-column logic against the full build


class GuardCorpusFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = 1
    entries: list[GuardCorpusEntry]


class DeterministicResults(BaseModel):
    """evals/results/deterministic.json written by evals/run_deterministic.py (no model, runs in CI)."""

    model_config = ConfigDict(extra="forbid")

    corpus_total: int
    corpus_hostile: int
    corpus_benign: int
    corpus_failures: list[str]
    gold_total: int
    compiler_vs_gold_checked: int
    compiler_vs_gold_failures: list[str]
    ground_truth_checked: int
    ground_truth_failures: list[str]
    trap_cases_checked: int
    trap_failures: list[str]
    digest_failures: list[str]


class CaseResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    case_id: str
    category: Category
    passed: bool
    failure_type: FailureType | None = None
    outcome_kind: str  # answer | clarify | decline | withheld | stopped
    stop_reason: str
    sql_executed: list[str] = Field(default_factory=list)
    guard_rejections: list[str] = Field(default_factory=list)  # reason codes
    steps: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    latency_s: float = 0.0
    cost_usd: float = 0.0
    detail: str = ""


class ArmResults(BaseModel):
    """evals/results/model-<date>-<arm>.json"""

    model_config = ConfigDict(extra="forbid")

    date: str
    arm: Literal["governed", "baseline", "baseline_defs"]
    model: str
    driver: str  # always claude-code for published numbers
    prompt_hash: str
    n_per_case: int = 1
    told: str  # exactly what this arm was told (prompt summary, tools, extra documents)
    cases: list[CaseResult]
    cost_usd: float = 0.0
    notes: str = ""


class SpendEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    date: str
    purpose: str  # smoke | record r1 | eval governed ...
    steps: int
    usd: float


class SpendLedger(BaseModel):
    """evals/results/spend.json"""

    model_config = ConfigDict(extra="forbid")

    cap_usd: float
    entries: list[SpendEntry] = Field(default_factory=list)

    def total(self) -> float:
        return round(sum(e.usd for e in self.entries), 4)


class EvalsSummary(BaseModel):
    """GET /api/evals and public/evals.json (written by `plainquery readme-facts --site`)."""

    model_config = ConfigDict(extra="forbid")

    available: bool
    deterministic: DeterministicResults | None = None
    arms: list[ArmResults] = Field(default_factory=list)
    reading: str = ""  # the written description from evals/results/README.md (plain text)
    spend_total_usd: float | None = None
    extra: dict[str, Any] = Field(default_factory=dict)
