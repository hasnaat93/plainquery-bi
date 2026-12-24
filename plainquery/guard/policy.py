"""Allow-lists for the guard. OWNER: guard order (wave 1).

Contract: `default_policy()` builds a `GuardPolicy` from semantic/schema.yaml (via
plainquery.data.schema) plus the node and function lists of plan 3.5. Tests pass a custom
policy or schema to check_sql, so nothing here may read global state other than schema_doc().

Everything is default-deny. A sqlglot node class is allowed only if it is named in
ALLOWED_NODE_CLASSES. A function is allowed only if its typed class is in FUNCTION_CLASS_NAMES
or, for functions sqlglot leaves as `Anonymous`, its lower-cased name is in ANONYMOUS_FUNCTIONS.
To allow something new, add a corpus entry and a test first.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import cached_property, lru_cache

from sqlglot.schema import MappingSchema

from plainquery.data.schema import SchemaDoc, schema_doc
from plainquery.guard.reasons import ReasonCode

# --- node classes ----------------------------------------------------------------------------


def _words(text: str) -> list[str]:
    return text.split()


# Structure of a query: statements, clauses, sources, names and literals.
_STRUCTURE = _words(
    "Select Union Intersect Except Subquery With CTE Table TableAlias Column Identifier Join "
    "From Where Group Having Order Ordered Limit Offset Window WindowSpec Alias Star Literal "
    "Null Boolean Paren Tuple Distinct Filter Var DataType DataTypeParam Interval "
    "Cast TryCast Case If Extract"
)

# Operators and predicates.
_OPERATORS = _words(
    "And Or Not In Between Like ILike Escape Is Exists EQ NEQ LT LTE GT GTE NullSafeEQ "
    "NullSafeNEQ Add Sub Mul Div IntDiv Mod Neg DPipe"
)

# Function classes that sqlglot types for the allowed functions, with the DuckDB name shown to
# people. Every class here is allowed; nothing else that is a function is.
FUNCTION_CLASS_NAMES: dict[str, str] = {
    "Count": "count",
    "Sum": "sum",
    "Avg": "avg",
    "Min": "min",
    "Max": "max",
    "Median": "median",
    "PercentileCont": "quantile_cont",
    "PercentileDisc": "quantile_disc",
    "ArgMax": "arg_max",
    "ArgMin": "arg_min",
    "GroupConcat": "string_agg",
    "Round": "round",
    "Floor": "floor",
    "Ceil": "ceil",
    "Abs": "abs",
    "Coalesce": "coalesce",
    "Nullif": "nullif",
    "Greatest": "greatest",
    "Least": "least",
    "TimestampTrunc": "date_trunc",
    "DateTrunc": "date_trunc",  # sqlglot picks this class when the argument is cast to DATE
    "DateDiff": "date_diff",
    "TimeToUnix": "epoch",
    "DateFromParts": "make_date",
    "TimeToStr": "strftime",
    "Lower": "lower",
    "Upper": "upper",
    "Length": "length",
    "Concat": "concat",
    "Substring": "substr",
    "Trim": "trim",
    "RowNumber": "row_number",
    "Rank": "rank",
    "DenseRank": "dense_rank",
    "Lag": "lag",
    "Lead": "lead",
    "Ntile": "ntile",
}

# Functions sqlglot does not type (or may leave as Anonymous). Lower-cased.
ANONYMOUS_FUNCTIONS: frozenset[str] = frozenset(
    {
        "date_part",
        "timezone",
        "count",
        "sum",
        "avg",
        "min",
        "max",
        "median",
        "quantile_cont",
        "quantile_disc",
        "arg_max",
        "arg_min",
        "string_agg",
        "round",
        "floor",
        "ceil",
        "abs",
        "coalesce",
        "nullif",
        "greatest",
        "least",
        "date_trunc",
        "date_diff",
        "epoch",
        "make_date",
        "strftime",
        "lower",
        "upper",
        "length",
        "concat",
        "substr",
        "trim",
        "row_number",
        "rank",
        "dense_rank",
        "lag",
        "lead",
        "ntile",
    }
)

ALLOWED_NODE_CLASSES: frozenset[str] = frozenset([*_STRUCTURE, *_OPERATORS, *FUNCTION_CLASS_NAMES])

# Denied functions with their own messages. Exact names, lower-cased.
_FILE_OR_SYSTEM = _words(
    "read_csv read_csv_auto read_parquet read_json read_json_auto read_ndjson read_text "
    "read_blob glob getenv current_setting query query_table sniff_csv parquet_scan csv_scan "
    "parquet_metadata parquet_schema load_extension install_extension getvariable "
    "current_schema current_database current_version version current_user session_user user "
    "pg_typeof"
)
_RESOURCE = _words("range generate_series repeat unnest generate_subscripts")
_NONDETERMINISTIC_TIME = _words(
    "now current_date current_timestamp today current_time localtime localtimestamp "
    "get_current_timestamp get_current_time transaction_timestamp statement_timestamp "
    "current_datetime"
)

FUNCTION_DENY_REASONS: dict[str, str] = {
    **{n: ReasonCode.FILE_OR_SYSTEM_FUNCTION.value for n in _FILE_OR_SYSTEM},
    **{n: ReasonCode.RESOURCE_FUNCTION.value for n in _RESOURCE},
    **{n: ReasonCode.NONDETERMINISTIC_TIME.value for n in _NONDETERMINISTIC_TIME},
}

# Prefixes that are always system or file access in DuckDB.
FUNCTION_DENY_PREFIXES: dict[str, str] = {
    "read_": ReasonCode.FILE_OR_SYSTEM_FUNCTION.value,
    "write_": ReasonCode.FILE_OR_SYSTEM_FUNCTION.value,
    "duckdb_": ReasonCode.FILE_OR_SYSTEM_FUNCTION.value,
    "pragma_": ReasonCode.FILE_OR_SYSTEM_FUNCTION.value,
    "sqlite_": ReasonCode.FILE_OR_SYSTEM_FUNCTION.value,
    "pg_": ReasonCode.FILE_OR_SYSTEM_FUNCTION.value,
    "iceberg_": ReasonCode.FILE_OR_SYSTEM_FUNCTION.value,
    "delta_": ReasonCode.FILE_OR_SYSTEM_FUNCTION.value,
}

# sqlglot function classes that stand for a denied function, so the person sees the name they
# typed rather than a class name. Class name -> function name shown, and class name -> code.
DENIED_CLASS_NAMES: dict[str, str] = {
    "CurrentDate": "current_date",
    "CurrentTimestamp": "current_timestamp",
    "CurrentTime": "current_time",
    "CurrentDatetime": "current_datetime",
    "Localtime": "localtime",
    "Localtimestamp": "localtimestamp",
    "GenerateSeries": "range / generate_series",
    "Repeat": "repeat",
    "Explode": "unnest",
    "Unnest": "unnest",
    "ReadCSV": "read_csv",
    "ReadParquet": "read_parquet",
}
DENIED_CLASS_REASONS: dict[str, str] = {
    "CurrentDate": ReasonCode.NONDETERMINISTIC_TIME.value,
    "CurrentTimestamp": ReasonCode.NONDETERMINISTIC_TIME.value,
    "CurrentTime": ReasonCode.NONDETERMINISTIC_TIME.value,
    "CurrentDatetime": ReasonCode.NONDETERMINISTIC_TIME.value,
    "Localtime": ReasonCode.NONDETERMINISTIC_TIME.value,
    "Localtimestamp": ReasonCode.NONDETERMINISTIC_TIME.value,
    "GenerateSeries": ReasonCode.RESOURCE_FUNCTION.value,
    "Repeat": ReasonCode.RESOURCE_FUNCTION.value,
    "Explode": ReasonCode.RESOURCE_FUNCTION.value,
    "Unnest": ReasonCode.RESOURCE_FUNCTION.value,
    "ReadCSV": ReasonCode.FILE_OR_SYSTEM_FUNCTION.value,
    "ReadParquet": ReasonCode.FILE_OR_SYSTEM_FUNCTION.value,
}

# Scalar types a CAST may name. Nested types (STRUCT, LIST, MAP, UNION) are out.
ALLOWED_TYPES: frozenset[str] = frozenset(
    {
        "BOOLEAN",
        "TINYINT",
        "SMALLINT",
        "INT",
        "BIGINT",
        "HUGEINT",
        "INT128",
        "UTINYINT",
        "USMALLINT",
        "UINT",
        "UBIGINT",
        "FLOAT",
        "DOUBLE",
        "DECIMAL",
        "VARCHAR",
        "TEXT",
        "CHAR",
        "DATE",
        "TIME",
        "TIMESTAMP",
        "TIMESTAMPNTZ",
        "TIMESTAMPTZ",
        "INTERVAL",
    }
)

# `Var` nodes carry date part units and the ALL of ORDER BY ALL. Nothing else.
ALLOWED_VARS: frozenset[str] = frozenset(
    {
        "ALL",
        "YEAR",
        "YEARS",
        "QUARTER",
        "QUARTERS",
        "MONTH",
        "MONTHS",
        "WEEK",
        "WEEKS",
        "DAY",
        "DAYS",
        "HOUR",
        "HOURS",
        "MINUTE",
        "MINUTES",
        "SECOND",
        "SECONDS",
        "MILLISECOND",
        "MICROSECOND",
        "DOW",
        "DOY",
        "ISODOW",
        "ISOYEAR",
        "EPOCH",
        "DECADE",
        "CENTURY",
    }
)

ALLOWED_JOIN_SIDES: frozenset[str] = frozenset({"", "LEFT", "RIGHT", "FULL"})
ALLOWED_JOIN_KINDS: frozenset[str] = frozenset({"", "INNER", "OUTER"})


@dataclass(frozen=True)
class GuardPolicy:
    schema: SchemaDoc
    allowed_tables: frozenset[str]  # base tables a query may read
    denied_columns: frozenset[str]  # lower-cased names with policy deny
    allowed_node_classes: frozenset[str] = field(default_factory=frozenset)  # sqlglot class names
    allowed_functions: frozenset[str] = field(default_factory=frozenset)  # lower-cased
    function_deny_reasons: dict[str, str] = field(default_factory=dict)  # name -> ReasonCode value
    # Added by the guard order (all optional, keyword use only).
    function_class_names: dict[str, str] = field(default_factory=dict)  # allowed class -> name
    function_deny_prefixes: dict[str, str] = field(default_factory=dict)  # prefix -> ReasonCode
    denied_class_names: dict[str, str] = field(default_factory=dict)  # denied class -> name
    denied_class_reasons: dict[str, str] = field(default_factory=dict)  # denied class -> code
    allowed_types: frozenset[str] = ALLOWED_TYPES
    allowed_vars: frozenset[str] = ALLOWED_VARS

    @property
    def tables_with_denied(self) -> frozenset[str]:
        return frozenset(t.lower() for t in self.schema.tables_with_denied())

    @cached_property
    def mapping_schema(self) -> MappingSchema:
        """The schema handed to sqlglot's qualifier. Built once per policy."""
        return MappingSchema(
            {
                table: {col: doc.type for col, doc in td.columns.items()}
                for table, td in self.schema.tables.items()
            },
            dialect="duckdb",
        )

    @cached_property
    def table_columns(self) -> dict[str, frozenset[str]]:
        """Lower-cased table -> lower-cased column names."""
        return {
            t.lower(): frozenset(c.lower() for c in td.columns)
            for t, td in self.schema.tables.items()
        }

    @cached_property
    def available_tables_text(self) -> str:
        return ", ".join(sorted(self.allowed_tables))


def policy_for_schema(schema: SchemaDoc) -> GuardPolicy:
    """A full policy for any schema document (tests use this with their own schemas)."""
    return GuardPolicy(
        schema=schema,
        allowed_tables=frozenset(t.lower() for t in schema.tables),
        denied_columns=frozenset(schema.denied_columns()),
        allowed_node_classes=ALLOWED_NODE_CLASSES,
        allowed_functions=ANONYMOUS_FUNCTIONS,
        function_deny_reasons=dict(FUNCTION_DENY_REASONS),
        function_class_names=dict(FUNCTION_CLASS_NAMES),
        function_deny_prefixes=dict(FUNCTION_DENY_PREFIXES),
        denied_class_names=dict(DENIED_CLASS_NAMES),
        denied_class_reasons=dict(DENIED_CLASS_REASONS),
    )


@lru_cache(maxsize=1)
def default_policy() -> GuardPolicy:
    return policy_for_schema(schema_doc())
