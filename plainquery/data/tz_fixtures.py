"""Hand-written time-zone fixtures (gold case G-TZ). The local dates are written by hand, never computed.

Europe/Dublin is UTC+0 in winter (GMT) and UTC+1 in summer (IST). The clock moves at 01:00 UTC on the
last Sunday of March (forward) and of October (back). In 2026 those Sundays are 29 March and 25 October.

Worked out by hand:
- 2026-07-01 23:30 UTC is summer time, so local 00:30 on 2 July: local date 2026-07-02.
- 2026-03-28 23:30 UTC: still winter time, local 23:30 on 28 March.
- 2026-03-29 00:30 UTC: one half hour before the change, local 00:30 on 29 March.
- 2026-03-29 01:30 UTC: after the change, local 02:30 on 29 March.
- 2026-10-24 23:30 UTC: summer time, local 00:30 on 25 October: local date 2026-10-25.
- 2026-10-25 00:30 UTC: still summer time, local 01:30 on 25 October.
- 2026-10-25 01:30 UTC: after the change back, local 01:30 on 25 October.
- 2026-10-25 23:30 UTC: winter time, local 23:30 on 25 October.
Only the first and the fifth have a local date that differs from the UTC date.

The generator plants these as original deliveries at one ordinary non-test site, with these ids.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime


@dataclass(frozen=True)
class TzFixture:
    parcel_id: int
    deposited_at_utc: datetime  # naive, stored as UTC
    local_date: date  # Europe/Dublin calendar date, written by hand
    note: str


TZ_FIXTURES: list[TzFixture] = [
    TzFixture(
        900001,
        datetime(2026, 7, 1, 23, 30, 0),
        date(2026, 7, 2),
        "Summer time: 23:30 UTC is 00:30 local on the next day.",
    ),
    TzFixture(
        900002,
        datetime(2026, 3, 28, 23, 30, 0),
        date(2026, 3, 28),
        "Evening before the clock change in March: local equals UTC.",
    ),
    TzFixture(
        900003,
        datetime(2026, 3, 29, 0, 30, 0),
        date(2026, 3, 29),
        "Half an hour before the March change: local equals UTC.",
    ),
    TzFixture(
        900004,
        datetime(2026, 3, 29, 1, 30, 0),
        date(2026, 3, 29),
        "After the March change: local time is 02:30, same date as UTC.",
    ),
    TzFixture(
        900005,
        datetime(2026, 10, 24, 23, 30, 0),
        date(2026, 10, 25),
        "Still summer time: 23:30 UTC on 24 October is 00:30 local on 25 October.",
    ),
    TzFixture(
        900006,
        datetime(2026, 10, 25, 0, 30, 0),
        date(2026, 10, 25),
        "Summer time, half an hour before the October change: local 01:30.",
    ),
    TzFixture(
        900007,
        datetime(2026, 10, 25, 1, 30, 0),
        date(2026, 10, 25),
        "After the October change back: local 01:30 again, same date.",
    ),
    TzFixture(
        900008,
        datetime(2026, 10, 25, 23, 30, 0),
        date(2026, 10, 25),
        "Winter time again: local equals UTC.",
    ),
]
