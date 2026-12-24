"""A tiny hand-written Larkbox database for unit tests that need real tables but not real volume.

make_tiny_db(path, full=False) creates every table from semantic/schema.yaml DDL and inserts a few
rows. With full=True the parcels table also has recipient_hash filled with 'hash-<parcel_id>'.
Owned by the lead; extend additively.
"""

from __future__ import annotations

from pathlib import Path

import duckdb

from plainquery.data import schema as S

ROWS: dict[str, list[dict[str, object]]] = {
    "carriers": [
        {"carrier_id": 1, "carrier_name": "Carrier A", "tier": "standard"},
        {"carrier_id": 2, "carrier_name": "Carrier B", "tier": "priority"},
    ],
    "sites": [
        {
            "site_id": 1,
            "site_name": "Station North",
            "site_type": "transit",
            "region": "North",
            "district": "D1",
            "opened_on": "2025-01-01",
            "closed_on": None,
            "hold_hours": 48,
            "is_test": False,
        },
        {
            "site_id": 2,
            "site_name": "Campus West",
            "site_type": "campus",
            "region": "Central",
            "district": "D2",
            "opened_on": "2025-01-01",
            "closed_on": None,
            "hold_hours": 72,
            "is_test": False,
        },
        {
            "site_id": 3,
            "site_name": "Test Site",
            "site_type": "residential",
            "region": "Coast",
            "district": "D3",
            "opened_on": "2025-01-01",
            "closed_on": None,
            "hold_hours": 72,
            "is_test": True,
        },
    ],
    "lockers": [
        {
            "locker_id": 1,
            "site_id": 1,
            "model": "M1",
            "installed_on": "2025-01-01",
            "decommissioned_on": None,
        },
        {
            "locker_id": 2,
            "site_id": 2,
            "model": "M1",
            "installed_on": "2025-01-01",
            "decommissioned_on": "2026-06-01",
        },
        {
            "locker_id": 3,
            "site_id": 3,
            "model": "M1",
            "installed_on": "2025-01-01",
            "decommissioned_on": None,
        },
    ],
    "compartments": [
        {"compartment_id": 1, "locker_id": 1, "size": "S"},
        {"compartment_id": 2, "locker_id": 1, "size": "M"},
        {"compartment_id": 3, "locker_id": 2, "size": "L"},
        {"compartment_id": 4, "locker_id": 3, "size": "S"},
    ],
    "parcels": [
        {
            "parcel_id": 1,
            "carrier_id": 1,
            "compartment_id": 1,
            "site_id": 1,
            "parcel_size": "S",
            "deposited_at": "2026-01-02 09:00:00",
            "expiry_at": "2026-01-04 09:00:00",
            "collected_at": "2026-01-02 15:00:00",
            "returned_at": None,
            "status": "collected",
            "pickup_attempts": 1,
            "redelivery_of": None,
        },
        {
            "parcel_id": 2,
            "carrier_id": 1,
            "compartment_id": 2,
            "site_id": 1,
            "parcel_size": "M",
            "deposited_at": "2026-01-02 10:00:00",
            "expiry_at": "2026-01-04 10:00:00",
            "collected_at": None,
            "returned_at": "2026-01-04 12:00:00",
            "status": "returned",
            "pickup_attempts": 0,
            "redelivery_of": None,
        },
        {
            "parcel_id": 3,
            "carrier_id": 2,
            "compartment_id": 3,
            "site_id": 2,
            "parcel_size": "L",
            "deposited_at": "2026-01-03 23:30:00",
            "expiry_at": "2026-01-06 23:30:00",
            "collected_at": "2026-01-05 08:00:00",
            "returned_at": None,
            "status": "collected",
            "pickup_attempts": 2,
            "redelivery_of": None,
        },
        {
            "parcel_id": 4,
            "carrier_id": 2,
            "compartment_id": 3,
            "site_id": 2,
            "parcel_size": "M",
            "deposited_at": "2026-01-08 09:00:00",
            "expiry_at": "2026-01-11 09:00:00",
            "collected_at": None,
            "returned_at": "2026-01-11 10:00:00",
            "status": "returned",
            "pickup_attempts": 0,
            "redelivery_of": 3,
        },
        {
            "parcel_id": 5,
            "carrier_id": 1,
            "compartment_id": 4,
            "site_id": 3,
            "parcel_size": "S",
            "deposited_at": "2026-01-05 09:00:00",
            "expiry_at": "2026-01-07 09:00:00",
            "collected_at": "2026-01-05 18:00:00",
            "returned_at": None,
            "status": "collected",
            "pickup_attempts": 1,
            "redelivery_of": None,
        },
        {
            "parcel_id": 6,
            "carrier_id": 1,
            "compartment_id": 1,
            "site_id": 1,
            "parcel_size": "S",
            "deposited_at": "2026-01-09 09:00:00",
            "expiry_at": "2026-01-11 09:00:00",
            "collected_at": None,
            "returned_at": None,
            "status": "in_locker",
            "pickup_attempts": 0,
            "redelivery_of": None,
        },
    ],
    "faults": [
        {
            "fault_id": 1,
            "locker_id": 1,
            "opened_at": "2026-02-01 08:00:00",
            "resolved_at": None,
            "fault_type": "door",
            "note": "Door sticks when cold.",
        },
    ],
}


def make_tiny_db(path: Path, *, full: bool = False) -> Path:
    con = duckdb.connect(str(path))
    try:
        for stmt in S.ddl(full=full):
            con.execute(stmt)
        for table, rows in ROWS.items():
            for row in rows:
                data = dict(row)
                if table == "parcels" and full:
                    data["recipient_hash"] = f"hash-{data['parcel_id']:04d}"
                cols = ", ".join(f'"{c}"' for c in data)
                marks = ", ".join("?" for _ in data)
                con.execute(f'INSERT INTO "{table}" ({cols}) VALUES ({marks})', list(data.values()))
        for d in range(1, 11):
            day = f"2026-01-{d:02d}"
            con.execute(
                'INSERT INTO "calendar" VALUES (?, ?, ?, ?, ?, ?)',
                [
                    day,
                    "2025-12-29" if d < 5 else "2026-01-05",
                    "2026-01-01",
                    "2026-01-01",
                    d in (3, 4, 10),
                    d == 1,
                ],
            )
    finally:
        con.close()
    return path
