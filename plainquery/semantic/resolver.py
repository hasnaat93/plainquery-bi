"""Business-term resolver. OWNER: semantic-core order (wave 1). Plan 3.4 and 3.6.

`resolve_question` is what the agent LOOP calls on the user's question before the first model step
(server side, not optional). `resolve_terms` backs the `resolve_terms` tool for the model.
Both use the same matching code (synonyms and the `ambiguity` block of metrics.yaml).
Relative time phrases ("last month", "Q3 2026", "last quarter") resolve against config.AS_OF.
"""

from __future__ import annotations

from plainquery.semantic.contracts import ResolveResult
from plainquery.semantic.models import SemanticModel


def resolve_question(question: str, model: SemanticModel | None = None) -> ResolveResult:
    raise NotImplementedError("semantic-core order")


def resolve_terms(terms: list[str], model: SemanticModel | None = None) -> ResolveResult:
    raise NotImplementedError("semantic-core order")
