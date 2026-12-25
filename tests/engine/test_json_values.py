"""to_json_value: numbers a browser or the claim checker would misread."""

from __future__ import annotations

import decimal
import math
from pathlib import Path

import pytest

from plainquery import config
from plainquery.config import LIVE
from plainquery.engine import execute_guarded, to_json_value


def test_infinity_and_nan_become_null_not_a_string() -> None:
    assert to_json_value(float("inf")) is None
    assert to_json_value(float("-inf")) is None
    assert to_json_value(math.nan) is None


def test_integers_beyond_2_to_the_53_become_strings() -> None:
    assert to_json_value(2**53) == 2**53
    assert to_json_value(2**53 + 1) == str(2**53 + 1)
    assert to_json_value(-(2**53) - 1) == str(-(2**53) - 1)
    assert to_json_value(71841155166000000000000) == "71841155166000000000000"


def test_decimals_that_a_float_cannot_hold_become_strings() -> None:
    assert to_json_value(decimal.Decimal("2.25")) == 2.25
    big = decimal.Decimal("123456789012345678901234567890")
    assert to_json_value(big) == "123456789012345678901234567890"
    assert to_json_value(decimal.Decimal("0.1234567890123456789")) == "0.1234567890123456789"


def test_division_by_zero_gives_null_in_a_numeric_column(hosted_db_path: Path) -> None:
    out = execute_guarded("SELECT 1/0 AS x", LIVE)
    assert out.result.rows == [[None]]
    assert out.result.columns[0].type == "DOUBLE"


def test_a_huge_sum_keeps_its_column_type_and_exact_digits(hosted_db_path: Path) -> None:
    out = execute_guarded("SELECT sum(parcel_id) * 1000000000000 AS big FROM parcels", LIVE)
    value = out.result.rows[0][0]
    assert isinstance(value, str) and value.isdigit() and int(value) > 2**53
    assert out.result.columns[0].type in ("HUGEINT", "DECIMAL(38,0)", "BIGINT", "UHUGEINT")
    assert config.HOSTED_DB.exists()
