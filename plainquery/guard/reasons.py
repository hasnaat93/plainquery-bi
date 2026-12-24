"""Guard result types. Contract shared by the guard, the engine, the API, the tools and the UI."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class ReasonCode(StrEnum):
    # Input
    EMPTY_QUERY = "empty_query"
    TOO_LONG = "too_long"
    INVALID_INPUT = "invalid_input"  # NUL byte, not text
    # Parse
    PARSE_ERROR = "parse_error"
    MULTIPLE_STATEMENTS = "multiple_statements"
    # Statement and construct allow-lists
    STATEMENT_NOT_ALLOWED = "statement_not_allowed"
    CONSTRUCT_NOT_ALLOWED = "construct_not_allowed"
    RECURSIVE_CTE_NOT_ALLOWED = "recursive_cte_not_allowed"
    # Functions
    FUNCTION_NOT_ALLOWED = "function_not_allowed"
    FILE_OR_SYSTEM_FUNCTION = "file_or_system_function"
    RESOURCE_FUNCTION = "resource_function"
    NONDETERMINISTIC_TIME = "nondeterministic_time"
    # Tables and columns
    TABLE_FUNCTION_NOT_ALLOWED = "table_function_not_allowed"
    TABLE_NOT_ALLOWED = "table_not_allowed"
    RESTRICTED_COLUMN = "restricted_column"
    UNKNOWN_COLUMN = "unknown_column"
    AMBIGUOUS_COLUMN = "ambiguous_column"
    TABLE_AS_VALUE = "table_as_value"
    # Shape
    CARTESIAN_JOIN = "cartesian_join"
    QUERY_TOO_COMPLEX = "query_too_complex"
    # Added by the guard order (may add, never rename or remove)
    INVALID_IDENTIFIER = "invalid_identifier"  # a name with characters outside plain ASCII
    RENDER_MISMATCH = "render_mismatch"  # re-rendered SQL did not parse back to the same tree


class Reason(BaseModel):
    """One problem found. Messages are written for a person, not for a log."""

    model_config = ConfigDict(extra="forbid")

    code: ReasonCode
    message: str
    fragment: str | None = None  # the offending SQL text, trimmed
    hint: str | None = None


class GuardResult(BaseModel):
    """All reasons are collected (not first-fail) so the live UI can list every problem."""

    model_config = ConfigDict(extra="forbid")

    ok: bool
    reasons: list[Reason] = Field(default_factory=list)
    normalized_sql: str | None = None  # the ONLY text ever sent to DuckDB; None when not ok
    tables: list[str] = Field(default_factory=list)
    columns: list[str] = Field(default_factory=list)  # "table.column", after star expansion
    functions: list[str] = Field(default_factory=list)
    limit_note: str | None = None  # e.g. "LIMIT added: 501" or "LIMIT clamped from 5000 to 500"
    statement_hash: str | None = (
        None  # short hex prefix of normalized_sql, used for the UI door number
    )

    def codes(self) -> list[str]:
        return [r.code.value for r in self.reasons]
