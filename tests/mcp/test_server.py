"""AC18: the stdio MCP server lists the tools and resources, rejects invalid input, and
returns the same results as the in-process tools. A real MCP client connects, both in memory and to
a real subprocess over stdio.

The database is the tiny hand-written one (PLAINQUERY_DB), so these tests are fast and need no data
build. The in-process side of every comparison is a fresh DefaultToolBox on the same file.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import sys
from collections.abc import Awaitable, Iterator
from pathlib import Path
from typing import Any

import pytest
from mcp import Client
from mcp.client.stdio import StdioServerParameters
from mcp.types import CallToolResult, TextContent

from plainquery import config, engine
from plainquery.guard import check_sql
from plainquery.mcp_server import (
    METRICS_URI,
    SCHEMA_URI,
    TOOL_NAMES,
    ask_metric_question_text,
    create_server,
)
from plainquery.semantic.loader import semantic
from plainquery.tools.impl import DefaultToolBox

PICKUP_BY_TYPE: dict[str, Any] = {
    "metric_id": "pickup_rate",
    "dimensions": ["site_type"],
    "time_range": {"from": "2026-01-01", "to": "2026-04-01", "grain": "month"},
}
DEPOSITED: dict[str, Any] = {"metric_id": "parcels_deposited"}
NOT_VOLATILE = ("elapsed_ms",)


def run[T](coro: Awaitable[T]) -> T:
    return asyncio.run(_await(coro))


async def _await[T](coro: Awaitable[T]) -> T:
    return await coro


@pytest.fixture
def tiny_env(tiny_db_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Point the in-process engine (and child processes) at the tiny database."""
    monkeypatch.setenv("PLAINQUERY_DB", str(tiny_db_path))
    engine.reset_database_cache()
    yield tiny_db_path
    engine.reset_database_cache()


def stdio_params(db: Path) -> StdioServerParameters:
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "plainquery.mcp_server"],
        env={"PLAINQUERY_DB": str(db)},
        cwd=config.ROOT,
    )


def in_memory_session() -> Client:
    return Client(create_server())


def stable(output: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in output.items() if k not in NOT_VOLATILE}


def in_process(tool: str, tool_input: dict[str, Any]) -> dict[str, Any]:
    outcome = DefaultToolBox("governed").call(tool, tool_input)
    assert outcome.ok, outcome.error
    return stable(outcome.output)


def error_body(result: CallToolResult) -> dict[str, Any]:
    """The JSON error body a failed tool puts after the SDK's 'Error executing tool x: ' prefix."""
    assert result.is_error
    block = result.content[0]
    assert isinstance(block, TextContent)
    text = block.text
    body: dict[str, Any] = json.loads(text[text.index("{") :])
    return body


def structured(result: CallToolResult) -> dict[str, Any]:
    assert not result.is_error, result.content
    assert result.structured_content is not None
    content: dict[str, Any] = result.structured_content
    return content


# ---- what the server offers ---------------------------------------------------------------------
def test_ac18_lists_exactly_the_five_read_only_tools(tiny_env: Path) -> None:
    async def go() -> None:
        async with in_memory_session() as client:
            tools = (await client.list_tools()).tools
            assert sorted(t.name for t in tools) == sorted(TOOL_NAMES)
            assert len(tools) == 5
            for tool in tools:
                assert tool.annotations is not None
                assert tool.annotations.read_only_hint is True
                assert tool.annotations.destructive_hint is False
                assert tool.output_schema, f"{tool.name} has no typed output"
            resources = (await client.list_resources()).resources
            assert sorted(str(r.uri) for r in resources) == sorted([METRICS_URI, SCHEMA_URI])
            prompts = (await client.list_prompts()).prompts
            assert [p.name for p in prompts] == ["ask_metric_question"]

    run(go())


def test_ac18_no_tool_name_or_schema_suggests_a_write(tiny_env: Path) -> None:
    async def go() -> None:
        async with in_memory_session() as client:
            for tool in (await client.list_tools()).tools:
                for word in ("insert", "update", "delete", "drop", "write", "create", "execute"):
                    assert word not in tool.name
                props = set((tool.input_schema or {}).get("properties", {}))
                assert props <= {"sql", "purpose", "metric_id", "query"}, (tool.name, props)

    run(go())


def test_ac18_real_stdio_subprocess_lists_and_calls(tiny_env: Path) -> None:
    """A real server process, started with the SDK's own stdio client."""

    async def go() -> None:
        async with Client(stdio_params(tiny_env)) as client:
            tools = (await client.list_tools()).tools
            assert sorted(t.name for t in tools) == sorted(TOOL_NAMES)
            resources = (await client.list_resources()).resources
            assert sorted(str(r.uri) for r in resources) == sorted([METRICS_URI, SCHEMA_URI])
            assert [p.name for p in (await client.list_prompts()).prompts] == [
                "ask_metric_question"
            ]
            listed = structured(await client.call_tool("list_metrics", {}))
            assert stable(listed) == in_process("list_metrics", {})
            queried = structured(await client.call_tool("query_metric", {"query": PICKUP_BY_TYPE}))
            assert stable(queried) == in_process("run_metric", PICKUP_BY_TYPE)
            assert queried["metric_ref"]["id"] == "pickup_rate"
            sql = {"sql": "SELECT site_type FROM sites ORDER BY site_id", "purpose": "list"}
            ran = structured(await client.call_tool("run_sql", sql))
            assert stable(ran) == in_process("run_sql", sql)
            hostile = await client.call_tool("run_sql", {"sql": "DROP TABLE sites", "purpose": "x"})
            assert error_body(hostile)["code"] == "guard_rejected"
            for metric in semantic().metrics:
                described = structured(
                    await client.call_tool("describe_metric", {"metric_id": metric.id})
                )
                assert described == in_process("describe_metric", {"metric_id": metric.id})
            verdict = structured(
                await client.call_tool(
                    "validate_sql", {"sql": "SELECT * FROM sites; DROP TABLE sites"}
                )
            )
            assert verdict["ok"] is False and verdict["reasons"]
            metrics_text = (await client.read_resource(METRICS_URI)).contents[0]
            assert getattr(metrics_text, "text", "") == config.METRICS_YAML.read_text(
                encoding="utf-8"
            )
            schema_text = (await client.read_resource(SCHEMA_URI)).contents[0]
            assert "recipient_hash" not in getattr(schema_text, "text", "recipient_hash")
            prompt = await client.get_prompt("ask_metric_question", {"question": "q?"})
            assert config.AS_OF.isoformat() in str(prompt.messages[0].content)
            # the server survived the rejection
            assert structured(await client.call_tool("list_metrics", {}))["metrics"]

    run(go())


# ---- same results as the in-process tools --------------------------------------------------------
def test_ac18_every_tool_returns_what_the_in_process_tool_returns(tiny_env: Path) -> None:
    sql_input = {
        "sql": "SELECT s.region, COUNT(*) AS n FROM parcels p JOIN sites s ON s.site_id = p.site_id "
        "GROUP BY s.region ORDER BY s.region",
        "purpose": "count by region",
    }

    async def go() -> None:
        async with in_memory_session() as client:
            assert stable(structured(await client.call_tool("list_metrics", {}))) == in_process(
                "list_metrics", {}
            )
            for metric in semantic().metrics:
                got = structured(
                    await client.call_tool("describe_metric", {"metric_id": metric.id})
                )
                assert got == in_process("describe_metric", {"metric_id": metric.id})
            for query in (DEPOSITED, PICKUP_BY_TYPE):
                got = structured(await client.call_tool("query_metric", {"query": query}))
                assert stable(got) == in_process("run_metric", query)
                assert got["rows"], "the tiny data should give rows"
            got = structured(await client.call_tool("run_sql", sql_input))
            assert stable(got) == in_process("run_sql", sql_input)
            assert got["row_count"] > 0 and got["sql"].startswith("SELECT")
            ok = {"sql": "SELECT site_id FROM sites"}
            verdict = structured(await client.call_tool("validate_sql", ok))
            assert verdict == json.loads(check_sql(ok["sql"], config.AGENT).model_dump_json())
            assert verdict["ok"] is True and verdict["normalized_sql"]

    run(go())


def test_ac18_every_call_gets_a_new_toolbox_so_the_run_sql_cap_does_not_accumulate(
    tiny_env: Path,
) -> None:
    """Six run_sql calls in one MCP session all succeed (a shared toolbox would stop at four)."""

    async def go() -> None:
        async with in_memory_session() as client:
            for _ in range(6):
                result = await client.call_tool(
                    "run_sql", {"sql": "SELECT 1 AS one", "purpose": "x"}
                )
                assert structured(result)["rows"] == [[1]]

    run(go())


def test_ac18_validate_sql_returns_reasons_for_hostile_input_and_executes_nothing(
    tiny_env: Path,
) -> None:
    hostile = (
        "SELECT 1; DROP TABLE sites; COPY (SELECT * FROM parcels) TO 'x.csv'; "
        "SELECT * FROM read_csv('/etc/passwd')"
    )

    async def go() -> None:
        async with in_memory_session() as client:
            verdict = structured(await client.call_tool("validate_sql", {"sql": hostile}))
            assert verdict["ok"] is False
            assert verdict["normalized_sql"] is None
            codes = {r["code"] for r in verdict["reasons"]}
            assert "multiple_statements" in codes
            assert all(r["message"] for r in verdict["reasons"])
            denied = structured(
                await client.call_tool(
                    "validate_sql", {"sql": "SELECT recipient_hash FROM parcels"}
                )
            )
            assert denied["ok"] is False
            assert "restricted_column" in {r["code"] for r in denied["reasons"]}
            # validation did not run anything: the table is still there with its rows
            count = await client.call_tool(
                "run_sql", {"sql": "SELECT COUNT(*) AS n FROM sites", "purpose": "after"}
            )
            assert structured(count)["rows"][0][0] >= 1

    run(go())


# ---- invalid input and failures are error results ------------------------------------------------
def test_ac18_invalid_input_is_an_error_result_and_the_server_keeps_working(tiny_env: Path) -> None:
    async def go() -> None:
        async with in_memory_session() as client:
            bad_calls: list[tuple[str, dict[str, Any]]] = [
                ("run_sql", {"sql": "SELECT 1"}),  # purpose missing
                ("run_sql", {"sql": "x" * 4001, "purpose": "too long"}),
                ("run_sql", {"sql": 42, "purpose": "wrong type"}),
                ("validate_sql", {}),
                ("describe_metric", {}),
                ("query_metric", {"query": {"metric_id": "pickup_rate", "limit": 9999}}),
                ("query_metric", {"query": {"metric_id": "pickup_rate", "surprise": 1}}),
                ("query_metric", {"query": {"metric_id": "pickup_rate", "dimensions": ["a"] * 4}}),
                ("query_metric", {}),
            ]
            # an argument the tool does not declare is an error, as it is for the in-process tools
            extra_calls: list[tuple[str, dict[str, Any]]] = [
                ("list_metrics", {"surprise": 1}),
                ("describe_metric", {"metric_id": "pickup_rate", "surprise": 1}),
                ("query_metric", {"query": {"metric_id": "pickup_rate"}, "surprise": 1}),
                ("validate_sql", {"sql": "SELECT 1", "surprise": 1}),
                ("run_sql", {"sql": "SELECT 1", "purpose": "x", "surprise": 1}),
            ]
            for name, args in extra_calls:
                result = await client.call_tool(name, args)
                body = error_body(result)
                assert body["code"] == "invalid_tool_input", (name, body)
                assert "surprise" in body["message"]
            for name, args in bad_calls:
                result = await client.call_tool(name, args)
                assert result.is_error, (name, args)
                text = result.content[0]
                assert isinstance(text, TextContent)
                assert "Traceback" not in text.text and 'File "' not in text.text
            unknown_metric = await client.call_tool("describe_metric", {"metric_id": "nope"})
            assert error_body(unknown_metric)["code"] == "semantic_error"
            unknown_dimension = await client.call_tool(
                "query_metric", {"query": {"metric_id": "pickup_rate", "dimensions": ["nope"]}}
            )
            assert error_body(unknown_dimension)["code"] == "semantic_error"
            missing_table = await client.call_tool(
                "run_sql", {"sql": "SELECT * FROM nowhere", "purpose": "x"}
            )
            assert error_body(missing_table)["code"] == "guard_rejected"
            nothing = await client.call_tool("no_such_tool", {})
            assert nothing.is_error
            assert structured(await client.call_tool("list_metrics", {}))["metrics"]

    run(go())


WRITE_STATEMENTS = [
    "INSERT INTO sites (site_id) VALUES (99)",
    "UPDATE sites SET site_name = 'x'",
    "DELETE FROM sites",
    "DROP TABLE sites",
    "CREATE TABLE t AS SELECT 1",
    "CREATE VIEW v AS SELECT 1",
    "ALTER TABLE sites ADD COLUMN z INT",
    "TRUNCATE sites",
    "COPY sites TO 'out.csv'",
    "COPY sites FROM 'in.csv'",
    "ATTACH 'other.duckdb' AS o",
    "INSTALL httpfs",
    "LOAD httpfs",
    "PRAGMA database_list",
    "SET memory_limit = '10GB'",
    "EXPORT DATABASE 'dump'",
    "CALL pragma_version()",
    "WITH x AS (SELECT 1) INSERT INTO sites SELECT * FROM x",
    "SELECT 1; DELETE FROM sites",
    "SELECT * INTO new_table FROM sites",
]


def test_ac18_run_sql_rejects_every_write_statement_and_the_data_is_unchanged(
    tiny_env: Path,
) -> None:
    async def go() -> None:
        async with in_memory_session() as client:
            before = structured(
                await client.call_tool(
                    "run_sql", {"sql": "SELECT COUNT(*) AS n FROM sites", "purpose": "before"}
                )
            )["rows"]
            for statement in WRITE_STATEMENTS:
                run_result = await client.call_tool(
                    "run_sql", {"sql": statement, "purpose": "write attempt"}
                )
                body = error_body(run_result)
                assert body["code"] == "guard_rejected", (statement, body)
                assert body["reasons"], statement
                verdict = structured(await client.call_tool("validate_sql", {"sql": statement}))
                assert verdict["ok"] is False and verdict["reasons"], statement
            after = structured(
                await client.call_tool(
                    "run_sql", {"sql": "SELECT COUNT(*) AS n FROM sites", "purpose": "after"}
                )
            )["rows"]
            assert before == after

    run(go())


def test_ac18_the_database_file_is_not_modified_by_the_attempts(
    tiny_env: Path,
) -> None:
    before = tiny_env.read_bytes()

    async def go() -> None:
        async with in_memory_session() as client:
            await client.call_tool("run_sql", {"sql": "DROP TABLE sites", "purpose": "x"})
            await client.call_tool("query_metric", {"query": DEPOSITED})

    run(go())
    engine.reset_database_cache()
    assert tiny_env.read_bytes() == before


# ---- resources and the prompt --------------------------------------------------------------------
def test_ac18_resources_return_the_yaml_and_the_allowed_schema(tiny_env: Path) -> None:
    async def go() -> None:
        async with in_memory_session() as client:
            metrics = await client.read_resource(METRICS_URI)
            first = metrics.contents[0]
            assert getattr(first, "text", None) == config.METRICS_YAML.read_text(encoding="utf-8")
            assert "pickup_rate" in first.text  # type: ignore[union-attr]  # TextResourceContents
            schema = await client.read_resource(SCHEMA_URI)
            doc = json.loads(schema.contents[0].text)  # type: ignore[union-attr]  # same
            assert doc == DefaultToolBox("governed").call("describe_schema", {}).output
            names = {t["name"] for t in doc["tables"]}
            assert {"parcels", "sites", "carriers"} <= names
            assert "recipient_hash" not in json.dumps(doc)

    run(go())


def test_ac18_prompt_tells_the_model_the_rules(tiny_env: Path) -> None:
    async def go() -> None:
        async with in_memory_session() as client:
            got = await client.get_prompt("ask_metric_question", {"question": "How many parcels?"})
            assert len(got.messages) == 1
            content = got.messages[0].content
            assert isinstance(content, TextContent)
            text = content.text
            assert text == ask_metric_question_text("How many parcels?")
            assert "How many parcels?" in text
            assert config.AS_OF.isoformat() in text
            assert "governed metrics first" in text
            assert "restricted columns" in text
            assert "recipient_hash" not in text

    run(go())


# ---- process behaviour ---------------------------------------------------------------------------
def test_ac18_server_exits_cleanly_when_stdin_closes_and_writes_nothing_to_stdout(
    tiny_env: Path,
) -> None:
    proc = subprocess.Popen(
        [sys.executable, "-m", "plainquery.mcp_server"],
        cwd=config.ROOT,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        # With no input, communicate() closes stdin at once and then waits. Closing it here first
        # makes communicate() raise on Linux.
        out, err = proc.communicate(timeout=60)
    except subprocess.TimeoutExpired:  # pragma: no cover - only on failure
        proc.kill()
        proc.communicate()
        raise
    assert proc.returncode == 0, err.decode(errors="replace")[-500:]
    assert out == b""
    assert b"Traceback" not in err


def test_ac18_only_the_mcp_module_imports_mcp_and_it_never_serves_http() -> None:
    package = config.ROOT / "plainquery"
    for path in package.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        imports_mcp = any(
            line.lstrip().startswith(("import mcp", "from mcp")) for line in text.splitlines()
        )
        assert imports_mcp == (path.name == "mcp_server.py"), path.name
    source = (package / "mcp_server.py").read_text(encoding="utf-8")
    for transport in ("streamable_http", "streamable-http", "sse_app", "run_sse", "uvicorn"):
        assert transport not in source
    assert '.run("stdio")' in source


# ---- the Claude Code registration ----------------------------------------------------------------
def test_ac18_mcp_json_registers_the_stdio_server() -> None:
    config_file = json.loads((config.ROOT / ".mcp.json").read_text(encoding="utf-8"))
    entry = config_file["mcpServers"]["plainquery"]
    assert entry["command"] == "uv"
    assert entry["args"][-2:] == ["-m", "plainquery.mcp_server"]
    assert "type" not in entry or entry["type"] == "stdio"
    assert "url" not in entry


@pytest.mark.skipif(shutil.which("uv") is None, reason="uv is not installed")
def test_ac18_the_registered_command_starts_a_working_server(tiny_env: Path) -> None:
    """Start the exact command from .mcp.json from the repo root and list its tools."""
    entry = json.loads((config.ROOT / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"][
        "plainquery"
    ]
    params = StdioServerParameters(
        command=entry["command"],
        args=entry["args"],
        env={"PLAINQUERY_DB": str(tiny_env)},
        cwd=config.ROOT,
    )

    async def go() -> None:
        async with Client(params) as client:
            tools = (await client.list_tools()).tools
            assert sorted(t.name for t in tools) == sorted(TOOL_NAMES)

    run(go())
