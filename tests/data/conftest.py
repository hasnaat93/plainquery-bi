"""Fixtures for the data tests. One generation per test session (RAM is scarce)."""

from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from plainquery.data import schema as S
from plainquery.data.generate import Generated, Row, generate

DUBLIN = ZoneInfo("Europe/Dublin")
UTC = ZoneInfo("UTC")


def local_date(utc_naive: datetime) -> date:
    """Europe/Dublin calendar date of a naive UTC timestamp, from the tz database (zoneinfo)."""
    return utc_naive.replace(tzinfo=UTC).astimezone(DUBLIN).date()


class Cols:
    """Column positions of the generated (full) rows of one table."""

    def __init__(self, table: str) -> None:
        self.names = S.column_names(table, full=True)

    def __getattr__(self, name: str) -> int:
        try:
            return self.names.index(name)
        except ValueError as exc:
            raise AttributeError(name) from exc


@pytest.fixture(scope="session")
def generated() -> Generated:
    """The full generation (with recipient_hash), done once per session."""
    return generate(full=True)


@pytest.fixture(scope="session")
def parcels(generated: Generated) -> list[Row]:
    return generated.tables["parcels"]


@pytest.fixture(scope="session")
def parcel_local_dates(parcels: list[Row]) -> list[date]:
    """Local date of every parcel's deposit via zoneinfo, in the same order as `parcels`."""
    c = Cols("parcels")
    return [local_date(r[c.deposited_at]) for r in parcels]
