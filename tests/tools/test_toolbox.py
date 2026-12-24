"""The real toolbox on the hosted database: plan 3.6 "Agent tools", AC7, AC12 and AC16 inputs.

Every test builds its own DefaultToolBox (a fresh ResultStore and call counter) over the process-wide
hosted Database.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from plainquery import config, engine
from plainquery.errors import (
    DatabaseError,
    GuardRejected,
    QueryMemoryExceeded,
    QueryTimeout,
    TimestamptzResult,
    ToolInputError,
)
from plainquery.guard.check import check_sql
from plainquery.semantic.compiler import compile_query
from plainquery.semantic.contracts import MetricQuery
from plainquery.tools import impl
from plainquery.tools.impl import DefaultToolBox
from plainquery.tools.registry import BASELINE_TOOLS, GOVERNED_TOOLS, ToolOutcome, build_toolbox

QUARTER = {"from": "2026-01-01", "to": "2026-04-01"}
PICKUP_BY_TYPE: dict[str, Any] = {
    "metric_id": "pickup_rate",
    "dimensions": ["site_type"],
    "time_range": {"from": "2026-04-01", "to": "2026-10-01", "grain": "quarter"},
}


@pytest.fixture
def tb(hosted_db_path: Path) -> DefaultToolBox:
    return DefaultToolBox("governed")


def sql_call(tb: DefaultToolBox, sql: str) -> ToolOutcome:
    return tb.call("run_sql", {"sql": sql, "purpose": "test"})


def assert_clean(outcome: ToolOutcome) -> None:
    """No traceback, no path, no home directory in anything the model could see."""
    blob = json.dumps(outcome.model_dump(mode="json"))
    for bad in ("Traceback", 'File "', ".py", "\\\\", "C:", "/home/", "/Users/", "/tmp/"):
        assert bad not in blob, (bad, blob[:300])


# ---- construction and arms ----------------------------------------------------------------------
def test_tool_names_per_arm() -> None:
    assert DefaultToolBox("governed").tool_names() == GOVERNED_TOOLS
    assert len(GOVERNED_TOOLS) == 6
    for arm in ("baseline", "baseline_defs"):
        assert DefaultToolBox(arm).tool_names() == BASELINE_TOOLS == ["describe_schema", "run_sql"]


def test_specs_follow_the_arm() -> None:
    assert [s.name for s in DefaultToolBox("governed").specs()] == GOVERNED_TOOLS
    assert [s.name for s in DefaultToolBox("baseline").specs()] == BASELINE_TOOLS
    run_sql = next(s for s in DefaultToolBox("baseline").specs() if s.name == "run_sql")
    assert set(run_sql.input_schema["properties"]) == {"sql", "purpose"}


def test_an_unknown_arm_is_refused() -> None:
    with pytest.raises(ValueError, match="arm"):
        DefaultToolBox("governd")


def test_build_toolbox_returns_the_default_toolbox() -> None:
    assert isinstance(build_toolbox("baseline_defs"), DefaultToolBox)


def test_each_toolbox_owns_a_fresh_store_and_counter(hosted_db_path: Path) -> None:
    a, b = DefaultToolBox(), DefaultToolBox()
    assert a.store is not b.store
    assert sql_call(a, "SELECT 1 AS one").result_id == "r1"
    assert sql_call(b, "SELECT 2 AS two").result_id == "r1"
    assert len(a.store) == 1 and len(b.store) == 1


def test_no_database_is_needed_until_a_query_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PLAINQUERY_DB", str(Path("no") / "such" / "file.duckdb"))
    box = DefaultToolBox("governed")
    assert box.specs() and box.validate("list_metrics", {}) == {}
    assert box.call("list_metrics", {}).ok
    assert box.call("describe_schema", {}).ok
    assert box.resolve_question("pickup rate by region").terms


# ---- describe_schema ----------------------------------------------------------------------------
def test_ac07_describe_schema_never_lists_the_restricted_column(tb: DefaultToolBox) -> None:
    out = tb.call("describe_schema", {})
    assert out.ok
    assert "recipient_hash" not in json.dumps(out.output)
    tables = {t["name"]: [c["name"] for c in t["columns"]] for t in out.output["tables"]}
    assert set(tables) == {
        "carriers",
        "sites",
        "lockers",
        "compartments",
        "parcels",
        "faults",
        "calendar",
    }
    assert "parcel_id" in tables["parcels"] and "recipient_hash" not in tables["parcels"]
    assert out.output["note"].startswith("Restricted columns are not listed")


def test_describe_schema_lists_exactly_the_allowed_hosted_columns(tb: DefaultToolBox) -> None:
    from plainquery.data.schema import schema_doc

    out = tb.call("describe_schema", {"table": "parcels"})
    assert out.ok and len(out.output["tables"]) == 1
    expected = [
        c
        for c, d in schema_doc().tables["parcels"].columns.items()
        if d.policy == "allow" and d.in_hosted
    ]
    assert [c["name"] for c in out.output["tables"][0]["columns"]] == expected
    assert all(c["type"] and c["description"] for c in out.output["tables"][0]["columns"])


def test_describe_schema_table_filter_is_case_insensitive(tb: DefaultToolBox) -> None:
    out = tb.call("describe_schema", {"table": " Sites "})
    assert out.ok and [t["name"] for t in out.output["tables"]] == ["sites"]


def test_describe_schema_unknown_table_names_the_tables(tb: DefaultToolBox) -> None:
    out = tb.call("describe_schema", {"table": "users"})
    assert not out.ok and out.error is not None
    assert out.error["code"] == "unknown_table"
    for name in ("parcels", "sites", "faults", "calendar"):
        assert name in out.error["message"]
    assert out.error["reasons"] == []


# ---- the governed read tools --------------------------------------------------------------------
def test_list_metrics_has_all_eight_and_the_as_of_date(tb: DefaultToolBox) -> None:
    out = tb.call("list_metrics", {})
    assert out.ok and out.output["as_of"] == "2026-12-01"
    ids = [m["id"] for m in out.output["metrics"]]
    assert len(ids) == 8 and "pickup_rate" in ids and "lockers_in_service" in ids
    by_id = {m["id"]: m for m in out.output["metrics"]}
    assert by_id["pickup_rate"]["unit"] == "ratio"
    assert by_id["lockers_in_service"]["dimensions"] == ["site_type", "region"]


def test_describe_metric_returns_the_full_definition(tb: DefaultToolBox) -> None:
    out = tb.call("describe_metric", {"metric_id": "pickup_rate"})
    assert out.ok
    assert (
        out.output["ref"]["id"] == "pickup_rate" and len(out.output["ref"]["definition_hash"]) == 64
    )
    assert out.output["filters_applied"] and out.output["caveats"]
    assert {d["id"] for d in out.output["dimensions"]} >= {"site_type", "region"}


def test_describe_metric_unknown_id_is_a_semantic_error_naming_the_known_ids(
    tb: DefaultToolBox,
) -> None:
    out = tb.call("describe_metric", {"metric_id": "revenue"})
    assert not out.ok and out.error is not None
    assert out.error["code"] == "semantic_error"
    assert "pickup_rate" in out.error["message"] and out.error["reasons"] == []


def test_resolve_terms_reports_ambiguity_and_as_of(tb: DefaultToolBox) -> None:
    out = tb.call("resolve_terms", {"terms": ["active lockers", "pickup rate", "last month"]})
    assert out.ok and out.output["as_of"] == "2026-12-01"
    by_term = {t["term"]: t for t in out.output["terms"]}
    assert by_term["active lockers"]["ambiguous"] is True
    assert {o["metric_id"] for o in by_term["active lockers"]["options"]} == {
        "lockers_in_service",
        "lockers_with_deposits",
    }
    assert by_term["pickup rate"]["ambiguous"] is False
    hint = out.output["time_hints"][0]
    assert (hint["from"], hint["to"]) == ("2026-11-01", "2026-12-01")  # JSON key is "from"


def test_resolve_terms_takes_one_to_eight_terms(tb: DefaultToolBox) -> None:
    assert not tb.call("resolve_terms", {"terms": []}).ok
    assert not tb.call("resolve_terms", {"terms": ["a"] * 9}).ok
    assert tb.call("resolve_terms", {"terms": ["a"] * 8}).ok


def test_resolve_question_is_the_resolver(tb: DefaultToolBox) -> None:
    r = tb.resolve_question("How many lockers were active last month?")
    assert [t.term for t in r.ambiguous_terms()] == ["active lockers"]


# ---- run_metric ---------------------------------------------------------------------------------
def test_run_metric_returns_the_metric_ref_units_notes_and_guarded_sql(tb: DefaultToolBox) -> None:
    out = tb.call("run_metric", PICKUP_BY_TYPE)
    assert out.ok and out.result_id == "r1"
    o = out.output
    assert o["metric_ref"]["id"] == "pickup_rate" and o["metric_ref"]["unit"] == "ratio"
    assert [c["name"] for c in o["columns"]] == ["period", "site_type", "pickup_rate"]
    assert o["row_count"] == o["rows_shown"] == len(o["rows"]) == 8
    assert o["truncated"] is False and o["elapsed_ms"] > 0
    assert any(n.startswith("As-of date: 2026-12-01") for n in o["notes"])
    assert any("exclude_test_sites" in n or "test" in n for n in o["notes"])
    stored = tb.store.get("r1")
    assert stored.unit_by_column == {"pickup_rate": "ratio"}
    assert stored.metric_ref is not None and stored.metric_ref.id == "pickup_rate"
    # The stored and shown SQL is what the guard re-rendered, not the compiler's text.
    guarded = check_sql(compile_query(MetricQuery.model_validate(PICKUP_BY_TYPE)).sql, config.AGENT)
    assert guarded.normalized_sql is not None
    assert o["sql"] == stored.sql == guarded.normalized_sql
    assert o["limit_note"] == guarded.limit_note


def test_run_metric_unit_follows_the_metric(tb: DefaultToolBox) -> None:
    out = tb.call("run_metric", {"metric_id": "median_dwell_hours", "time_range": {**QUARTER}})
    assert out.ok and tb.store.get("r1").unit_by_column == {"median_dwell_hours": "hours"}
    out = tb.call("run_metric", {"metric_id": "parcels_deposited", "time_range": {**QUARTER}})
    assert out.ok and tb.store.get("r2").unit_by_column == {"parcels_deposited": "count"}


def test_run_metric_shows_at_most_50_rows_while_the_store_keeps_all(tb: DefaultToolBox) -> None:
    out = tb.call(
        "run_metric",
        {"metric_id": "parcels_deposited", "time_range": {**QUARTER, "grain": "day"}},
    )
    assert out.ok
    assert out.output["row_count"] == 90  # 31 + 28 + 31 local days
    assert out.output["rows_shown"] == len(out.output["rows"]) == config.MODEL_VISIBLE_ROWS == 50
    assert out.output["truncated"] is False  # nothing was cut at the engine's row limit
    assert any("first 50 of 90" in n for n in out.output["notes"])
    stored = tb.store.get(out.result_id or "")
    assert len(stored.rows) == 90
    assert stored.rows[:50] == out.output["rows"]
    assert not any("first 50" in n for n in stored.notes)  # the store keeps the metric's notes only


def test_run_metric_semantic_errors_carry_only_a_message(tb: DefaultToolBox) -> None:
    cases: list[dict[str, Any]] = [
        {"metric_id": "pickup_rate", "dimensions": ["carrier_name"]},
        {"metric_id": "lockers_in_service", "dimensions": ["carrier"]},
        # 'this month' resolves to a range that starts on the as-of date: the compiler refuses it
        {
            "metric_id": "parcels_deposited",
            "time_range": {"from": "2026-12-01", "to": "2027-01-01", "grain": "none"},
        },
        {
            "metric_id": "lockers_in_service",
            "time_range": {"from": "2026-10-01", "to": "2026-11-01", "grain": "month"},
        },
    ]
    for case in cases:
        out = tb.call("run_metric", case)
        assert not out.ok and out.error is not None, case
        assert out.error["code"] == "semantic_error", (case, out.error)
        assert out.error["message"] and out.error["reasons"] == []
        assert out.result_id is None
        assert_clean(out)
    assert len(tb.store) == 0


def test_run_metric_input_is_validated_before_anything_runs(tb: DefaultToolBox) -> None:
    for bad in (
        {},
        {"metric_id": "pickup_rate", "limit": 0},
        {"metric_id": "pickup_rate", "limit": 201},
        {"metric_id": "pickup_rate", "sql": "SELECT 1"},
        {"metric_id": "pickup_rate", "time_range": {"from": "yesterday", "to": "2026-01-01"}},
        {"metric_id": "pickup_rate", "dimensions": ["a", "b", "c", "d"]},
    ):
        out = tb.call("run_metric", bad)
        assert not out.ok and out.error is not None and out.error["code"] == "invalid_tool_input", (
            bad
        )
    assert len(tb.store) == 0


# ---- run_sql ------------------------------------------------------------------------------------
def test_run_sql_returns_a_result_with_the_limit_note(tb: DefaultToolBox) -> None:
    out = sql_call(tb, "SELECT site_type, count(*) AS n FROM sites GROUP BY site_type ORDER BY 1")
    assert out.ok and out.result_id == "r1"
    assert out.output["metric_ref"] is None and out.output["row_count"] == 4
    assert out.output["limit_note"] and "1001" in out.output["limit_note"]
    assert out.output["sql"].endswith("LIMIT 1001")
    assert tb.store.get("r1").unit_by_column == {}


def test_run_sql_guard_rejection_carries_every_reason(tb: DefaultToolBox) -> None:
    out = sql_call(tb, "SELECT recipient_hash, now() FROM parcels")
    assert not out.ok and out.error is not None
    assert out.error["code"] == "guard_rejected" and out.result_id is None
    reasons = out.error["reasons"]
    assert {r["code"] for r in reasons} == {"restricted_column", "nondeterministic_time"}
    for r in reasons:
        assert set(r) == {"code", "message", "fragment", "hint"}
        assert r["message"]
    assert_clean(out)


@pytest.mark.parametrize(
    ("sql", "code"),
    [
        ("SELECT * FROM parcels", "restricted_column"),  # star over a table with a denied column
        ("SELECT p.* FROM parcels p", "restricted_column"),
        ("SELECT p FROM parcels p", "table_as_value"),
        ("SELECT recipient_hash FROM parcels", "restricted_column"),
        ("SELECT 1; SELECT 2", "multiple_statements"),
        ("DELETE FROM parcels", "statement_not_allowed"),
        ("SELECT * FROM read_csv('x.csv')", "table_function_not_allowed"),
    ],
)
def test_run_sql_rejections_have_stable_codes(tb: DefaultToolBox, sql: str, code: str) -> None:
    out = sql_call(tb, sql)
    assert not out.ok and out.error is not None
    assert code in [r["code"] for r in out.error["reasons"]]


def test_run_sql_star_is_fine_over_a_table_without_a_denied_column(tb: DefaultToolBox) -> None:
    out = sql_call(tb, "SELECT * FROM sites ORDER BY site_id LIMIT 3")
    assert out.ok and out.output["row_count"] == 3
    assert "site_name" in [c["name"] for c in out.output["columns"]]


def test_run_sql_call_cap_counts_every_validated_call_including_rejections(
    tb: DefaultToolBox,
) -> None:
    assert sql_call(tb, "SELECT 1 AS a").ok
    assert not sql_call(tb, "SELECT recipient_hash FROM parcels").ok  # rejected, still counted
    assert sql_call(tb, "SELECT 2 AS b").ok
    assert not sql_call(tb, "SELECT CAST('x' AS INTEGER)").ok  # a database error, still counted
    assert config.MAX_RUN_SQL_CALLS == 4
    capped = sql_call(tb, "SELECT 3 AS c")
    assert not capped.ok and capped.error is not None and capped.error["code"] == "call_cap"
    assert capped.error["reasons"] == [] and "4" in capped.error["message"]
    assert len(tb.store) == 2  # the capped call stored nothing
    # An invalid call is not counted: validation happens first.
    invalid = tb.call("run_sql", {"sql": 1, "purpose": "x"})
    assert invalid.error is not None and invalid.error["code"] == "invalid_tool_input"


def test_run_sql_cap_does_not_limit_run_metric(tb: DefaultToolBox) -> None:
    for _ in range(config.MAX_RUN_SQL_CALLS):
        sql_call(tb, "SELECT 1 AS a")
    assert tb.call("run_metric", {"metric_id": "parcels_deposited", "time_range": {**QUARTER}}).ok


def test_run_sql_database_error_is_a_clean_message(tb: DefaultToolBox) -> None:
    out = sql_call(tb, "SELECT CAST('abc' AS INTEGER)")
    assert not out.ok and out.error is not None and out.error["code"] == "database_error"
    assert "Conversion Error" in out.error["message"] and out.error["reasons"] == []
    assert_clean(out)


# ---- validation ---------------------------------------------------------------------------------
def test_validate_returns_the_normalised_input(tb: DefaultToolBox) -> None:
    clean = tb.validate("run_metric", PICKUP_BY_TYPE)
    assert clean["time_range"] == {"from": "2026-04-01", "to": "2026-10-01", "grain": "quarter"}
    assert clean["limit"] == 200 and clean["filters"] == []
    assert tb.validate("describe_schema", {}) == {"table": None}


def test_validate_rejects_bad_input_with_a_typed_error(tb: DefaultToolBox) -> None:
    bad_inputs: list[tuple[str, dict[str, Any]]] = [
        ("describe_metric", {}),
        ("describe_metric", {"metric_id": 5}),
        ("describe_schema", {"table": "parcels", "extra": 1}),
        ("list_metrics", {"verbose": True}),
        ("run_sql", {"sql": "SELECT 1"}),  # purpose is required
        ("run_sql", {"sql": "x" * 4001, "purpose": "p"}),
        ("run_sql", {"sql": "SELECT 1", "purpose": "p" * 201}),
        ("resolve_terms", {"terms": "pickup"}),
    ]
    for name, bad in bad_inputs:
        with pytest.raises(ToolInputError) as e:
            tb.validate(name, bad)
        assert (
            e.value.code == "invalid_tool_input" and f"invalid input for {name}" in e.value.message
        )


def test_unknown_tool_and_tool_outside_the_arm(hosted_db_path: Path) -> None:
    box = DefaultToolBox("governed")
    with pytest.raises(ToolInputError) as e:
        box.validate("drop_table", {})
    assert e.value.code == "unknown_tool"
    base = DefaultToolBox("baseline")
    for name in ("run_metric", "list_metrics", "describe_metric", "resolve_terms"):
        with pytest.raises(ToolInputError) as e2:
            base.validate(name, {})
        assert e2.value.code == "unknown_tool", name
    out = base.call("run_metric", PICKUP_BY_TYPE)
    assert not out.ok and out.error is not None and out.error["code"] == "unknown_tool"
    assert "describe_schema" in out.error["message"]


def test_a_validation_message_does_not_echo_the_rejected_value(tb: DefaultToolBox) -> None:
    secret = "tok_SECRETSECRET123"
    out = tb.call("describe_metric", {"metric_id": {"nested": secret}})
    assert not out.ok and out.error is not None
    assert secret not in json.dumps(out.error)
    out = tb.call("describe_metric", {"metric_id": "ok", secret: 1})
    assert not out.ok and out.error is not None and out.error["code"] == "invalid_tool_input"


def test_many_input_problems_are_summarised(tb: DefaultToolBox) -> None:
    out = tb.call("describe_schema", {f"k{i}": i for i in range(20)})
    assert not out.ok and out.error is not None
    assert "and 14 more" in out.error["message"] and len(out.error["message"]) <= 500


def test_call_never_raises_for_bad_input(tb: DefaultToolBox) -> None:
    inputs: list[tuple[str, Any]] = [  # Any: a model can send a non-dict as the input
        ("run_sql", None),
        ("run_sql", {"sql": None, "purpose": None}),
        ("run_metric", {"metric_id": ["x"]}),
        ("", {}),
        ("run_metric", {"metric_id": "pickup_rate", "filters": [{"dimension": "site_type"}]}),
    ]
    for name, bad in inputs:
        out = tb.call(name, bad)
        assert not out.ok and out.error is not None, (name, bad)
        assert_clean(out)


# ---- error mapping ------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("exc", "code"),
    [
        (QueryTimeout("The query took too long."), "timeout"),
        (QueryMemoryExceeded("The query needs more memory."), "memory_limit"),
        (TimestamptzResult("A timestamptz column was returned."), "timestamptz_result"),
        (DatabaseError("Conversion Error: nope"), "database_error"),
    ],
)
def test_engine_errors_carry_only_their_message(
    tb: DefaultToolBox, monkeypatch: pytest.MonkeyPatch, exc: Exception, code: str
) -> None:
    def boom(*a: object, **k: object) -> None:
        raise exc

    monkeypatch.setattr(impl, "execute_guarded", boom)
    for out in (sql_call(tb, "SELECT 1 AS a"), tb.call("run_metric", PICKUP_BY_TYPE)):
        assert not out.ok and out.error is not None
        assert out.error == {"code": code, "message": str(exc), "reasons": []}


def test_guard_rejection_from_the_compiler_output_is_reported_with_reasons(
    tb: DefaultToolBox, monkeypatch: pytest.MonkeyPatch
) -> None:
    reasons = [{"code": "function_not_allowed", "message": "m", "fragment": "f", "hint": None}]

    def reject(*a: object, **k: object) -> None:
        raise GuardRejected("The guard rejected this SQL.", detail={"reasons": reasons})

    monkeypatch.setattr(impl, "execute_guarded", reject)
    out = tb.call("run_metric", PICKUP_BY_TYPE)
    assert out.error is not None
    assert out.error["code"] == "guard_rejected" and out.error["reasons"] == reasons


def test_an_unexpected_exception_becomes_a_fixed_message(
    tb: DefaultToolBox, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def boom(*a: object, **k: object) -> None:
        raise RuntimeError("secret D:\\work\\module.py line 3")

    monkeypatch.setattr(impl, "execute_guarded", boom)
    out = sql_call(tb, "SELECT 1 AS a")
    assert out.error == {
        "code": "tool_failed",
        "message": "The tool failed unexpectedly.",
        "reasons": [],
    }
    assert "secret" not in json.dumps(out.model_dump(mode="json"))
    assert "RuntimeError" in caplog.text  # kept for the operator, not for the model


def test_every_error_outcome_has_the_error_body_shape(tb: DefaultToolBox) -> None:
    outs = [
        tb.call("describe_schema", {"table": "x"}),
        tb.call("describe_metric", {"metric_id": "x"}),
        tb.call("run_sql", {}),
        sql_call(tb, "SELECT * FROM nowhere"),
        tb.call("nope", {}),
    ]
    for out in outs:
        assert not out.ok and out.output == {} and out.result_id is None
        assert out.error is not None and set(out.error) == {"code", "message", "reasons"}
        assert_clean(out)


def test_the_guard_profile_is_a_setting_and_defaults_to_agent(
    tb: DefaultToolBox, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[config.Profile] = []
    real = engine.execute_guarded

    def spy(sql: str, profile: config.Profile, **kw: Any) -> Any:
        seen.append(profile)
        return real(sql, profile, **kw)

    monkeypatch.setattr(impl, "execute_guarded", spy)
    assert tb.profile is config.AGENT
    assert sql_call(tb, "SELECT 1 AS a").ok
    eval_box = build_toolbox("governed", config.EVAL)
    assert eval_box.profile is config.EVAL  # type: ignore[attr-defined]
    assert eval_box.call("run_metric", PICKUP_BY_TYPE).ok
    assert eval_box.call("run_sql", {"sql": "SELECT 2 AS a", "purpose": "t"}).ok
    assert seen == [config.AGENT, config.EVAL, config.EVAL]


def test_the_row_list_comes_last_so_a_length_cut_keeps_the_counts(tb: DefaultToolBox) -> None:
    out = sql_call(tb, "SELECT fault_id, note FROM faults WHERE note IS NOT NULL LIMIT 60")
    assert out.ok and out.output is not None
    keys = list(out.output)
    assert keys[-1] == "rows"
    assert keys.index("row_count") < keys.index("rows")
