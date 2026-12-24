"""Foundation checks: contracts import, schema.yaml is consistent, shapes behave. Owned by the lead."""

from __future__ import annotations

import importlib
import pkgutil
from pathlib import Path

import duckdb
import pytest
from pydantic import ValidationError

import plainquery
from plainquery import config
from plainquery.agent.schemas import ClaimRef, FinalOutput, step_json_schema
from plainquery.agent.trace import tool_result_digest
from plainquery.cli import build_parser
from plainquery.data import schema as schema_mod
from plainquery.semantic.contracts import MetricQuery
from plainquery.tools.results import ResultStore


def test_all_modules_import() -> None:
    skip = {"plainquery.mcp_server"}  # imports the optional agent group lazily at call time only
    for m in pkgutil.walk_packages(plainquery.__path__, "plainquery."):
        if m.name not in skip:
            importlib.import_module(m.name)


def test_schema_yaml_is_consistent() -> None:
    doc = schema_mod.schema_doc()
    assert set(doc.tables) == set(schema_mod.TABLE_ORDER)
    for name, t in doc.tables.items():
        assert t.primary_key in t.columns, name
    assert doc.denied_columns() == {"recipient_hash"}
    assert doc.tables_with_denied() == {"parcels"}
    for t in doc.tables.values():
        for d in t.columns.values():
            if d.pii == "pseudonymous":
                assert d.policy == "deny" and not d.in_hosted


@pytest.mark.parametrize("full", [False, True])
def test_ddl_runs_in_duckdb(full: bool) -> None:
    con = duckdb.connect(":memory:")
    for stmt in schema_mod.ddl(full=full):
        con.execute(stmt)
    cols = {
        r[0]
        for r in con.execute(
            "select column_name from information_schema.columns where table_name='parcels'"
        ).fetchall()
    }
    assert ("recipient_hash" in cols) is full


def test_digest_ignores_volatile_keys() -> None:
    a = tool_result_digest({"rows": [[1]], "elapsed_ms": 3.1})
    b = tool_result_digest({"elapsed_ms": 99.0, "rows": [[1]]})
    assert a == b
    assert a != tool_result_digest({"rows": [[2]]})


def test_claim_ref_needs_exactly_one() -> None:
    with pytest.raises(ValidationError):
        ClaimRef()
    ref = ClaimRef.model_validate({"cell": {"result_id": "r1", "row": 0, "column": "pickup_rate"}})
    assert ref.cell is not None


def test_final_output_rejects_unknown_fields() -> None:
    with pytest.raises(ValidationError):
        FinalOutput.model_validate({"kind": "answer", "text": "x", "surprise": 1})


def test_step_schema_names_tools() -> None:
    s = step_json_schema(["run_sql"])
    assert s["properties"]["tool_calls"]["items"]["properties"]["name"]["enum"] == ["run_sql"]


def test_metric_query_bounds() -> None:
    q = MetricQuery.model_validate(
        {
            "metric_id": "pickup_rate",
            "time_range": {"from": "2026-07-01", "to": "2026-10-01", "grain": "quarter"},
        }
    )
    assert q.time_range is not None and q.time_range.from_.isoformat() == "2026-07-01"
    with pytest.raises(ValidationError):
        MetricQuery.model_validate({"metric_id": "x", "dimensions": ["a", "b", "c", "d"]})


def test_result_store_ids_are_stable() -> None:
    from plainquery.engine import ColumnInfo, ResultSet

    store = ResultStore()
    rs = ResultSet(columns=[ColumnInfo(name="n", type="BIGINT")], rows=[[5]], row_count=1)
    assert store.add(rs, sql="select 5").result_id == "r1"
    assert store.add(rs, sql="select 5").result_id == "r2"
    assert store.get("r1").cell(0, "n") == 5


def test_config_sanity() -> None:
    assert config.AS_OF.isoformat() == "2026-12-01"
    assert config.LIVE.max_rows == 500 and config.AGENT.timeout_s == 5.0
    assert config.SCHEMA_YAML.exists()


def test_cli_parser_builds() -> None:
    p = build_parser()
    assert p.parse_args(["lint"]).command == "lint"


def test_tool_specs_per_arm() -> None:
    from plainquery.tools.registry import BASELINE_TOOLS, GOVERNED_TOOLS, tool_specs

    assert [t.name for t in tool_specs("governed")] == GOVERNED_TOOLS
    assert [t.name for t in tool_specs("baseline")] == BASELINE_TOOLS
    run_metric = next(t for t in tool_specs("governed") if t.name == "run_metric")
    assert "from" in run_metric.input_schema["$defs"]["TimeRange"]["properties"]


def test_spend_ledger_roundtrip(tmp_path: Path) -> None:

    from plainquery.spend import measured_cost_per_step, record_spend, remaining_usd

    p = tmp_path / "spend.json"
    assert measured_cost_per_step(p) is None
    record_spend("smoke", 4, 0.08, path=p)
    assert measured_cost_per_step(p) == 0.02
    assert remaining_usd(p) == 4.92
