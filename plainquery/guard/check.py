"""The guard. OWNER: guard order (wave 1). Plan section 3.5 is the specification.

Contract (other orders import exactly this):
    check_sql(sql, profile=LIVE, policy=None) -> GuardResult

Never raises for bad SQL: every problem becomes a Reason. All reasons are collected.
`normalized_sql` is the sqlglot re-render (duckdb dialect, comments dropped, LIMIT applied)
and is the only text the engine executes.
"""

from __future__ import annotations

from plainquery.config import LIVE, Profile
from plainquery.guard.policy import GuardPolicy
from plainquery.guard.reasons import GuardResult


def check_sql(sql: str, profile: Profile = LIVE, policy: GuardPolicy | None = None) -> GuardResult:
    raise NotImplementedError("guard order")
