"""Exact counts the generator records while planting traps (a second route, no SQL). OWNER: data order.

data/GROUND_TRUTH.json is a `GroundTruth`. The gold order reads `counts` for about 8 cases, so keys
must be stable. Required keys (add more if useful): parcels_at_test_sites, redeliveries,
collected_with_null_collected_at, parcels_local_date_differs_from_utc, campus_deposits_2026_07,
campus_deposits_2026_08, tz_case_<n> style hand-checkable fixtures documented in `notes`.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict


class GroundTruth(BaseModel):
    model_config = ConfigDict(extra="forbid")

    seed: int
    counts: dict[str, int]
    notes: dict[str, str]  # key -> how the number is defined, in one sentence


def load_ground_truth(path: Path | None = None) -> GroundTruth:
    raise NotImplementedError("data order")
