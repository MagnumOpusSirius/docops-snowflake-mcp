"""MCP server: exposes the DocOps KPI tools to any MCP client (Claude Code, Claude Desktop, an agent).

    SNOWFLAKE_ACCOUNT=ORGNAME-ACCOUNTNAME python -m docops.server

Transport is stdio, so stdout carries the protocol. Nothing in this process may print
to stdout. Logs go to stderr, and an audit record of every tool call goes to logs/audit.jsonl.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import mcp.types as types
from mcp.server import Server
from mcp.server.stdio import stdio_server

from .db import PROJECT_ROOT, Database, SnowflakeDB
from .tools import TOOLS, TOOLS_BY_NAME, ToolError, validate_args

log = logging.getLogger("docops")
AUDIT_FILE = PROJECT_ROOT / "logs" / "audit.jsonl"


def _audit(record: dict, path: Path | None) -> None:
    if path is None:
        return
    path.parent.mkdir(exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps(record, default=str) + "\n")


def _text(payload: str, is_error: bool = False) -> types.CallToolResult:
    return types.CallToolResult(content=[types.TextContent(type="text", text=payload)], is_error=is_error)


def build_server(db: Database, audit_path: Path | None = AUDIT_FILE) -> Server:
    async def list_tools(ctx, params) -> types.ListToolsResult:
        return types.ListToolsResult(tools=[
            types.Tool(name=t.name, description=t.description, input_schema=t.input_schema,
                       # Every tool is a read: clients can run them without asking for approval.
                       annotations=types.ToolAnnotations(read_only_hint=True, destructive_hint=False,
                                                         idempotent_hint=True, open_world_hint=False))
            for t in TOOLS
        ])

    async def call_tool(ctx, params: types.CallToolRequestParams) -> types.CallToolResult:
        args = params.arguments or {}
        record = {"ts": datetime.now(timezone.utc).isoformat(), "tool": params.name, "args": args}
        started = time.perf_counter()
        try:
            tool = TOOLS_BY_NAME.get(params.name)
            if tool is None:
                raise ToolError(f"Unknown tool '{params.name}'. Available: {', '.join(TOOLS_BY_NAME)}.")
            problems = validate_args(tool.input_schema, args)
            if problems:
                raise ToolError("Invalid arguments: " + "; ".join(problems))
            # The Snowflake connector blocks, so run it in a thread to keep the event loop free.
            output = await asyncio.to_thread(tool.handler, db, args)
            listed = next((output[k] for k in ("by_department", "departments", "documents", "kpis")
                           if output.get(k)), [])
            record.update(ok=True, rows=len(listed))
            return _text(json.dumps(output, default=str))
        except ToolError as exc:  # the model can fix this, so tell it exactly what was wrong
            record.update(ok=False, error=str(exc))
            return _text(str(exc), is_error=True)
        except Exception as exc:  # database or network failure: log details, return a safe message
            log.exception("tool %s failed", params.name)
            record.update(ok=False, error=f"{type(exc).__name__}: {exc}")
            return _text(f"The query failed ({type(exc).__name__}). Try again, or report this to the "
                         "data team if it keeps happening.", is_error=True)
        finally:
            record["ms"] = round((time.perf_counter() - started) * 1000)
            _audit(record, audit_path)

    return Server("docops-kpi", version="0.1.0",
                  instructions="Read-only document-approval KPIs from Snowflake. Cite numbers exactly as returned.",
                  on_list_tools=list_tools, on_call_tool=call_tool)


async def _main() -> None:
    server = build_server(SnowflakeDB())
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


if __name__ == "__main__":
    logging.basicConfig(stream=sys.stderr, level=logging.INFO)  # stderr only: stdout is the protocol
    asyncio.run(_main())
