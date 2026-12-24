"""`plainquery lint`: metrics.yaml checks (AC3). OWNER: semantic-core order (wave 1), finished by the
tools-integration order in wave 2 (guard-backed checks need the guard from wave 1).

Checks: unique ids, owner/grain/description present, dimensions exist, every referenced table and
column is in the schema policy, every template fragment parses in sqlglot with typed parameters and
passes the guard with sample parameters, every metric has at least one gold case (reads
evals/gold.yaml when present).
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

from plainquery.semantic.models import SemanticModel


class LintIssue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    severity: Literal["error", "warning"]
    code: str
    where: str  # e.g. "metric:pickup_rate"
    message: str


def lint(model: SemanticModel | None = None, *, check_gold: bool = True) -> list[LintIssue]:
    raise NotImplementedError("semantic-core order")
