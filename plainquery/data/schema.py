"""Schema document (semantic/schema.yaml) as typed objects, plus DDL for the databases.

This is the single source for table and column names: the DDL, the guard allow-lists
and the describe_schema tool all read it. Do not duplicate column lists elsewhere.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict

from plainquery.config import SCHEMA_YAML


class ColumnDoc(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: str
    description: str
    policy: Literal["allow", "deny"] = "allow"
    pii: Literal["none", "pseudonymous"] = "none"
    in_hosted: bool = True  # False: exists only in the full test build


class TableDoc(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: str
    primary_key: str
    columns: dict[str, ColumnDoc]


class SchemaDoc(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int
    tables: dict[str, TableDoc]

    def denied_columns(self) -> set[str]:
        """Lower-cased names of every column with policy deny (in any table)."""
        return {
            c.lower()
            for t in self.tables.values()
            for c, d in t.columns.items()
            if d.policy == "deny"
        }

    def tables_with_denied(self) -> set[str]:
        return {
            n for n, t in self.tables.items() if any(d.policy == "deny" for d in t.columns.values())
        }


def load_schema_doc(path: Path | None = None) -> SchemaDoc:
    return SchemaDoc.model_validate(
        yaml.safe_load((path or SCHEMA_YAML).read_text(encoding="utf-8"))
    )


@lru_cache(maxsize=1)
def schema_doc() -> SchemaDoc:
    """Parsed once per process."""
    return load_schema_doc()


def column_names(table: str, *, full: bool = False) -> list[str]:
    """Column names in declaration order. `full=False` omits columns not in the hosted build."""
    t = schema_doc().tables[table]
    return [c for c, d in t.columns.items() if full or d.in_hosted]


def create_table_sql(table: str, *, full: bool = False) -> str:
    t = schema_doc().tables[table]
    cols = []
    for name, d in t.columns.items():
        if not (full or d.in_hosted):
            continue
        pk = " PRIMARY KEY" if name == t.primary_key else ""
        cols.append(f'"{name}" {d.type}{pk}')
    return f'CREATE TABLE "{table}" (' + ", ".join(cols) + ")"


def ddl(*, full: bool = False) -> list[str]:
    """CREATE TABLE statements for every table, in dependency order."""
    return [create_table_sql(t, full=full) for t in TABLE_ORDER]


TABLE_ORDER = ["carriers", "sites", "lockers", "compartments", "parcels", "faults", "calendar"]
