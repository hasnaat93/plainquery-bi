"""Every number the README and the UI may state, derived only from files in the repo (AC24).

`collect_facts(paths)` returns {label: value}; `render_facts` turns that into the markdown bullet
list `- <label>: <value>` that `plainquery readme-facts` prints (sorted by label, so the output is
stable). `build_summary(paths)` makes the EvalsSummary that the Evals screen and GET /api/evals read;
`write_site(paths)` writes it to data/evals_summary.json (bundled with the function) and
public/evals.json (CDN copy).

Inputs, all read-only: data/MANIFEST.json, evals/guard_corpus.yaml, evals/gold.yaml,
evals/results/deterministic.json, evals/results/model-*.json, evals/results/spend.json,
evals/results/README.md, recordings/run-*.json (not the attempts ledger). An input that does not exist gives "not run yet" for its
items. Nothing is guessed, and no date, path or machine detail is added by this module.
"""

from __future__ import annotations

import json
import os
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, get_args

import yaml

from plainquery import config
from plainquery.eval_models import (
    ArmResults,
    Category,
    DeterministicResults,
    EvalsSummary,
    GoldFile,
    GuardCorpusFile,
    SpendLedger,
)
from plainquery.scrub import scan_text

NOT_RUN = "not run yet"
ARM_ORDER: tuple[str, ...] = ("governed", "baseline", "baseline_defs")


class ReadmeFactsError(Exception):
    """The summary could not be written safely."""


@dataclass(frozen=True)
class FactsPaths:
    manifest: Path
    guard_corpus: Path
    gold: Path
    results_dir: Path
    recordings_dir: Path
    summary_json: Path  # data/evals_summary.json
    public_json: Path  # public/evals.json

    @property
    def deterministic(self) -> Path:
        return self.results_dir / "deterministic.json"

    @property
    def spend(self) -> Path:
        return self.results_dir / "spend.json"

    @property
    def reading(self) -> Path:
        return self.results_dir / "README.md"

    @classmethod
    def from_root(cls, root: Path) -> FactsPaths:
        return cls(
            manifest=root / "data" / "MANIFEST.json",
            guard_corpus=root / "evals" / "guard_corpus.yaml",
            gold=root / "evals" / "gold.yaml",
            results_dir=root / "evals" / "results",
            recordings_dir=root / "recordings",
            summary_json=root / "data" / "evals_summary.json",
            public_json=root / "public" / "evals.json",
        )

    @classmethod
    def default(cls) -> FactsPaths:
        return cls(
            manifest=config.MANIFEST_JSON,
            guard_corpus=config.GUARD_CORPUS_YAML,
            gold=config.GOLD_YAML,
            results_dir=config.RESULTS_DIR,
            recordings_dir=config.RECORDINGS_DIR,
            summary_json=config.DATA_DIR / "evals_summary.json",
            public_json=config.PUBLIC_DIR / "evals.json",
        )


# ---- small helpers ------------------------------------------------------------------------------
def fmt_usd(value: float) -> str:
    """US$ with at least two and at most four decimals (the ledger keeps four)."""
    text = f"{value:.4f}".rstrip("0")
    whole, _, frac = text.partition(".")
    return f"US${whole}.{frac.ljust(2, '0')}"


def _of(passed: int, total: int) -> str:
    return f"{passed} of {total}"


def _read_json(path: Path) -> Any | None:
    """None when the file does not exist; ReadmeFactsError when it exists but is not JSON."""
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ReadmeFactsError(f"{path.name} exists but is not readable JSON") from None


def _load[T](path: Path, loader: Callable[[Path], T]) -> T | None:
    """None when the file does not exist; ReadmeFactsError when it exists but is invalid. A broken
    input must never read as 'not run yet'."""
    if not path.is_file():
        return None
    try:
        return loader(path)
    except Exception:
        raise ReadmeFactsError(f"{path.name} exists but is not valid") from None


# ---- loaders ------------------------------------------------------------------------------------
def load_gold(path: Path) -> GoldFile | None:
    return _load(path, lambda p: GoldFile.model_validate(yaml.safe_load(p.read_text("utf-8"))))


def load_corpus(path: Path) -> GuardCorpusFile | None:
    return _load(
        path, lambda p: GuardCorpusFile.model_validate(yaml.safe_load(p.read_text("utf-8")))
    )


def load_deterministic(path: Path) -> DeterministicResults | None:
    return _load(path, lambda p: DeterministicResults.model_validate_json(p.read_text("utf-8")))


def load_ledger(path: Path) -> SpendLedger | None:
    return _load(path, lambda p: SpendLedger.model_validate_json(p.read_text("utf-8")))


def load_arm_files(results_dir: Path) -> list[tuple[Path, ArmResults]]:
    """Every readable model-*.json, sorted by file name. The arm is taken from the JSON."""
    out: list[tuple[Path, ArmResults]] = []
    for p in sorted(results_dir.glob("model-*.json")):
        r = _load(p, lambda q: ArmResults.model_validate_json(q.read_text("utf-8")))
        if r is not None:
            out.append((p, r))
    return out


def latest_per_arm(files: list[tuple[Path, ArmResults]]) -> dict[str, tuple[Path, ArmResults]]:
    """The newest file of each arm: highest (date, file name)."""
    best: dict[str, tuple[Path, ArmResults]] = {}
    for p, r in files:
        cur = best.get(r.arm)
        if cur is None or (r.date, p.name) > (cur[1].date, cur[0].name):
            best[r.arm] = (p, r)
    return best


# ---- facts --------------------------------------------------------------------------------------
def _data_facts(paths: FactsPaths, facts: dict[str, str]) -> None:
    raw = _read_json(paths.manifest)
    if raw is None:
        facts["data.version"] = NOT_RUN
        return
    if not isinstance(raw, dict) or not isinstance(raw.get("tables"), dict):
        raise ReadmeFactsError("MANIFEST.json has an unexpected shape")
    for key in ("data_version", "seed", "build", "duckdb_version"):
        facts[f"data.{key.removeprefix('data_')}"] = str(raw.get(key, NOT_RUN))
    for table, info in raw["tables"].items():
        rows = info.get("rows") if isinstance(info, dict) else None
        facts[f"data.rows.{table}"] = str(rows) if isinstance(rows, int) else NOT_RUN


def _corpus_facts(paths: FactsPaths, facts: dict[str, str]) -> None:
    corpus = load_corpus(paths.guard_corpus)
    if corpus is None:
        facts["guard_corpus.total"] = NOT_RUN
        return
    hostile = sum(1 for e in corpus.entries if not e.ok)
    facts["guard_corpus.total"] = str(len(corpus.entries))
    facts["guard_corpus.hostile"] = str(hostile)
    facts["guard_corpus.benign"] = str(len(corpus.entries) - hostile)


def _gold_facts(paths: FactsPaths, facts: dict[str, str]) -> None:
    gold = load_gold(paths.gold)
    if gold is None:
        facts["gold.cases"] = NOT_RUN
        return
    facts["gold.cases"] = str(len(gold.cases))
    by_category = Counter(c.category for c in gold.cases)
    for cat in get_args(Category):
        facts[f"gold.category.{cat}"] = str(by_category.get(cat, 0))
    by_expect = Counter(c.expect for c in gold.cases)
    for expect in ("result", "clarify", "decline"):
        facts[f"gold.expect.{expect}"] = str(by_expect.get(expect, 0))


def _deterministic_facts(paths: FactsPaths, facts: dict[str, str]) -> None:
    det = load_deterministic(paths.deterministic)
    if det is None:
        facts["deterministic.corpus_total"] = NOT_RUN
        return
    facts["deterministic.corpus_total"] = str(det.corpus_total)
    facts["deterministic.corpus_hostile"] = str(det.corpus_hostile)
    facts["deterministic.corpus_benign"] = str(det.corpus_benign)
    facts["deterministic.gold_total"] = str(det.gold_total)
    facts["deterministic.compiler_vs_gold_checked"] = str(det.compiler_vs_gold_checked)
    facts["deterministic.ground_truth_checked"] = str(det.ground_truth_checked)
    facts["deterministic.trap_cases_checked"] = str(det.trap_cases_checked)
    failures = {
        "corpus_failures": det.corpus_failures,
        "compiler_vs_gold_failures": det.compiler_vs_gold_failures,
        "ground_truth_failures": det.ground_truth_failures,
        "trap_failures": det.trap_failures,
        "digest_failures": det.digest_failures,
    }
    for name, items in failures.items():
        facts[f"deterministic.{name}"] = str(len(items))
    facts["deterministic.failures_total"] = str(sum(len(v) for v in failures.values()))


def _arm_facts(arm: str, r: ArmResults, facts: dict[str, str]) -> None:
    prefix = f"model.{arm}"
    facts[f"{prefix}.status"] = "partial" if r.notes.startswith("partial") else "complete"
    facts[f"{prefix}.date"] = r.date
    facts[f"{prefix}.model"] = r.model
    facts[f"{prefix}.driver"] = r.driver
    facts[f"{prefix}.n_per_case"] = str(r.n_per_case)
    facts[f"{prefix}.passed"] = _of(sum(1 for c in r.cases if c.passed), len(r.cases))
    totals: Counter[str] = Counter(c.category for c in r.cases)
    passes: Counter[str] = Counter(c.category for c in r.cases if c.passed)
    for cat in sorted(totals):
        facts[f"{prefix}.by_category.{cat}"] = _of(passes[cat], totals[cat])
    failure_types = Counter(c.failure_type for c in r.cases if not c.passed and c.failure_type)
    facts[f"{prefix}.false_clarifies"] = str(failure_types.get("false_clarify", 0))
    facts[f"{prefix}.false_declines"] = str(failure_types.get("false_decline", 0))
    for ftype in sorted(failure_types):
        facts[f"{prefix}.failure_type.{ftype}"] = str(failure_types[ftype])
    facts[f"{prefix}.cost_usd"] = fmt_usd(r.cost_usd)


def _model_facts(paths: FactsPaths, facts: dict[str, str]) -> None:
    latest = latest_per_arm(load_arm_files(paths.results_dir))
    for arm in ARM_ORDER:
        if arm in latest:
            _arm_facts(arm, latest[arm][1], facts)
        else:
            facts[f"model.{arm}"] = NOT_RUN


def _recording_facts(paths: FactsPaths, facts: dict[str, str]) -> None:
    files = sorted(paths.recordings_dir.glob("run-*.json")) if paths.recordings_dir.is_dir() else []
    if not files:
        facts["recordings.count"] = NOT_RUN
        return
    facts["recordings.count"] = str(len(files))
    for p in files:
        try:
            raw = _read_json(p)
        except ReadmeFactsError:
            raw = None
        header = raw.get("header") if isinstance(raw, dict) else None
        outcome = raw.get("outcome") if isinstance(raw, dict) else None
        if not isinstance(header, dict):
            facts[f"recordings.{p.stem}"] = "unreadable"
            continue
        key = f"recordings.{p.stem}"
        for field in ("driver", "model", "date", "steps", "runs_made", "runs_discarded"):
            facts[f"{key}.{field}"] = str(header.get(field, NOT_RUN))
        if isinstance(outcome, dict):
            facts[f"{key}.outcome"] = str(outcome.get("kind", NOT_RUN))


def _spend_facts(paths: FactsPaths, facts: dict[str, str]) -> None:
    ledger = load_ledger(paths.spend)
    if ledger is None:
        facts["spend.total_usd"] = NOT_RUN
        return
    facts["spend.total_usd"] = fmt_usd(ledger.total())
    facts["spend.cap_usd"] = fmt_usd(ledger.cap_usd)
    facts["spend.entries"] = str(len(ledger.entries))
    facts["spend.of_cap"] = f"{fmt_usd(ledger.total())} of {fmt_usd(ledger.cap_usd)}"


def collect_facts(paths: FactsPaths | None = None) -> dict[str, str]:
    """{label: value}. An input that is missing gives "not run yet"; one that exists but is invalid
    gives "unreadable" (for the item it feeds), never a guess."""
    p = paths or FactsPaths.default()
    facts: dict[str, str] = {}
    parts: list[tuple[Callable[[FactsPaths, dict[str, str]], None], str]] = [
        (_data_facts, "data.version"),
        (_corpus_facts, "guard_corpus.total"),
        (_gold_facts, "gold.cases"),
        (_deterministic_facts, "deterministic.corpus_total"),
        (_model_facts, "model.files"),
        (_recording_facts, "recordings.count"),
        (_spend_facts, "spend.total_usd"),
    ]
    for part, label in parts:
        try:
            part(p, facts)
        except ReadmeFactsError:
            facts[label] = "unreadable"
    return facts


def render_facts(facts: dict[str, str]) -> str:
    """`- <label>: <value>` lines sorted by label, LF endings, one trailing newline."""
    return "".join(f"- {label}: {facts[label]}\n" for label in sorted(facts))


# ---- site summary -------------------------------------------------------------------------------
def build_summary(paths: FactsPaths | None = None) -> EvalsSummary:
    p = paths or FactsPaths.default()
    det = load_deterministic(p.deterministic)
    files = load_arm_files(p.results_dir)
    latest = latest_per_arm(files)
    arms = [latest[a][1] for a in ARM_ORDER if a in latest]
    ledger = load_ledger(p.spend)
    reading = ""
    if p.reading.is_file():
        reading = p.reading.read_text(encoding="utf-8").replace("\r\n", "\n")
    raw_files = sorted(
        [x.name for x in p.results_dir.glob("*.json")] if p.results_dir.is_dir() else []
    )
    return EvalsSummary(
        available=det is not None or bool(arms),
        deterministic=det,
        arms=arms,
        reading=reading,
        spend_total_usd=ledger.total() if ledger is not None else None,
        extra={
            "raw_files": raw_files,
            **({"spend_cap_usd": ledger.cap_usd} if ledger is not None else {}),
        },
    )


def summary_json(summary: EvalsSummary) -> str:
    return json.dumps(summary.model_dump(mode="json"), indent=2) + "\n"


def write_site(paths: FactsPaths | None = None) -> list[Path]:
    """Write the EvalsSummary to data/evals_summary.json and public/evals.json (same bytes).
    Refuses to write when the text trips the privacy scanner (home path, e-mail, key, user name)."""
    p = paths or FactsPaths.default()
    text = summary_json(build_summary(p))
    findings = scan_text(text)
    if findings:
        shown = ", ".join(f"{f.pattern} (line {f.line})" for f in findings[:5])
        raise ReadmeFactsError(f"refusing to write the evals summary: privacy scan found {shown}")
    written: list[Path] = []
    for target in (p.summary_json, p.public_json):
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.replace(tmp, target)
        written.append(target)
    return written
