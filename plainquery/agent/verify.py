"""Claim verification. OWNER: agent-core order (wave 1). Plan 3.6 "Verification" is the algorithm.

Contract:
    verify_final(final, store, context) -> VerifyResult
Pure and deterministic. Proves numbers come from the result set, not that the question was answered
correctly (the README says so). The loop turns issues into a repair message naming the exact
failing placeholder or word; after config.MAX_ANSWER_REPAIRS failed repairs the answer is withheld.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from plainquery.agent.schemas import FinalOutput
from plainquery.agent.trace import VerifiedClaim
from plainquery.tools.results import ResultStore

# Issue codes: missing_claim, unused_claim, bad_ref, non_numeric_ref, unbound_number,
# unbound_number_word, unbacked_comparison, unbound_year_or_quarter, bad_chart, text_too_long.


class VerifyIssue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str
    detail: str  # names the failing placeholder, digit run or word


class VerifyContext(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str
    texts: list[str] = Field(
        default_factory=list
    )  # definitions and other trusted text shown to the model


class VerifyResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ok: bool
    issues: list[VerifyIssue] = Field(default_factory=list)
    rendered_text: str | None = None  # text with placeholders replaced by formatted values
    claims: list[VerifiedClaim] = Field(default_factory=list)


def verify_final(final: FinalOutput, store: ResultStore, context: VerifyContext) -> VerifyResult:
    raise NotImplementedError("agent-core order")
