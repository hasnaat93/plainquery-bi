"""Local stdio MCP server wrapping the SAME tool functions. OWNER: MCP order (wave 3). Plan 3.6 "MCP server".

Tools: list_metrics, describe_metric, query_metric (= run_metric), validate_sql (guard only), run_sql.
Resources: semantic://metrics (YAML), semantic://schema. Prompt: ask_metric_question. Read-only, stdio
only, never mounted on HTTP. Typed returns so structured_content is populated. mcp 2.x: read the
installed SDK README and types first (`from mcp.server.mcpserver import MCPServer`, `from mcp import Client`).
"""

from __future__ import annotations


def main() -> None:
    raise NotImplementedError("MCP order")
