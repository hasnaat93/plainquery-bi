"""MetricQuery -> CompiledQuery.

Builds a sqlglot AST; user values become literal nodes through sqlglot, never string pasting.
Default filters are always applied and listed in `notes`. Raises SemanticError with a clear message
(naming the allowed dimensions) for an unknown metric, a disallowed dimension or a bad range.
The output column naming contract is in contracts.py.

Only trusted text from metrics.yaml is parsed from strings. Everything a caller supplies (dimension
filter values, dates) is turned into a literal node, and every `:name` parameter in a YAML fragment
is replaced by `CAST('<iso date>' AS DATE)`. The SQL shape is chosen to pass the guard:
allow-listed functions only, no comma joins, every ON uses both sides, at most 4 joins.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from plainquery import config
from plainquery.errors import SemanticError
from plainquery.semantic.contracts import (
    ColumnSpec,
    CompiledQuery,
    FilterSpec,
    MetricQuery,
    TimeRange,
)
from plainquery.semantic.loader import find_metric, metric_ref, semantic
from plainquery.semantic.models import (
    BaseDef,
    DimensionDef,
    MetricDef,
    SemanticModel,
    metric_filter_objects,
)

TIME_WORDS = {"day", "week", "month", "quarter", "year", "period"}
BAD_FRAGMENT = "invalid_fragment"


@dataclass(frozen=True)
class _Params:
    """Dates bound into `:name` placeholders."""

    as_of: date
    from_date: date
    to_date: date
    period_end: date

    def get(self, name: str) -> date | None:
        return {
            "as_of": self.as_of,
            "from_date": self.from_date,
            "to_date": self.to_date,
            "period_end": self.period_end,
        }.get(name)


def _date_literal(d: date) -> exp.Expr:
    return exp.Cast(this=exp.Literal.string(d.isoformat()), to=exp.DataType.build("DATE"))


def _parse(sql: str, what: str) -> exp.Expr:
    try:
        return sqlglot.parse_one(sql, read="duckdb")
    except SqlglotError as e:
        raise SemanticError(
            f"{what} does not parse as SQL: {str(e)[:120]}", code=BAD_FRAGMENT
        ) from e


def _bind(tree: exp.Expr, params: _Params, what: str) -> exp.Expr:
    """Replace every :name placeholder by a typed date literal node."""

    def repl(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.Placeholder):
            value = params.get(node.name)
            if value is None:
                raise SemanticError(
                    f"{what} uses unknown parameter :{node.name}", code=BAD_FRAGMENT
                )
            return _date_literal(value)
        return node

    return tree.transform(repl)


def fragment(sql: str, params: _Params, what: str) -> exp.Expr:
    return _bind(_parse(sql, what), params, what)


def outer_aliases(tree: exp.Expr) -> set[str]:
    """Table aliases referenced by columns that are not inside a nested subquery."""
    found: set[str] = set()
    for col in tree.find_all(exp.Column):
        if not col.table:
            continue
        node: exp.Expr | None = col.parent
        nested = False
        while node is not None and node is not tree:
            if isinstance(node, (exp.Select, exp.Subquery)):
                nested = True
                break
            node = node.parent
        if not nested:
            found.add(col.table)
    return found


def _source_aliases(select: exp.Select) -> set[str]:
    """Aliases the FROM clause and its joins make available (top level only)."""
    names: set[str] = set()
    from_ = select.args.get("from_") or select.args.get("from")
    if from_ is not None:
        names.add(from_.this.alias_or_name)
    for j in select.args.get("joins") or []:
        names.add(j.this.alias_or_name)
    return names


def _allowed_dimension_error(metric: MetricDef, name: str, what: str) -> SemanticError:
    allowed = ", ".join(metric.dimensions)
    extra = ""
    if name in TIME_WORDS:
        extra = (
            " Time is not a dimension: use time_range.grain ('day', 'month' or 'quarter') "
            "to get a `period` column."
        )
    return SemanticError(
        f"{what} {name!r} is not allowed for metric {metric.id!r}. "
        f"Allowed dimensions: {allowed}.{extra}",
        code="dimension_not_allowed",
        detail={"allowed": list(metric.dimensions), "given": name},
    )


def _check_range(tr: TimeRange, as_of: date) -> None:
    if tr.from_ >= tr.to:
        raise SemanticError(
            f"time_range.from ({tr.from_}) must be before time_range.to ({tr.to}); "
            "`to` is exclusive.",
            code="bad_time_range",
        )
    if tr.from_ >= as_of:
        raise SemanticError(
            f"time_range starts on {tr.from_}, which is not before the as-of date {as_of}. "
            "There is no data from the as-of date on.",
            code="bad_time_range",
        )


def _literal(value: str | int | bool, dim_id: str, d: DimensionDef) -> exp.Expr:
    """A typed literal node for one filter value, checked against the dimension's type."""
    if d.type == "bool":
        if not isinstance(value, bool):
            raise SemanticError(f"Filter on {dim_id!r} needs true or false.", code="bad_filter")
        return exp.Boolean(this=value)
    if d.type == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            raise SemanticError(f"Filter on {dim_id!r} needs whole numbers.", code="bad_filter")
        return exp.Literal.number(value)
    if not isinstance(value, str):
        raise SemanticError(f"Filter on {dim_id!r} needs text values.", code="bad_filter")
    if d.values is not None:
        by_lower = {v.lower(): v for v in d.values}
        canonical = by_lower.get(value.lower())
        if canonical is None:
            raise SemanticError(
                f"{value!r} is not a value of {dim_id!r}. Allowed values: {', '.join(d.values)}.",
                code="bad_filter",
                detail={"allowed": list(d.values)},
            )
        return exp.Literal.string(canonical)
    return exp.Literal.string(value)


def _dimension_filter(
    spec: FilterSpec, metric: MetricDef, model: SemanticModel, params: _Params
) -> exp.Expr:
    if spec.dimension not in metric.dimensions:
        raise _allowed_dimension_error(metric, spec.dimension, "Filter dimension")
    d = model.dimensions[spec.dimension]
    target = fragment(d.expression, params, f"dimension {spec.dimension}")
    lits = [_literal(v, spec.dimension, d) for v in spec.values]
    if spec.op in ("=", "!=") and len(lits) != 1:
        raise SemanticError(
            f"Filter operator {spec.op!r} takes exactly one value; use 'in' for several.",
            code="bad_filter",
        )
    if spec.op == "=":
        return exp.EQ(this=target, expression=lits[0])
    if spec.op == "!=":
        return exp.NEQ(this=target, expression=lits[0])
    return exp.In(this=target, expressions=lits)


def _period_expr(time_expr: exp.Expr, grain: str) -> exp.Expr:
    if grain == "day":
        return time_expr.copy()
    bucket = exp.func("date_trunc", exp.Literal.string(grain), time_expr.copy(), dialect="duckdb")
    return exp.Cast(this=bucket, to=exp.DataType.build("DATE"))


def _from_clause(
    metric: MetricDef,
    model: SemanticModel,
    needed: set[str],
    params: _Params,
) -> exp.Select:
    """FROM + joins as an otherwise empty Select. Optional joins appear only when needed."""
    if metric.kind == "template":
        assert metric.template is not None
        text = metric.template.from_sql
        tree = _bind(_parse(f"SELECT 1 FROM {text}", f"template of {metric.id}"), params, metric.id)
        assert isinstance(tree, exp.Select)
        missing = needed - _source_aliases(tree)
        if missing:
            raise SemanticError(
                f"metric {metric.id!r} uses aliases its template does not provide: "
                f"{sorted(missing)}",
                code="invalid_semantic_model",
            )
        return tree
    assert metric.base is not None
    base: BaseDef = model.bases[metric.base]
    probe = _parse(f"SELECT 1 FROM {base.from_sql}", f"base {metric.base}")
    assert isinstance(probe, exp.Select)
    missing = needed - _source_aliases(probe) - set(base.joins)
    if missing:
        raise SemanticError(
            f"metric {metric.id!r} uses aliases that base {metric.base!r} cannot join: "
            f"{sorted(missing)}",
            code="invalid_semantic_model",
        )
    joins = [base.joins[a] for a in base.joins if a in needed]
    tree = _parse(" ".join([f"SELECT 1 FROM {base.from_sql}", *joins]), f"base {metric.base}")
    assert isinstance(tree, exp.Select)
    return tree


def _dedupe_conjuncts(tree: exp.Expr) -> None:
    """Drop a repeated predicate in a WHERE. A template that caps its days at the as-of date meets
    a range that already ends there, and the same `date < X` would otherwise be printed twice."""
    for where in tree.find_all(exp.Where):
        parts = list(where.this.flatten()) if isinstance(where.this, exp.And) else [where.this]
        kept: list[exp.Expr] = []
        for part in parts:
            if all(part != k for k in kept):
                kept.append(part.copy())
        if len(kept) != len(parts):
            where.set("this", exp.and_(*kept, copy=False))


def _bucket_start(d: date, grain: str) -> date:
    month = d.month if grain == "month" else 3 * ((d.month - 1) // 3) + 1
    return date(d.year, month, 1)


def _next_bucket(start: date, grain: str) -> date:
    years, month0 = divmod(start.month - 1 + (1 if grain == "month" else 3), 12)
    return date(start.year + years, month0 + 1, 1)


def _partial_bucket_notes(tr: TimeRange, grain: str, as_of: date) -> list[str]:
    """Name a first or last row that covers only part of its month or quarter.

    date_trunc labels a row with the start of its period, so a range that starts or ends inside a
    period gives a row that looks complete and is not. Nothing is measured from the as-of date on, so
    a range that ends later is read as ending there."""
    if grain not in ("month", "quarter"):
        return []
    end = min(tr.to, as_of)
    if end <= tr.from_:
        return []
    first = _bucket_start(tr.from_, grain)
    last = _bucket_start(end - timedelta(days=1), grain)
    notes: list[str] = []
    if first == last:
        if tr.from_ != first or end != _next_bucket(first, grain):
            notes.append(
                f"Partial {grain}: the row for {first} covers only {tr.from_} to {end} (exclusive)."
            )
        return notes
    if tr.from_ != first:
        notes.append(
            f"Partial {grain}: the first row ({first}) covers only {tr.from_} to "
            f"{_next_bucket(first, grain)} (exclusive)."
        )
    if end != _next_bucket(last, grain):
        notes.append(
            f"Partial {grain}: the last row ({last}) covers only {last} to {end} (exclusive)."
        )
    return notes


def _snapshot_notes(period_end: date) -> str:
    return f"Point in time: evaluated on the last local day of the range, {period_end}."


def compile_query(
    query: MetricQuery, model: SemanticModel | None = None, *, probe: bool = False
) -> CompiledQuery:
    """`probe=True` compiles the same query with one extra row of limit. The caller runs it only to
    learn whether the limit cut the result; its SQL is never shown as the answer's SQL."""
    model = model or semantic()
    metric = find_metric(query.metric_id, model)
    as_of = model.as_of
    tr = query.time_range
    grain = tr.grain if tr else "none"

    # ---- validate the request ---------------------------------------------------------------
    if len(set(query.dimensions)) != len(query.dimensions):
        raise SemanticError("A dimension was listed twice.", code="duplicate_dimension")
    for dim in query.dimensions:
        if dim not in metric.dimensions:
            raise _allowed_dimension_error(metric, dim, "Dimension")
    if metric.time_mode == "snapshot" and grain != "none":
        raise SemanticError(
            f"Metric {metric.id!r} is a point-in-time measure and has no time grain. "
            "Use time_range with grain 'none' and ask for each period separately.",
            code="grain_not_supported",
        )
    if tr is not None:
        _check_range(tr, as_of)
    from_date = tr.from_ if tr else config.DATA_START
    to_date = tr.to if tr else as_of
    period_end = min(to_date - timedelta(days=1), as_of - timedelta(days=1))
    params = _Params(as_of=as_of, from_date=from_date, to_date=to_date, period_end=period_end)

    order_keys = ([] if grain == "none" else ["period"]) + list(query.dimensions) + [metric.id]
    for o in query.order_by:
        if o.by not in order_keys:
            raise SemanticError(
                f"Cannot order by {o.by!r}. Allowed: {', '.join(order_keys)}.",
                code="bad_order_by",
                detail={"allowed": order_keys},
            )

    # ---- build the fragments ----------------------------------------------------------------
    filters = metric_filter_objects(model, metric)
    metric_expr = fragment(metric.expression, params, f"expression of {metric.id}")
    where: list[exp.Expr] = [fragment(f.predicate, params, f"filter {f.name}") for f in filters]
    time_expr: exp.Expr | None = None
    if metric.time_dimension is not None:
        time_expr = fragment(
            model.dimensions[metric.time_dimension].expression,
            params,
            f"time dimension {metric.time_dimension}",
        )
    if metric.time_mode == "range" and tr is not None:
        assert time_expr is not None
        where.append(exp.GTE(this=time_expr.copy(), expression=_date_literal(tr.from_)))
        where.append(exp.LT(this=time_expr.copy(), expression=_date_literal(tr.to)))
    for spec in query.filters:
        where.append(_dimension_filter(spec, metric, model, params))

    dim_exprs = {
        dim: fragment(model.dimensions[dim].expression, params, f"dimension {dim}")
        for dim in query.dimensions
    }
    period: exp.Expr | None = None
    if grain != "none":
        assert time_expr is not None  # snapshot metrics were rejected above
        period = _period_expr(time_expr, grain)

    needed: set[str] = set()
    for tree in [metric_expr, *where, *dim_exprs.values(), *([period] if period else [])]:
        needed |= outer_aliases(tree)
    select = _from_clause(metric, model, needed, params)

    # ---- assemble ---------------------------------------------------------------------------
    group_by: list[exp.Expr] = ([period.copy()] if period else []) + [
        e.copy() for e in dim_exprs.values()
    ]
    items: list[exp.Expr] = []
    if period:
        items.append(exp.alias_(period.copy(), "period", copy=False))
    for dim, e in dim_exprs.items():
        items.append(exp.alias_(e.copy(), dim, copy=False))
    items.append(exp.alias_(metric_expr, metric.id, copy=False))
    select.set("expressions", items)
    if where:
        select = select.where(*where, copy=False)
    if group_by:
        select = select.group_by(*group_by, copy=False)

    orders = [(o.by, o.direction == "desc") for o in query.order_by]
    named = {k for k, _ in orders}
    default_keys = ([] if grain == "none" else ["period"]) + list(query.dimensions)
    orders += [(k, False) for k in default_keys if k not in named]
    if orders:
        select = select.order_by(
            *[exp.Ordered(this=exp.column(k), desc=desc) for k, desc in orders], copy=False
        )
    select = select.limit(query.limit + 1 if probe else query.limit, copy=False)

    # ---- result description -----------------------------------------------------------------
    columns: list[ColumnSpec] = []
    if period:
        columns.append(ColumnSpec(name="period", role="time", label="Period"))
    for dim in query.dimensions:
        columns.append(ColumnSpec(name=dim, role="dimension", label=model.dimensions[dim].label))
    columns.append(ColumnSpec(name=metric.id, role="metric", label=metric.name, unit=metric.unit))

    notes = [f"As-of date: {as_of}. Relative dates resolve against it, not the clock."]
    notes += [f"Filter {f.name}: {f.reason}" for f in filters]
    if metric.time_mode == "snapshot":
        notes.append(_snapshot_notes(period_end))
    elif tr is not None:
        what = "calendar days" if metric.time_mode == "params" else "deposit dates"
        notes.append(
            f"Local {model.timezone} {what} from {tr.from_} (inclusive) to {tr.to} "
            f"(exclusive)" + (f", one row per {grain}." if grain != "none" else ".")
        )
        notes += _partial_bucket_notes(tr, grain, as_of)
    else:
        notes.append(f"No time range given: all data up to the as-of date {as_of}.")
    if metric.time_mode == "params":
        notes.append("Days on or after the as-of date are not measured.")
    if tr is not None and tr.to > as_of:
        notes.append(f"The range ends after the as-of date. There is no data from {as_of} on.")

    _dedupe_conjuncts(select)
    return CompiledQuery(
        sql=select.sql(dialect="duckdb", pretty=True),
        columns=columns,
        metric_ref=metric_ref(metric, model=model),
        notes=notes,
    )
