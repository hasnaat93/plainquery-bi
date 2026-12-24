"""Typed errors. Every error the API or a tool reports carries a stable code."""

from __future__ import annotations

from typing import Any


class PlainqueryError(Exception):
    """Base class. `code` is stable and machine readable; `message` is for a person."""

    code: str = "error"

    def __init__(
        self, message: str, *, code: str | None = None, detail: dict[str, Any] | None = None
    ):
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        self.detail: dict[str, Any] = detail or {}

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            **({"detail": self.detail} if self.detail else {}),
        }


class SemanticError(PlainqueryError):
    """Bad metric query: unknown metric, disallowed dimension, bad time range."""

    code = "semantic_error"


class GuardRejected(PlainqueryError):
    """The guard refused the SQL. `detail["reasons"]` holds the list of reason dicts."""

    code = "guard_rejected"


class QueryTimeout(PlainqueryError):
    code = "timeout"


class QueryMemoryExceeded(PlainqueryError):
    code = "memory_limit"


class TimestamptzResult(PlainqueryError):
    code = "timestamptz_result"


class DatabaseError(PlainqueryError):
    """Any other engine failure. The message never contains a traceback or a file path."""

    code = "database_error"


class ToolInputError(PlainqueryError):
    code = "invalid_tool_input"


class DriverError(PlainqueryError):
    """A model driver failed. `retryable` tells the loop whether one retry is allowed."""

    code = "driver_error"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        retryable: bool = False,
        detail: dict[str, Any] | None = None,
    ):
        super().__init__(message, code=code, detail=detail)
        self.retryable = retryable
