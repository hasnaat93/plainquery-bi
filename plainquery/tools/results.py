"""Server-side result store. Full result sets (<= 1000 rows) stay here under a result_id; the model
sees at most 50 rows or 6000 characters. Claims in a final answer reference cells in this store.
FROZEN by the lead (implemented; extend only additively).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from plainquery.engine import ColumnInfo, JsonValue, ResultSet
from plainquery.errors import ToolInputError
from plainquery.semantic.contracts import MetricRef


@dataclass
class StoredResult:
    result_id: str
    sql: str  # the executed (normalized) SQL
    columns: list[ColumnInfo]
    rows: list[list[JsonValue]]
    row_count: int
    truncated: bool
    metric_ref: MetricRef | None = None
    unit_by_column: dict[str, str] = field(default_factory=dict)  # column -> ratio|count|hours
    notes: list[str] = field(default_factory=list)

    def column_index(self, name: str) -> int:
        for i, c in enumerate(self.columns):
            if c.name == name:
                return i
        raise ToolInputError(f"result {self.result_id} has no column {name!r}", code="bad_ref")

    def cell(self, row: int, column: str) -> JsonValue:
        if not 0 <= row < len(self.rows):
            raise ToolInputError(f"result {self.result_id} has no row {row}", code="bad_ref")
        return self.rows[row][self.column_index(column)]

    def column_values(self, column: str) -> list[JsonValue]:
        i = self.column_index(column)
        return [r[i] for r in self.rows]


class ResultStore:
    """Ids are r1, r2, ... in creation order, so a replay produces the same ids."""

    def __init__(self) -> None:
        self._items: dict[str, StoredResult] = {}

    def add(
        self,
        rs: ResultSet,
        *,
        sql: str,
        metric_ref: MetricRef | None = None,
        unit_by_column: dict[str, str] | None = None,
        notes: list[str] | None = None,
    ) -> StoredResult:
        rid = f"r{len(self._items) + 1}"
        item = StoredResult(
            result_id=rid,
            sql=sql,
            columns=list(rs.columns),
            rows=[list(r) for r in rs.rows],
            row_count=rs.row_count,
            truncated=rs.truncated,
            metric_ref=metric_ref,
            unit_by_column=dict(unit_by_column or {}),
            notes=list(notes or []),
        )
        self._items[rid] = item
        return item

    def get(self, result_id: str) -> StoredResult:
        try:
            return self._items[result_id]
        except KeyError:
            raise ToolInputError(f"unknown result_id {result_id!r}", code="bad_ref") from None

    def ids(self) -> list[str]:
        return list(self._items)

    def __len__(self) -> int:
        return len(self._items)
