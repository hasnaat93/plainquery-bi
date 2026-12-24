"""Spend ledger for real model calls (cap: config.SPEND_CAP_USD for the whole project).

Every order that makes a real model call MUST call `record_spend` right after the call(s). The ledger
is evals/results/spend.json (a SpendLedger). Owned by the lead; implemented.
"""

from __future__ import annotations

import json
import os
from datetime import date
from pathlib import Path

from plainquery.config import RESULTS_DIR, SPEND_CAP_USD
from plainquery.eval_models import SpendEntry, SpendLedger

LEDGER = RESULTS_DIR / "spend.json"


def load_ledger(path: Path = LEDGER) -> SpendLedger:
    if not path.exists():
        return SpendLedger(cap_usd=SPEND_CAP_USD)
    return SpendLedger.model_validate_json(path.read_text(encoding="utf-8"))


def record_spend(purpose: str, steps: int, usd: float, *, path: Path = LEDGER) -> SpendLedger:
    """Append one entry (atomic replace). `purpose` examples: smoke, record r1, eval governed."""
    ledger = load_ledger(path)
    ledger.entries.append(
        SpendEntry(date=date.today().isoformat(), purpose=purpose, steps=steps, usd=round(usd, 4))
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(ledger.model_dump(mode="json"), indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return ledger


def remaining_usd(path: Path = LEDGER) -> float:
    ledger = load_ledger(path)
    return round(ledger.cap_usd - ledger.total(), 4)


def measured_cost_per_step(path: Path = LEDGER) -> float | None:
    """Average USD per model step over entries that have steps (None when nothing measured)."""
    ledger = load_ledger(path)
    steps = sum(e.steps for e in ledger.entries)
    return None if steps == 0 else round(ledger.total() / steps, 5)
