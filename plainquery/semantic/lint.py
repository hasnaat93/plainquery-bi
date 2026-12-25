"""`plainquery lint`: metrics.yaml checks (AC3). OWNER: semantic-core order (wave 1), finished by the
tools-integration order in wave 2 (guard-backed checks need the guard from wave 1).

Implemented here (no guard needed):
  * unique metric ids; owner, grain, description, name present;
  * every listed dimension exists, is not internal, and is not a time word (`month`, `quarter`, ...);
  * default filter names exist; every SQL fragment parses in sqlglot (duckdb);
  * parameters: each `:name` is a known date parameter; template parameters are declared and used;
  * each dimension's declared `requires` matches the aliases its expression uses;
  * no fragment names a restricted column; the time zone literal matches `timezone`;
  * every metric compiles with every dimension, a filter and a time range, no placeholder survives,
    and the compiled SQL resolves against semantic/schema.yaml (tables and columns exist);
  * synonyms and ambiguity words do not collide;
  * every metric has a gold case, when evals/gold.yaml exists.

  * the compiled SQL of every metric (the template fragment with sample parameters included) passes
    the guard (plan AC3, see `_guard_backed_checks`).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Literal

import sqlglot
import yaml
from pydantic import BaseModel, ConfigDict
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.qualify import qualify

from plainquery import config
from plainquery.data.schema import schema_doc
from plainquery.errors import SemanticError
from plainquery.semantic.compiler import TIME_WORDS, compile_query, outer_aliases
from plainquery.semantic.contracts import FilterSpec, MetricQuery
from plainquery.semantic.loader import check_references, semantic
from plainquery.semantic.models import (
    BUILTIN_PARAMS,
    MetricDef,
    SemanticModel,
    metric_filter_objects,
)
from plainquery.semantic.resolver import build_index, pattern_regex, stems


class LintIssue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    severity: Literal["error", "warning"]
    code: str
    where: str  # e.g. "metric:pickup_rate"
    message: str


# Checks that did not run. Empty now that the guard exists.
GUARD_BACKED_CHECKS_NOT_RUN: tuple[str, ...] = ()


def skipped_checks(*, check_gold: bool = True) -> list[str]:
    """Descriptions of the checks that `lint` could not run, for the command to print."""
    skipped = list(GUARD_BACKED_CHECKS_NOT_RUN)
    if check_gold and not config.GOLD_YAML.exists():
        skipped.append("every metric has a gold case (evals/gold.yaml does not exist yet)")
    return skipped


def _guard_backed_checks(model: SemanticModel) -> list[LintIssue]:
    """Run the guard on the compiled sample queries of every metric. The template metric compiles
    its fragment with sample typed parameters, so it is covered by the same loop. One LintIssue per
    distinct rejection reason. (The full dimension matrix is `tests/semantic/test_compiler_matrix.py`.)
    """
    from plainquery.guard.check import check_sql

    issues: list[LintIssue] = []
    seen: set[tuple[str, str]] = set()
    for m in model.metrics:
        for q in _sample_queries(model, m):
            try:
                compiled = compile_query(q, model)
            except SemanticError:
                continue  # reported by _check_compiled
            result = check_sql(compiled.sql)
            for reason in result.reasons:
                key = (m.id, reason.code.value)
                if key not in seen:
                    seen.add(key)
                    issues.append(
                        _err(
                            "guard_rejects_compiled_sql",
                            f"metric:{m.id}",
                            f"{reason.code.value}: {reason.message[:120]}",
                        )
                    )
    return issues


def _err(code: str, where: str, message: str) -> LintIssue:
    return LintIssue(severity="error", code=code, where=where, message=message)


def _warn(code: str, where: str, message: str) -> LintIssue:
    return LintIssue(severity="warning", code=code, where=where, message=message)


# ---- fragments ----------------------------------------------------------------------------------


def _fragments(model: SemanticModel) -> list[tuple[str, str, str]]:
    """(where, kind, sql) for every SQL fragment in the file. kind: expr, predicate, from."""
    out: list[tuple[str, str, str]] = []
    for name, f in model.default_filters.items():
        out.append((f"default_filter:{name}", "predicate", f.predicate))
    for dim_id, d in model.dimensions.items():
        out.append((f"dimension:{dim_id}", "expr", d.expression))
    for base_id, b in model.bases.items():
        out.append((f"base:{base_id}", "from", b.from_sql))
        for alias, j in b.joins.items():
            out.append((f"base:{base_id}.{alias}", "from", f"{b.from_sql} {j}"))
    for m in model.metrics:
        w = f"metric:{m.id}"
        out.append((w, "expr", m.expression))
        if m.template is not None:
            out.append((w, "from", m.template.from_sql))
        for mf in m.filters:
            if not isinstance(mf, str):
                out.append((f"{w}.filter:{mf.name}", "predicate", mf.predicate))
    return out


def _parse(kind: str, sql: str) -> exp.Expr:
    if kind == "from":
        return sqlglot.parse_one(f"SELECT 1 FROM {sql}", read="duckdb")
    return sqlglot.parse_one(sql, read="duckdb")


def _check_fragments(model: SemanticModel) -> list[LintIssue]:
    issues: list[LintIssue] = []
    denied = schema_doc().denied_columns()
    for where, kind, sql in _fragments(model):
        try:
            tree = _parse(kind, sql)
        except SqlglotError as e:
            issues.append(_err("sql_parse_error", where, f"does not parse: {str(e)[:120]}"))
            continue
        for ident in tree.find_all(exp.Identifier):
            if ident.name.lower() in denied:
                issues.append(
                    _err("restricted_column", where, f"names the restricted column {ident.name!r}")
                )
        for lit in tree.find_all(exp.Literal):
            zone_like = lit.is_string and "/" in lit.name and "timezone" in sql.lower()
            if zone_like and lit.name != model.timezone:
                issues.append(
                    _err(
                        "timezone_mismatch",
                        where,
                        f"time zone {lit.name!r} differs from the model timezone "
                        f"{model.timezone!r}",
                    )
                )
    return issues


def _placeholders(sql: str, kind: str) -> set[str]:
    try:
        return {p.name for p in _parse(kind, sql).find_all(exp.Placeholder)}
    except SqlglotError:
        return set()  # reported as sql_parse_error


def _check_parameters(model: SemanticModel) -> list[LintIssue]:
    issues: list[LintIssue] = []
    for where, kind, sql in _fragments(model):
        if where.startswith("metric:") and kind == "from":
            continue  # template fragments are checked against their declared parameters below
        for name in sorted(_placeholders(sql, kind)):
            if name not in BUILTIN_PARAMS:
                issues.append(
                    _err(
                        "unknown_parameter",
                        where,
                        f":{name} is not a known parameter (known: {', '.join(BUILTIN_PARAMS)})",
                    )
                )
    for m in model.metrics:
        where = f"metric:{m.id}"
        if m.template is None:
            continue
        declared = [p.name for p in m.template.params]
        used = _placeholders(m.template.from_sql, "from") | _placeholders(m.expression, "expr")
        for name in sorted(used - set(declared)):
            issues.append(_err("undeclared_parameter", where, f":{name} is used but not declared"))
        for name in sorted(set(declared) - used):
            issues.append(_err("unused_parameter", where, f":{name} is declared but never used"))
        for name in declared:
            if name not in BUILTIN_PARAMS:
                issues.append(
                    _err("unknown_parameter", where, f"declared parameter {name!r} cannot be bound")
                )
    return issues


# ---- structure ----------------------------------------------------------------------------------


def _check_additive(m: MetricDef, where: str) -> list[LintIssue]:
    a = m.additive
    if a is True and m.unit != "count":
        return [_err("bad_additive", where, f"a {m.unit} cannot be additive over any rows")]
    if isinstance(a, list):
        known = {*m.dimensions, "time"}
        return [
            _err(
                "bad_additive",
                where,
                f"additive names {name!r}, which is not a dimension or 'time'",
            )
            for name in a
            if name not in known
        ]
    return []


def _check_structure(model: SemanticModel) -> list[LintIssue]:
    issues: list[LintIssue] = []
    seen: set[str] = set()
    for m in model.metrics:
        where = f"metric:{m.id}"
        if m.id in seen:
            issues.append(_err("duplicate_metric_id", where, "metric id is used twice"))
        seen.add(m.id)
        for field in ("name", "description", "owner", "grain"):
            if not getattr(m, field).strip():
                issues.append(_err("missing_field", where, f"{field} is empty"))
        if m.version < 1:
            issues.append(_err("bad_version", where, "version must be 1 or more"))
        if not m.caveats:
            issues.append(_warn("no_caveats", where, "no caveats listed"))
        try:
            names = [f.name for f in metric_filter_objects(model, m)]
        except KeyError:
            names = []  # reported as dangling_reference
        if len(set(names)) != len(names):
            issues.append(_err("duplicate_filter", where, "a filter is listed twice"))
        issues += _check_additive(m, where)
        for dim in m.dimensions:
            if dim in TIME_WORDS:
                issues.append(
                    _err(
                        "time_as_dimension",
                        where,
                        f"{dim!r} is a time word. Time is expressed with time_range.grain only.",
                    )
                )
    for dim_id, d in model.dimensions.items():
        where = f"dimension:{dim_id}"
        if dim_id in TIME_WORDS:
            issues.append(
                _err("time_as_dimension", where, f"{dim_id!r} must not be a dimension id")
            )
        if not d.label.strip():
            issues.append(_err("missing_field", where, "label is empty"))
        try:
            derived = outer_aliases(_parse("expr", d.expression))
        except SqlglotError:
            continue
        if derived != set(d.requires):
            issues.append(
                _err(
                    "requires_mismatch",
                    where,
                    f"requires {sorted(d.requires)} but the expression uses {sorted(derived)}",
                )
            )
    for problem in check_references(model):
        issues.append(_err("dangling_reference", "model", problem))
    return issues


def _check_words(model: SemanticModel) -> list[LintIssue]:
    issues: list[LintIssue] = []
    index = build_index(model)
    for key, entries in index.items():
        if len(entries) > 1:
            names = ", ".join(f"{e.kind}:{e.id}" for e in entries)
            issues.append(
                _err(
                    "synonym_collision", "model", f"{' '.join(key)!r} means more than one: {names}"
                )
            )
    terms: set[str] = set()
    for a in model.ambiguity:
        where = f"ambiguity:{a.term}"
        if a.term in terms:
            issues.append(_err("duplicate_ambiguity", where, "term is listed twice"))
        terms.add(a.term)
        ids = [o.metric_id for o in a.options]
        for i in ids:
            if i not in model.metric_ids():
                issues.append(_err("unknown_metric", where, f"option metric {i!r} does not exist"))
        if len(set(ids)) < 2:
            issues.append(_err("too_few_options", where, "needs at least two different metrics"))
        for pattern in (a.term, *a.aliases):
            try:
                pattern_regex(pattern)
            except ValueError as e:
                issues.append(_err("bad_pattern", where, str(e)))
            if "*" not in pattern and stems(pattern) in index:
                issues.append(
                    _err(
                        "ambiguity_shadowed",
                        where,
                        f"{pattern!r} is also a metric or dimension phrase, so it is never "
                        "reported as ambiguous",
                    )
                )
    return issues


# ---- compile smoke and schema -------------------------------------------------------------------


def _schema_mapping() -> dict[str, object]:
    return {
        t: {c: d.type for c, d in td.columns.items() if d.policy == "allow"}
        for t, td in schema_doc().tables.items()
    }


def _sample_queries(model: SemanticModel, m: MetricDef) -> list[MetricQuery]:
    rng = {"from": "2026-01-01", "to": "2026-04-01"}
    grain = "none" if m.time_mode == "snapshot" else "month"
    tr = {**rng, "grain": grain}
    queries = [MetricQuery.model_validate({"metric_id": m.id, "time_range": tr})]
    queries.append(MetricQuery(metric_id=m.id))
    for dim in m.dimensions:
        queries.append(MetricQuery.model_validate({"metric_id": m.id, "dimensions": [dim]}))
    if m.dimensions:
        filters = []
        for dim in m.dimensions[:5]:
            values = model.dimensions[dim].values
            filters.append(
                FilterSpec(dimension=dim, op="in", values=list(values[:2]) if values else ["x"])
            )
        queries.append(
            MetricQuery.model_validate(
                {
                    "metric_id": m.id,
                    "dimensions": m.dimensions[:3],
                    "filters": [f.model_dump() for f in filters],
                    "time_range": tr,
                    "order_by": [{"by": m.id, "direction": "desc"}],
                }
            )
        )
    return queries


def _check_compiled(model: SemanticModel) -> list[LintIssue]:
    issues: list[LintIssue] = []
    schema = _schema_mapping()
    reported: set[tuple[str, str, str]] = set()

    def add(issue: LintIssue) -> None:
        key = (issue.code, issue.where, issue.message)
        if key not in reported:
            reported.add(key)
            issues.append(issue)

    for m in model.metrics:
        where = f"metric:{m.id}"
        for q in _sample_queries(model, m):
            try:
                compiled = compile_query(q, model)
            except SemanticError as e:
                add(_err("compile_failed", where, e.message))
                continue
            try:
                tree = sqlglot.parse_one(compiled.sql, read="duckdb")
            except SqlglotError as e:
                add(_err("compiled_sql_parse_error", where, str(e)[:120]))
                continue
            if any(True for _ in tree.find_all(exp.Placeholder)):
                add(_err("unbound_parameter", where, "a :parameter survived compilation"))
            for table in tree.find_all(exp.Table):
                if table.name not in schema:
                    add(_err("unknown_table", where, f"table {table.name!r} is not in schema.yaml"))
            try:
                qualify(
                    tree.copy(),
                    schema=schema,
                    dialect="duckdb",
                    validate_qualify_columns=True,
                    expand_stars=True,
                )
            except SqlglotError as e:
                msg = str(e).splitlines()[0][:160]
                code = "unknown_table" if "table" in msg.lower() else "unknown_column"
                add(_err(code, where, f"not in schema.yaml: {msg}"))
    return issues


# ---- gold coverage ------------------------------------------------------------------------------


def _check_gold(model: SemanticModel) -> list[LintIssue]:
    if not config.GOLD_YAML.exists():
        return []
    raw = yaml.safe_load(config.GOLD_YAML.read_text(encoding="utf-8")) or {}
    covered: set[str] = set()
    for case in raw.get("cases", []):
        mq = case.get("metric_query") or {}
        if mq.get("metric_id"):
            covered.add(str(mq["metric_id"]))
        covered.update(str(i) for i in case.get("gold_metric_ids", []))
    return [
        _err("no_gold_case", f"metric:{m.id}", "no case in evals/gold.yaml uses this metric")
        for m in model.metrics
        if m.id not in covered
    ]


# ---- entry point --------------------------------------------------------------------------------

_Check = Callable[[SemanticModel], list[LintIssue]]


def lint(model: SemanticModel | None = None, *, check_gold: bool = True) -> list[LintIssue]:
    if model is None:
        try:
            model = semantic()
        except SemanticError as e:
            return [_err(e.code, "metrics.yaml", e.message)]
    checks: list[_Check] = [
        _check_structure,
        _check_fragments,
        _check_parameters,
        _check_words,
    ]
    issues: list[LintIssue] = []
    for check in checks:
        issues += check(model)
    # Compiling needs a sound model: skip it when the fragments above are already broken.
    if not any(i.severity == "error" for i in issues):
        issues += _check_compiled(model)
        issues += _guard_backed_checks(model)
    if check_gold:
        issues += _check_gold(model)
    return issues
