"""Allow-lists for the guard. OWNER: guard order (wave 1).

Contract: `default_policy()` builds a `GuardPolicy` from semantic/schema.yaml (via
plainquery.data.schema) plus the node and function lists of plan 3.5. Tests pass a custom
policy or schema to check_sql, so nothing here may read global state other than schema_doc().
"""

from __future__ import annotations

from dataclasses import dataclass, field

from plainquery.data.schema import SchemaDoc


@dataclass(frozen=True)
class GuardPolicy:
    schema: SchemaDoc
    allowed_tables: frozenset[str]  # base tables a query may read
    denied_columns: frozenset[str]  # lower-cased names with policy deny
    allowed_node_classes: frozenset[str] = field(default_factory=frozenset)  # sqlglot class names
    allowed_functions: frozenset[str] = field(default_factory=frozenset)  # lower-cased
    function_deny_reasons: dict[str, str] = field(default_factory=dict)  # name -> ReasonCode value


def default_policy() -> GuardPolicy:
    raise NotImplementedError("guard order")
