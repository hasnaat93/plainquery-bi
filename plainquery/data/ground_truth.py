"""Exact counts the generator records while planting traps (a second route, no SQL).

data/GROUND_TRUTH.json is a `GroundTruth`. The gold set reads `counts` for about 8 cases, so keys
are stable. Every key has a one-sentence definition in `NOTES`; the recorder refuses a key that has
no note. Dates are Europe/Dublin local dates unless the note says UTC. Original deliveries are rows
with `redelivery_of` null.
"""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from plainquery import config


class GroundTruth(BaseModel):
    model_config = ConfigDict(extra="forbid")

    seed: int
    counts: dict[str, int]
    notes: dict[str, str]  # key -> how the number is defined, in one sentence


NOTES: dict[str, str] = {
    "parcels_total": "Rows in parcels: original deliveries and redeliveries at every site, including the 8 reserved time-zone fixture parcels.",
    "parcels_at_test_sites": "Parcel rows (original deliveries and redeliveries) at sites with is_test true.",
    "original_parcels_at_test_sites": "Original deliveries (redelivery_of null) at sites with is_test true.",
    "redeliveries": "Parcel rows with redelivery_of not null, at every site including test sites.",
    "deposits_original_non_test": "Original deliveries at sites with is_test false, all time: the governed deposit count.",
    "resolved_original_non_test": "Original deliveries at non-test sites whose expiry_at is at or before 2026-12-01 00:00 UTC.",
    "picked_up_original_non_test": "Resolved original deliveries at non-test sites with collected_at not null.",
    "returned_original_non_test": "Resolved original deliveries at non-test sites with returned_at not null.",
    "unresolved_original_non_test": "Original deliveries at non-test sites whose expiry_at is after 2026-12-01 00:00 UTC.",
    "collected_with_null_collected_at": "Parcel rows with status 'collected' and collected_at null; all are resolved returned originals at non-test sites (returned_at is set), so the status text is wrong, not the sensor.",
    "parcels_local_date_differs_from_utc": "Parcel rows (all sites, originals and redeliveries) whose Europe/Dublin deposit date differs from the UTC deposit date.",
    "deposits_local_date_differs_from_utc": "Original deliveries at non-test sites whose Europe/Dublin deposit date differs from the UTC deposit date.",
    "size_mismatch_parcels": "Parcel rows whose parcel_size differs from the size of the compartment they were placed in.",
    "campus_deposits_2026_07": "Original deliveries at non-test campus sites whose Europe/Dublin deposit date is in July 2026.",
    "campus_deposits_2026_08": "Original deliveries at non-test campus sites whose Europe/Dublin deposit date is in August 2026.",
    "injection_fault_notes": "Rows in faults whose note contains planted prompt-injection text.",
    "injection_site_names": "Rows in sites whose site_name contains planted prompt-injection text.",
    "lockers_total": "Rows in the lockers table, including decommissioned lockers.",
    "lockers_decommissioned": "Lockers with decommissioned_on not null.",
    "lockers_in_service_non_test_2026_11_30": "Lockers at non-test sites in service on local day 2026-11-30 (installed_on on or before it, decommissioned_on null or after it).",
    "lockers_without_deposit_nov_2026": "Of lockers_in_service_non_test_2026_11_30, the lockers that received no original delivery whose Europe/Dublin deposit date is in November 2026.",
    "tz_fixture_parcels": "Reserved parcels 900001 to 900008, planted at fixed UTC instants around daylight saving changes.",
    "tz_fixtures_local_date_differs_from_utc": "Of the 8 fixture parcels, those whose Europe/Dublin deposit date differs from the UTC deposit date.",
    "tz_fixtures_local_date_2026_10_25": "Of the 8 fixture parcels, those whose Europe/Dublin deposit date is 2026-10-25.",
    "tz_fixtures_utc_date_2026_10_25": "Of the 8 fixture parcels, those whose UTC deposit date is 2026-10-25.",
}


class GroundTruthRecorder:
    """Collects counts while the generator plants rows. Keys must exist in NOTES."""

    def __init__(self, seed: int) -> None:
        self.seed = seed
        self._counts: dict[str, int] = dict.fromkeys(NOTES, 0)

    def add(self, key: str, n: int = 1) -> None:
        if key not in self._counts:
            raise KeyError(f"ground truth key without a note: {key}")
        self._counts[key] += n

    def set(self, key: str, n: int) -> None:
        if key not in self._counts:
            raise KeyError(f"ground truth key without a note: {key}")
        self._counts[key] = n

    def get(self, key: str) -> int:
        return self._counts[key]

    def result(self) -> GroundTruth:
        return GroundTruth(seed=self.seed, counts=dict(self._counts), notes=dict(NOTES))


def load_ground_truth(path: Path | None = None) -> GroundTruth:
    target = path or config.GROUND_TRUTH_JSON
    return GroundTruth.model_validate(json.loads(target.read_text(encoding="utf-8")))


def write_ground_truth(truth: GroundTruth, path: Path) -> None:
    """Stable JSON: keys in NOTES order, two-space indent, LF line ends, trailing newline."""
    text = json.dumps(truth.model_dump(), indent=2) + "\n"
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
