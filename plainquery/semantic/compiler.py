"""MetricQuery -> CompiledQuery. OWNER: semantic-core order (wave 1). Plan 3.4 is the specification.

Builds a sqlglot AST; user values become literal nodes through sqlglot, never string pasting.
Default filters are always applied and listed in `notes`. Raises SemanticError with a clear message
(naming the allowed dimensions) for an unknown metric, a disallowed dimension or a bad range.
The output column naming contract is in contracts.py.
"""

from __future__ import annotations

from plainquery.semantic.contracts import CompiledQuery, MetricQuery
from plainquery.semantic.models import SemanticModel


def compile_query(query: MetricQuery, model: SemanticModel | None = None) -> CompiledQuery:
    raise NotImplementedError("semantic-core order")
