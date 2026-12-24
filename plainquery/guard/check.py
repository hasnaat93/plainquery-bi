"""The guard. OWNER: guard order (wave 1). Plan section 3.5 is the specification.

Contract (other orders import exactly this):
    check_sql(sql, profile=LIVE, policy=None) -> GuardResult

Never raises for bad SQL: every problem becomes a Reason. All reasons are collected.
`normalized_sql` is the sqlglot re-render (duckdb dialect, comments dropped, LIMIT applied)
and is the only text the engine executes.

Order of work (plan 3.5, with the staging the review asked for):
  1 input   2 parse   3 statement gate   4 canonical form (render, parse again; the tree that is
  checked is the tree of text DuckDB could run)   5 structure: node, function, table, name, join
  and size checks that need no schema   6 qualification with the schema (unknown, ambiguous and
  whole-row columns, ON that links both sides, star over restricted tables)   7 LIMIT rewrite
  and a parse-back check of the final text.
Step 6 only runs when step 5 found no structural problem, so one bad construct does not also
produce a pile of confusing column errors.
"""

from __future__ import annotations

import difflib
import logging
import re
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass, field

import sqlglot
import sqlglot.errors
import sqlglot.expressions as exp
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import Scope, traverse_scope

from plainquery import config
from plainquery.config import LIVE, Profile
from plainquery.guard.policy import (
    ALLOWED_JOIN_KINDS,
    ALLOWED_JOIN_SIDES,
    GuardPolicy,
    default_policy,
)
from plainquery.guard.reasons import GuardResult, Reason, ReasonCode
from plainquery.guard.rewrite import apply_limit, integer_literal, render, statement_hash

__all__ = ["check_sql", "render"]  # render is re-exported so tests can patch it

# sqlglot logs a warning when it falls back to a generic Command (EXPLAIN, PRAGMA ...). The
# guard rejects those anyway; the warning would only be noise in the server log.
logging.getLogger("sqlglot").setLevel(logging.ERROR)

_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_BARE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")
_QUOTED_NAME = re.compile(r"[\x20-\x7e]+")
_PATHLIKE = re.compile(r"[./\\:*?]")

_NON_BLOCKING = frozenset(
    {
        ReasonCode.RESTRICTED_COLUMN,
        ReasonCode.CARTESIAN_JOIN,
        ReasonCode.QUERY_TOO_COMPLEX,
    }
)

_STATEMENT_WORDS = {
    "Insert": "INSERT",
    "Update": "UPDATE",
    "Delete": "DELETE",
    "Create": "CREATE",
    "Drop": "DROP",
    "Alter": "ALTER",
    "Copy": "COPY",
    "Attach": "ATTACH",
    "Detach": "DETACH",
    "Pragma": "PRAGMA",
    "Set": "SET",
    "Use": "USE",
    "Describe": "DESCRIBE",
    "Show": "SHOW",
    "Summarize": "SUMMARIZE",
    "Pivot": "PIVOT",
    "Transaction": "BEGIN or COMMIT",
    "Commit": "COMMIT",
    "Rollback": "ROLLBACK",
    "Merge": "MERGE",
    "Install": "INSTALL",
    "Load": "LOAD",
    "Analyze": "ANALYZE",
}

_CONSTRUCT_WORDS = {
    "Columns": "COLUMNS(...) (selecting columns by pattern)",
    "Lambda": "lambda expressions",
    "Struct": "struct values",
    "Bracket": "indexing with [...]",
    "Dot": "field access on a value",
    "Array": "list values",
    "Pivot": "PIVOT",
    "Qualify": "QUALIFY",
    "Lateral": "LATERAL",
    "Into": "SELECT INTO",
    "Fetch": "FETCH FIRST",
    "TableSample": "TABLESAMPLE",
    "Values": "VALUES lists",
    "Placeholder": "query parameters",
    "Parameter": "query parameters",
    "PositionalColumn": "positional column references such as #1",
    "Collate": "COLLATE",
    "Any": "ANY(...)",
    "ByteString": "escape strings (E'...')",
    "HexString": "hex strings",
    "BitString": "bit strings",
    "Rollup": "ROLLUP",
    "Cube": "CUBE",
    "GroupingSets": "GROUPING SETS",
    "AtTimeZone": "AT TIME ZONE (use timezone('Europe/Dublin', timezone('UTC', x)) instead)",
    "Subscript": "indexing with [...]",
    "Command": "this statement",
    "Hint": "optimizer hints",
    "Lock": "locking clauses",
}

# Arguments that must be empty on each class (the class itself is allowed, these parts are not).
_FORBIDDEN_ARGS: dict[str, tuple[str, ...]] = {
    "Select": (
        "kind",
        "hint",
        "operation_modifiers",
        "exclude",
        "laterals",
        "connect",
        "pivots",
        "prewhere",
        "distribute",
        "sort",
        "cluster",
        "qualify",
        "locks",
        "sample",
        "settings",
        "format",
        "options",
        "for_",
    ),
    "Subquery": (
        "laterals",
        "joins",
        "connect",
        "pivots",
        "prewhere",
        "where",
        "group",
        "having",
        "qualify",
        "windows",
        "distribute",
        "sort",
        "cluster",
        "locks",
        "sample",
        "settings",
        "format",
        "options",
        "for_",
    ),
    "Table": (
        "laterals",
        "joins",
        "pivots",
        "hints",
        "system_time",
        "version",
        "format",
        "pattern",
        "ordinality",
        "when",
        "partition",
        "changes",
        "rows_from",
        "sample",
        "indexed",
    ),
    "Star": ("except_", "replace", "rename", "ilike"),
    "TableAlias": ("columns",),
    "Join": ("global_", "hint", "match_condition", "nearest", "directed", "expressions", "pivots"),
    "Cast": ("format",),
    "TryCast": ("format",),
    "With": ("search", "cycle", "udfs"),
    "CTE": ("scalar", "key_expressions"),
    "Group": ("grouping_sets", "cube", "rollup", "totals"),
}
for _cls in ("Union", "Intersect", "Except"):
    _FORBIDDEN_ARGS[_cls] = (
        "side",
        "kind",
        "on",
        "laterals",
        "joins",
        "connect",
        "pivots",
        "prewhere",
        "where",
        "group",
        "having",
        "qualify",
        "windows",
        "distribute",
        "sort",
        "cluster",
        "locks",
        "sample",
        "settings",
        "format",
        "options",
        "for_",
    )

_COMPARISONS = (
    exp.EQ,
    exp.NEQ,
    exp.LT,
    exp.LTE,
    exp.GT,
    exp.GTE,
    exp.NullSafeEQ,
    exp.NullSafeNEQ,
    exp.Between,
    exp.In,
)


def _clean(text: str, limit: int = 200) -> str:
    text = " ".join(_ANSI.sub("", text).split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _fragment(node: exp.Expr | None) -> str | None:
    if node is None:
        return None
    try:
        text = node.sql(dialect="duckdb", comments=False)
    except Exception:
        text = type(node).__name__
    return _clean(text, 80) or None


def _shown(name: str) -> str:
    """A name safe to show: non-ASCII characters are written as escapes."""
    return name.encode("ascii", "backslashreplace").decode("ascii")


def _folds(name: str) -> set[str]:
    return {name.lower(), name.casefold(), unicodedata.normalize("NFKC", name).casefold()}


@dataclass
class _Run:
    profile: Profile
    policy: GuardPolicy
    reasons: list[Reason] = field(default_factory=list)
    tables: list[str] = field(default_factory=list)
    columns: list[str] = field(default_factory=list)
    functions: list[str] = field(default_factory=list)
    normalized_sql: str | None = None
    limit_note: str | None = None
    _seen: set[tuple[str, str, str | None]] = field(default_factory=set)
    _denied_ids: set[int] = field(default_factory=set)
    _fallback: exp.Expr | None = None

    # -- bookkeeping --------------------------------------------------------------------------

    def add(
        self,
        code: ReasonCode | str,
        message: str,
        fragment: str | None = None,
        hint: str | None = None,
    ) -> None:
        code = ReasonCode(code)
        key = (code.value, message, fragment)
        if key in self._seen:
            return
        self._seen.add(key)
        self.reasons.append(Reason(code=code, message=message, fragment=fragment, hint=hint))

    def has(self, *codes: ReasonCode) -> bool:
        return any(r.code in codes for r in self.reasons)

    def _note(self, bucket: list[str], value: str) -> None:
        if value not in bucket:
            bucket.append(value)

    # -- the pipeline -------------------------------------------------------------------------

    def analyse(self, sql: object) -> None:
        tree = self._read(sql)
        if tree is None:
            if self._fallback is not None:
                self._explain_mismatch(self._fallback)
            return
        nodes = list(tree.walk())
        if len(nodes) > config.MAX_NODES:
            self.add(
                ReasonCode.QUERY_TOO_COMPLEX,
                f"The query has {len(nodes)} parts. The limit is {config.MAX_NODES}. "
                "Split it into a smaller question.",
            )
            return
        self._structure(tree, nodes)
        if all(r.code in _NON_BLOCKING for r in self.reasons):
            self._columns(tree)
        if self.reasons:
            return
        self._finish(tree)

    # -- steps 1 to 4 -------------------------------------------------------------------------

    def _read(self, sql: object) -> exp.Expr | None:
        if not isinstance(sql, str):
            self.add(ReasonCode.INVALID_INPUT, "The query must be text.")
            return None
        if _CONTROL.search(sql):
            self.add(
                ReasonCode.INVALID_INPUT,
                "The query contains a control character (such as a NUL byte). "
                "Remove it and run the query again.",
            )
        if len(sql) > config.MAX_SQL_CHARS:
            self.add(
                ReasonCode.TOO_LONG,
                f"The query is {len(sql)} characters long. The limit is {config.MAX_SQL_CHARS}.",
                hint="Shorten the query or split the question.",
            )
        if self.reasons:
            return None
        if not sql.strip():
            self.add(ReasonCode.EMPTY_QUERY, "The query is empty. Type a SELECT query to run.")
            return None

        try:
            parsed = sqlglot.parse(sql, read="duckdb")
        except sqlglot.errors.SqlglotError as exc:
            self.add(ReasonCode.PARSE_ERROR, self._parse_message(exc))
            return None
        except RecursionError:
            self.add(ReasonCode.PARSE_ERROR, "The query is nested too deeply to read.")
            return None
        roots = [p for p in parsed if p is not None and not isinstance(p, exp.Semicolon)]
        if not roots:
            self.add(ReasonCode.EMPTY_QUERY, "The query is empty. Type a SELECT query to run.")
            return None
        if len(roots) > 1:
            self.add(
                ReasonCode.MULTIPLE_STATEMENTS,
                f"The text holds {len(roots)} statements. Only one statement can run at a time.",
                hint="Remove the semicolon and everything after it.",
            )
            return None
        root = self._unwrap(roots[0])
        if not isinstance(root, (exp.Select, exp.SetOperation)):
            word = self._statement_word(root)
            self.add(
                ReasonCode.STATEMENT_NOT_ALLOWED,
                f"{word} {'are' if word.endswith('statements') else 'is'} not allowed. "
                "This tool runs a single SELECT query and nothing else.",
                _fragment(root),
            )
            return None

        # Canonical form: render, parse again. Everything below checks the tree of the text
        # that DuckDB could be given, not the tree of whatever the person typed.
        try:
            canonical = sqlglot.parse(render(root), read="duckdb")
        except (sqlglot.errors.SqlglotError, RecursionError):
            canonical = []
        again = [p for p in canonical if p is not None and not isinstance(p, exp.Semicolon)]
        tree = self._unwrap(again[0]) if len(again) == 1 else None
        if not isinstance(tree, (exp.Select, exp.SetOperation)):
            self._fallback = root
            return None
        return tree

    def _explain_mismatch(self, root: exp.Expr) -> None:
        """The text did not survive render and re-parse. Say why if the original tree shows it."""
        nodes = list(root.walk())
        if len(nodes) <= config.MAX_NODES:
            self._structure(root, nodes)
        if not self.reasons:
            self.add(
                ReasonCode.RENDER_MISMATCH,
                "This query could not be rewritten safely, so it was not run.",
            )

    @staticmethod
    def _parse_message(exc: sqlglot.errors.SqlglotError) -> str:
        detail = ""
        errors = getattr(exc, "errors", None)
        if errors and isinstance(errors[0], dict):
            first = errors[0]
            detail = str(first.get("description", ""))
            if first.get("line"):
                detail += f" (line {first['line']}, column {first.get('col')})"
        if not detail:
            detail = str(exc)
        return "The query could not be read as SQL: " + _clean(detail, 160)

    @staticmethod
    def _unwrap(node: exp.Expr) -> exp.Expr:
        while isinstance(node, exp.Subquery) and all(
            not v for k, v in node.args.items() if k != "this"
        ):
            node = node.this
        return node

    @staticmethod
    def _statement_word(root: exp.Expr) -> str:
        if isinstance(root, exp.Command):
            text = str(root.this).split()
            return (text[0].upper() if text else "This statement") + " statements"
        if isinstance(root, exp.Subquery):
            return "A parenthesised query with ORDER BY or LIMIT after the brackets"
        name = type(root).__name__
        return _STATEMENT_WORDS.get(name, name.upper()) + " statements"

    # -- step 5: structure --------------------------------------------------------------------

    def _structure(self, tree: exp.Expr, nodes: list[exp.Expr]) -> None:
        policy = self.policy
        joins: list[exp.Join] = []
        tables: list[exp.Table] = []
        selects: list[exp.Select] = []
        for node in nodes:
            cls = type(node).__name__
            if isinstance(node, exp.Anonymous):
                self._anonymous_function(node)
                continue
            if cls in policy.allowed_node_classes:
                if cls in policy.function_class_names:
                    self._note(self.functions, policy.function_class_names[cls])
                self._allowed_node(node, cls)
                if isinstance(node, exp.Join):
                    joins.append(node)
                elif isinstance(node, exp.Table):
                    if not self._under_denied(node):
                        tables.append(node)
                elif isinstance(node, exp.Select):
                    selects.append(node)
                continue
            self._denied_node(node, cls)

        self._check_tables(tables)
        self._check_joins(joins)
        self._check_size(selects, joins)
        self._check_stars(nodes)

    def _under_denied(self, node: exp.Expr) -> bool:
        return any(id(a) in self._denied_ids for a in _ancestors(node))

    def _denied_node(self, node: exp.Expr, cls: str) -> None:
        policy = self.policy
        if isinstance(node, exp.Func):
            self._denied_ids.add(id(node))
        if cls in policy.denied_class_names:
            self._function_problem(
                policy.denied_class_names[cls], policy.denied_class_reasons[cls], node
            )
        elif isinstance(node, exp.Func) and cls not in _CONSTRUCT_WORDS:
            name = node.sql_name().lower()
            self._function_problem(name, self._deny_code(name), node)
        else:
            if self._under_denied(node):
                return  # already reported through the parent construct
            self._denied_ids.add(id(node))
            what = _CONSTRUCT_WORDS.get(cls, f"{cls} expressions")
            self.add(
                ReasonCode.CONSTRUCT_NOT_ALLOWED,
                f"{what[0].upper() + what[1:]} cannot be used in this query.",
                _fragment(node),
                hint="Use plain SELECT, JOIN, WHERE, GROUP BY, ORDER BY and the allowed functions.",
            )

    def _deny_code(self, name: str) -> str | None:
        policy = self.policy
        if name in policy.function_deny_reasons:
            return policy.function_deny_reasons[name]
        for prefix, code in policy.function_deny_prefixes.items():
            if name.startswith(prefix):
                return code
        return None

    def _anonymous_function(self, node: exp.Anonymous) -> None:
        name = str(node.name).lower()
        code = self._deny_code(name)
        if code is None and name in self.policy.allowed_functions:
            self._note(self.functions, name)
            return
        self._denied_ids.add(id(node))
        self._function_problem(name, code, node)

    def _function_problem(self, name: str, code: str | None, node: exp.Expr) -> None:
        shown = _shown(name)
        frag = _fragment(node)
        if code == ReasonCode.FILE_OR_SYSTEM_FUNCTION.value:
            self.add(
                ReasonCode.FILE_OR_SYSTEM_FUNCTION,
                f"{shown}() reads files or system settings. It is not available here. "
                "Query the Larkbox tables only.",
                frag,
            )
        elif code == ReasonCode.RESOURCE_FUNCTION.value:
            self.add(
                ReasonCode.RESOURCE_FUNCTION,
                f"{shown}() can build very large results. It is not available here.",
                frag,
            )
        elif code == ReasonCode.NONDETERMINISTIC_TIME.value:
            as_of = config.AS_OF.isoformat()
            self.add(
                ReasonCode.NONDETERMINISTIC_TIME,
                f"{shown} depends on the clock. Questions are answered as of {as_of}. "
                f"Use the as-of date {as_of} as a literal instead.",
                frag,
                hint=f"For example DATE '{as_of}'.",
            )
        else:
            allowed = ", ".join(sorted(set(self.policy.function_class_names.values())))
            self.add(
                ReasonCode.FUNCTION_NOT_ALLOWED,
                f"{shown}() is not on the list of allowed functions.",
                frag,
                hint=f"Allowed functions: {allowed}, date_part, timezone.",
            )

    # Per-class checks for allowed classes.
    def _allowed_node(self, node: exp.Expr, cls: str) -> None:
        for key in _FORBIDDEN_ARGS.get(cls, ()):
            if node.args.get(key):
                self.add(
                    ReasonCode.CONSTRUCT_NOT_ALLOWED,
                    f"{cls}.{key} cannot be used in this query.",
                    _fragment(node),
                    hint="Use plain SELECT, JOIN, WHERE, GROUP BY, ORDER BY and the allowed "
                    "functions.",
                )
        checker = _CLASS_CHECKS.get(cls)
        if checker is not None:
            checker(self, node)

    def _check_identifier(self, node: exp.Expr) -> None:
        assert isinstance(node, exp.Identifier)
        name = node.name
        if self._folds_to_denied(name):
            self._restricted(name)
        quoted = bool(node.args.get("quoted"))
        pattern = _QUOTED_NAME if quoted else _BARE_NAME
        if not pattern.fullmatch(name):
            self.add(
                ReasonCode.INVALID_IDENTIFIER,
                f"The name {_shown(name)!r} has characters other than plain ASCII letters, "
                "digits and underscore, so it cannot be matched to a real column or table.",
                _shown(name),
                hint="Retype the name with ordinary letters.",
            )

    def _folds_to_denied(self, name: str) -> str | None:
        denied = self.policy.denied_columns
        return next((f for f in _folds(name) if f in denied), None)

    def _denied_doc_text(self, column: str) -> str:
        for td in self.policy.schema.tables.values():
            for cname, cdoc in td.columns.items():
                if cname.lower() == column and cdoc.policy == "deny":
                    if cdoc.pii == "pseudonymous":
                        return "It is a pseudonymous id and is never exposed."
                    return "It is marked restricted in the schema and is never exposed."
        return "It is restricted and is never exposed."

    def _restricted(self, written: str) -> None:
        key = self._folds_to_denied(written) or written.lower()
        self.add(
            ReasonCode.RESTRICTED_COLUMN,
            f"{_shown(written)} is restricted. {self._denied_doc_text(key)} "
            "Select the columns you need by name.",
            _shown(written),
            hint="List columns explicitly.",
        )

    def _check_column(self, node: exp.Expr) -> None:
        assert isinstance(node, exp.Column)
        if len(node.parts) > 2:
            self.add(
                ReasonCode.CONSTRUCT_NOT_ALLOWED,
                "A column reference with more than two parts (a.b.c) is not allowed. "
                "Write table.column.",
                _fragment(node),
            )
        if not isinstance(node.this, (exp.Identifier, exp.Star)):
            self.add(
                ReasonCode.CONSTRUCT_NOT_ALLOWED,
                "This column reference is not allowed.",
                _fragment(node),
            )

    def _check_star(self, node: exp.Expr) -> None:
        parent = node.parent
        if isinstance(parent, exp.Column):
            parent = parent.parent
            ok = isinstance(parent, exp.Select)
        else:
            ok = isinstance(parent, (exp.Select, exp.Count))
        if not ok:
            self.add(
                ReasonCode.CONSTRUCT_NOT_ALLOWED,
                "* is only allowed as a whole select list or inside count(*).",
                _fragment(parent or node),
                hint="Name the columns you need.",
            )

    def _check_with(self, node: exp.Expr) -> None:
        if node.args.get("recursive"):
            self.add(
                ReasonCode.RECURSIVE_CTE_NOT_ALLOWED,
                "WITH RECURSIVE is not allowed. It can run without end.",
                "WITH RECURSIVE",
                hint="Use a plain WITH (common table expression) instead.",
            )

    def _check_datatype(self, node: exp.Expr) -> None:
        assert isinstance(node, exp.DataType)
        type_name = node.this.name if isinstance(node.this, exp.DataType.Type) else str(node.this)
        nested = node.args.get("nested") or any(
            not isinstance(e, exp.DataTypeParam) for e in node.expressions
        )
        if type_name not in self.policy.allowed_types or nested:
            self.add(
                ReasonCode.CONSTRUCT_NOT_ALLOWED,
                f"The type {_shown(type_name)} is not allowed in a cast.",
                _fragment(node),
                hint="Cast to a number, text, date, timestamp or boolean type.",
            )

    def _check_var(self, node: exp.Expr) -> None:
        if node.name.upper() not in self.policy.allowed_vars:
            self.add(
                ReasonCode.CONSTRUCT_NOT_ALLOWED,
                f"{_shown(node.name)} is not allowed here.",
                _fragment(node),
            )

    def _check_limit(self, node: exp.Expr) -> None:
        if integer_literal(node.args.get("expression")) is None or node.args.get("limit_options"):
            self.add(
                ReasonCode.CONSTRUCT_NOT_ALLOWED,
                "LIMIT must be a plain whole number.",
                _fragment(node),
                hint="For example LIMIT 10.",
            )
        if node.args.get("expressions"):
            self.add(ReasonCode.CONSTRUCT_NOT_ALLOWED, "LIMIT BY is not allowed.")

    def _check_offset(self, node: exp.Expr) -> None:
        if integer_literal(node.args.get("expression")) is None or node.args.get("expressions"):
            self.add(
                ReasonCode.CONSTRUCT_NOT_ALLOWED,
                "OFFSET must be a plain whole number.",
                _fragment(node),
            )

    # -- tables -------------------------------------------------------------------------------

    def _check_tables(self, tables: list[exp.Table]) -> None:
        policy = self.policy
        for table in tables:
            this = table.this
            if not isinstance(this, exp.Identifier):
                self.add(
                    ReasonCode.TABLE_FUNCTION_NOT_ALLOWED,
                    "Table functions are not allowed. Read from the Larkbox tables: "
                    f"{policy.available_tables_text}.",
                    _fragment(table),
                )
                continue
            name = this.name.lower()
            catalog = table.args.get("catalog")
            db = table.args.get("db")
            if catalog:
                self.add(
                    ReasonCode.TABLE_NOT_ALLOWED,
                    f"{_shown(table.name)} cannot be read through another database. "
                    f"Available tables: {policy.available_tables_text}.",
                    _fragment(table),
                )
                continue
            if db and db.name.lower() != "main":
                self.add(
                    ReasonCode.TABLE_NOT_ALLOWED,
                    f"{_shown(db.name)}.{_shown(table.name)} is not a table you can query. "
                    f"Available tables: {policy.available_tables_text}.",
                    _fragment(table),
                )
                continue
            if not db and self._is_cte_reference(table, name):
                continue
            if name in policy.allowed_tables:
                self._note(self.tables, name)
            elif _PATHLIKE.search(name):
                self.add(
                    ReasonCode.TABLE_FUNCTION_NOT_ALLOWED,
                    f"Files cannot be read as tables ({_shown(this.name)!r}). "
                    f"Read from the Larkbox tables: {policy.available_tables_text}.",
                    _fragment(table),
                )
            else:
                self.add(
                    ReasonCode.TABLE_NOT_ALLOWED,
                    f"{_shown(table.name)} is not a table you can query. "
                    f"Available tables: {policy.available_tables_text}.",
                    _fragment(table),
                )

    @staticmethod
    def _is_cte_reference(table: exp.Table, name: str) -> bool:
        """True when `name` is a CTE that is visible at this point (non-recursive scoping)."""
        prev: exp.Expr = table
        cur = table.parent
        while cur is not None:
            if isinstance(cur, exp.With):
                siblings = cur.expressions
                index = next((i for i, c in enumerate(siblings) if c is prev), len(siblings))
                if cur.args.get("recursive"):
                    index += 1  # a recursive CTE sees itself (it is rejected elsewhere)
                if any(c.alias.lower() == name for c in siblings[:index]):
                    return True
            else:
                with_ = cur.args.get("with_")
                if (
                    isinstance(with_, exp.With)
                    and with_ is not prev
                    and any(c.alias.lower() == name for c in with_.expressions)
                ):
                    return True
            prev, cur = cur, cur.parent
        return False

    # -- joins and size -----------------------------------------------------------------------

    def _check_joins(self, joins: list[exp.Join]) -> None:
        for join in joins:
            kind = join.kind.upper()
            side = join.side.upper()
            method = join.method.upper()
            has_condition = bool(join.args.get("on")) or bool(join.args.get("using"))
            frag = _fragment(join)
            if method == "NATURAL" or kind == "CROSS" or (not method and not has_condition):
                what = "NATURAL JOIN" if method == "NATURAL" else "A join without an ON condition"
                self.add(
                    ReasonCode.CARTESIAN_JOIN,
                    f"{what} (including a comma join or CROSS JOIN) multiplies rows. "
                    "Write JOIN ... ON with a condition that links both tables.",
                    frag,
                )
            elif method or kind not in ALLOWED_JOIN_KINDS or side not in ALLOWED_JOIN_SIDES:
                label = " ".join(p for p in (method, side, kind) if p) + " JOIN"
                self.add(
                    ReasonCode.CONSTRUCT_NOT_ALLOWED,
                    f"{label} is not allowed. Use JOIN, LEFT JOIN, RIGHT JOIN or FULL JOIN "
                    "with ON.",
                    frag,
                )

    def _check_size(self, selects: list[exp.Select], joins: list[exp.Join]) -> None:
        counts: dict[int, int] = {}
        for join in joins:
            owner = join.find_ancestor(exp.Select)
            key = id(owner)
            counts[key] = counts.get(key, 0) + 1
        if counts and max(counts.values()) > config.MAX_JOINS:
            self.add(
                ReasonCode.QUERY_TOO_COMPLEX,
                f"A single SELECT has {max(counts.values())} joins. The limit is "
                f"{config.MAX_JOINS}.",
                hint="Join fewer tables or split the question.",
            )
        deepest = 0
        for select in selects:
            depth = 0
            cur = select.parent
            while cur is not None:
                if isinstance(cur, exp.Select):
                    depth += 1
                cur = cur.parent
            deepest = max(deepest, depth)
        if deepest > config.MAX_SUBQUERY_DEPTH:
            self.add(
                ReasonCode.QUERY_TOO_COMPLEX,
                f"Subqueries are nested {deepest} levels deep. The limit is "
                f"{config.MAX_SUBQUERY_DEPTH}.",
                hint="Use WITH (common table expressions) to flatten the query.",
            )

    # -- stars over restricted tables ---------------------------------------------------------

    def _check_stars(self, nodes: list[exp.Expr]) -> None:
        denied_tables = self.policy.tables_with_denied
        if not denied_tables:
            return
        for node in nodes:
            if not isinstance(node, exp.Star) or isinstance(node.parent, exp.Count):
                continue
            qualifier = ""
            if isinstance(node.parent, exp.Column):
                qualifier = node.parent.table.lower()
            owner = node.find_ancestor(exp.Select)
            if owner is None:
                continue
            for source in self._sources(owner):
                alias = source.alias_or_name.lower()
                if qualifier and alias != qualifier:
                    continue
                base = source.name.lower()
                is_base_table = isinstance(source.this, exp.Identifier) and (
                    bool(source.args.get("db")) or not self._is_cte_reference(source, base)
                )
                if is_base_table and base in denied_tables:
                    self._restricted_star(base)

    @staticmethod
    def _sources(select: exp.Select) -> list[exp.Table]:
        found: list[exp.Table] = []
        from_ = select.args.get("from_")
        if isinstance(from_, exp.From) and isinstance(from_.this, exp.Table):
            found.append(from_.this)
        for join in select.args.get("joins") or []:
            if isinstance(join.this, exp.Table):
                found.append(join.this)
        return found

    def _restricted_star(self, table: str) -> None:
        columns = sorted(
            cname
            for tname, td in self.policy.schema.tables.items()
            if tname.lower() == table
            for cname, cdoc in td.columns.items()
            if cdoc.policy == "deny"
        )
        names = ", ".join(columns)
        texts = {self._denied_doc_text(c.lower()) for c in columns}
        why = texts.pop() if len(texts) == 1 else "They are never exposed."
        self.add(
            ReasonCode.RESTRICTED_COLUMN,
            f"Selecting every column of {table} would include {names}, which is restricted. "
            f"{why} Select the columns you need by name.",
            f"* over {table}",
            hint="List columns explicitly.",
        )

    # -- step 6: columns that need the schema -------------------------------------------------

    def _columns(self, tree: exp.Expr) -> None:
        qualified = self._qualify(tree)
        if qualified is None:
            return
        self._whole_row_values(qualified)
        self._restricted_after_expansion(qualified)
        self._join_conditions(qualified)
        self._collect_columns(qualified)

    def _qualify(self, tree: exp.Expr) -> exp.Expr | None:
        schema = self.policy.mapping_schema
        try:
            return qualify(
                tree.copy(),
                schema=schema,
                dialect="duckdb",
                validate_qualify_columns=True,
                expand_stars=True,
            )
        except sqlglot.errors.OptimizeError as exc:
            self._unresolved(tree, str(exc))
        except (sqlglot.errors.SqlglotError, RecursionError, KeyError, AttributeError) as exc:
            self.add(
                ReasonCode.CONSTRUCT_NOT_ALLOWED,
                "This query could not be analysed, so it was not run. " + _clean(str(exc), 100),
            )
        return None

    def _unresolved(self, tree: exp.Expr, message: str) -> None:
        """Explain a qualification failure, listing every unresolved column if we can."""
        found = False
        try:
            loose = qualify(
                tree.copy(),
                schema=self.policy.mapping_schema,
                dialect="duckdb",
                validate_qualify_columns=False,
                expand_stars=True,
            )
            found = self._whole_row_values(loose)
            names = self._source_names(loose)
            for scope in traverse_scope(loose):
                for column in scope.columns:
                    if column.table or isinstance(column.this, exp.Star):
                        continue
                    if column.name.lower() in names or self._is_output_alias_ref(column):
                        continue
                    self._unknown_or_ambiguous(scope, column)
                    found = True
        except (sqlglot.errors.SqlglotError, RecursionError, KeyError, AttributeError):
            pass  # fall through to the generic message below
        if not found:
            self.add(
                ReasonCode.UNKNOWN_COLUMN,
                "A column or table name in this query could not be matched: "
                + _clean(message, 120),
            )

    def _unknown_or_ambiguous(self, scope: Scope, column: exp.Column) -> None:
        name = column.name.lower()
        owners: list[str] = []
        known: set[str] = set()
        for alias, source in scope.sources.items():
            if isinstance(source, exp.Table):
                cols = self.policy.table_columns.get(source.name.lower(), frozenset())
            elif isinstance(source, Scope) and isinstance(source.expression, exp.Query):
                cols = frozenset(n.lower() for n in source.expression.named_selects)
            else:
                cols = frozenset()
            known |= cols
            if name in cols:
                owners.append(alias)
        if len(owners) > 1:
            self.add(
                ReasonCode.AMBIGUOUS_COLUMN,
                f"Column {_shown(column.name)} exists in more than one table here "
                f"({', '.join(sorted(owners))}). Write it as table.column.",
                _fragment(column),
            )
        else:
            close = difflib.get_close_matches(name, sorted(known), n=1)
            self.add(
                ReasonCode.UNKNOWN_COLUMN,
                f"Column {_shown(column.name)} does not exist in the tables used here.",
                _fragment(column),
                hint=f"Did you mean {close[0]}?" if close else "Check the column name.",
            )

    @staticmethod
    def _source_names(tree: exp.Expr) -> set[str]:
        names: set[str] = set()
        for node in tree.walk():
            if isinstance(node, exp.Table):
                names.add(node.alias_or_name.lower())
                names.add(node.name.lower())
            elif isinstance(node, (exp.Subquery, exp.CTE)) and node.alias:
                names.add(node.alias.lower())
        names.discard("")
        return names

    @staticmethod
    def _is_output_alias_ref(column: exp.Column) -> bool:
        """ORDER BY may name a select-list alias; that is not a whole-row reference.

        DuckDB reads a bare name in ORDER BY as the alias, but inside any larger expression
        (lower(p), p + 1) it reads the name as the table. So only a bare name is exempt.
        """
        node: exp.Expr = column
        parent = node.parent
        while isinstance(parent, exp.Paren):
            node, parent = parent, parent.parent
        if not isinstance(parent, exp.Ordered) or not isinstance(parent.parent, exp.Order):
            return False
        owner = parent.parent.parent
        if isinstance(owner, exp.Select):
            aliases = {e.alias.lower() for e in owner.expressions if isinstance(e, exp.Alias)}
        elif isinstance(owner, exp.SetOperation):
            aliases = {n.lower() for n in owner.named_selects}
        else:
            return False
        return column.name.lower() in aliases

    def _whole_row_reason(self, name: str) -> None:
        self.add(
            ReasonCode.TABLE_AS_VALUE,
            f"{_shown(name)} is a table or alias, not a column. "
            "Select columns by name, not a whole table row.",
            _shown(name),
            hint="Write alias.column for each column you need.",
        )

    def _whole_row_values(self, qualified: exp.Expr) -> bool:
        """Flag every whole-row value. Returns True when at least one was found.

        sqlglot's qualifier does not reject `SELECT p FROM parcels p`. It does rewrite such a
        reference to a `TableColumn` node, which is the main signal here. The second scan covers
        the places it leaves a plain unqualified Column (ORDER BY p, for example).
        """
        found = False
        for node in qualified.find_all(exp.TableColumn):
            self._whole_row_reason(node.name)
            found = True
        names = self._source_names(qualified)
        for column in qualified.find_all(exp.Column):
            if column.table or isinstance(column.this, exp.Star):
                continue
            if column.name.lower() in names and not self._is_output_alias_ref(column):
                self._whole_row_reason(column.name)
                found = True
        return found

    def _restricted_after_expansion(self, qualified: exp.Expr) -> None:
        """Safety net: after star expansion no column may carry a restricted name."""
        for column in qualified.find_all(exp.Column):
            if self._folds_to_denied(column.name) and not self.has(ReasonCode.RESTRICTED_COLUMN):
                self._restricted(column.name)

    def _join_conditions(self, qualified: exp.Expr) -> None:
        for join in qualified.find_all(exp.Join):
            on = join.args.get("on")
            if on is None:
                continue
            select = join.find_ancestor(exp.Select)
            if select is None:
                continue
            right = join.this.alias_or_name.lower()
            left: set[str] = set()
            from_ = select.args.get("from_")
            if isinstance(from_, exp.From):
                left.add(from_.this.alias_or_name.lower())
            for earlier in select.args.get("joins") or []:
                if earlier is join:
                    break
                left.add(earlier.this.alias_or_name.lower())
            if not _links_both_sides(on, left, right):
                self.add(
                    ReasonCode.CARTESIAN_JOIN,
                    "The ON condition must compare a column of each table being joined. "
                    "ON TRUE or ON 1 = 1 would multiply rows.",
                    _fragment(join),
                    hint="For example ON a.site_id = b.site_id.",
                )

    def _collect_columns(self, qualified: exp.Expr) -> None:
        try:
            scopes = traverse_scope(qualified)
        except (sqlglot.errors.SqlglotError, RecursionError, KeyError, AttributeError):
            return
        for scope in scopes:
            for column in [*scope.columns, *scope.external_columns]:
                source = scope.sources.get(column.table)
                if isinstance(source, exp.Table):
                    self._note(self.columns, f"{source.name.lower()}.{column.name.lower()}")

    # -- step 7 -------------------------------------------------------------------------------

    def _finish(self, tree: exp.Expr) -> None:
        limited, note = apply_limit(tree, self.profile)
        try:
            text = render(limited)
            back = sqlglot.parse(text, read="duckdb")
        except (sqlglot.errors.SqlglotError, RecursionError):
            text, back = "", []
        roots = [p for p in back if p is not None and not isinstance(p, exp.Semicolon)]
        if len(roots) != 1 or roots[0] != limited:
            self.add(
                ReasonCode.RENDER_MISMATCH,
                "This query could not be rewritten safely, so it was not run.",
            )
            return
        self.normalized_sql = text
        self.limit_note = note


def _ancestors(node: exp.Expr) -> Iterator[exp.Expr]:
    cur = node.parent
    while cur is not None:
        yield cur
        cur = cur.parent


def _links_both_sides(on: exp.Expr, left: set[str], right: str) -> bool:
    if isinstance(on, exp.Paren):
        return _links_both_sides(on.this, left, right)
    if isinstance(on, exp.And):
        return _links_both_sides(on.this, left, right) or _links_both_sides(
            on.expression, left, right
        )
    if isinstance(on, exp.Or):
        return _links_both_sides(on.this, left, right) and _links_both_sides(
            on.expression, left, right
        )
    if isinstance(on, exp.Not):
        return _links_both_sides(on.this, left, right)
    if isinstance(on, _COMPARISONS):
        tables = {c.table.lower() for c in on.find_all(exp.Column) if c.table}
        return right in tables and bool(tables & left)
    return False


_CLASS_CHECKS = {
    "Identifier": _Run._check_identifier,
    "Column": _Run._check_column,
    "Star": _Run._check_star,
    "With": _Run._check_with,
    "DataType": _Run._check_datatype,
    "Var": _Run._check_var,
    "Limit": _Run._check_limit,
    "Offset": _Run._check_offset,
}


def check_sql(sql: str, profile: Profile = LIVE, policy: GuardPolicy | None = None) -> GuardResult:
    """Check one SQL text. Never raises: every problem is a Reason in the result."""
    run = _Run(profile=profile, policy=policy or default_policy())
    try:
        run.analyse(sql)
    except Exception:
        # Fail closed. Any bug or odd input ends here as a rejection, never as an exception.
        run.normalized_sql = None
        run.add(
            ReasonCode.CONSTRUCT_NOT_ALLOWED,
            "This query could not be analysed safely, so it was not run.",
        )
    ok = not run.reasons and run.normalized_sql is not None
    normalized = run.normalized_sql if ok else None
    return GuardResult(
        ok=ok,
        reasons=run.reasons,
        normalized_sql=normalized,
        tables=sorted(run.tables),
        columns=sorted(run.columns),
        functions=sorted(run.functions),
        limit_note=run.limit_note if ok else None,
        statement_hash=statement_hash(normalized) if normalized else None,
    )
