"""Snowflake access layer. The only module that talks to the database.

Security and safety decisions live here, not in the prompt:
- Identity: the service user MCP_SVC with key-pair auth (no password), role DOCOPS_READER (read-only).
- Server-side binding (qmark style): values are sent separately from the SQL text, never spliced in.
- A statement timeout, so a slow query can't hang the agent.
- A row cap, so a huge result can't flood the model's context.
- A query tag per tool call, so every agent query is traceable in Snowflake's QUERY_HISTORY.
"""

from __future__ import annotations

import os
import re
import threading
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Protocol

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MAX_ROWS = 200
STATEMENT_TIMEOUT_S = 30


@dataclass
class QueryResult:
    rows: list[dict[str, Any]]
    truncated: bool
    query_id: str | None


class Database(Protocol):
    """What the tools need from a database. Tests pass a fake that implements this."""

    def query(self, sql: str, params: tuple = (), *, tag: str) -> QueryResult: ...


def _jsonable(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


class SnowflakeDB:
    """Lazily opens one connection and reuses it. Calls are serialized with a lock."""

    def __init__(self, account: str | None = None, key_file: str | Path | None = None) -> None:
        self.account = account or os.environ.get("SNOWFLAKE_ACCOUNT")
        if not self.account:
            raise RuntimeError("Set SNOWFLAKE_ACCOUNT (format: ORGNAME-ACCOUNTNAME).")
        # Resolve relative to the project, not the current directory: MCP clients launch
        # the server from wherever they like.
        self.key_file = Path(key_file or os.environ.get("SNOWFLAKE_PRIVATE_KEY_FILE",
                                                        PROJECT_ROOT / "keys" / "rsa_key.p8"))
        self._conn = None
        self._lock = threading.Lock()

    def _connect(self):
        import snowflake.connector

        snowflake.connector.paramstyle = "qmark"  # server-side binding with ? placeholders
        return snowflake.connector.connect(
            account=self.account,
            user="MCP_SVC",
            authenticator="SNOWFLAKE_JWT",
            private_key_file=str(self.key_file),
            role="DOCOPS_READER",
            warehouse="DOCOPS_WH",
            database="DOCOPS",
            schema="CORE",
            client_session_keep_alive=False,
            enable_server_session_keep_alive_auto_detection=False,
            session_parameters={"STATEMENT_TIMEOUT_IN_SECONDS": STATEMENT_TIMEOUT_S},
        )

    def query(self, sql: str, params: tuple = (), *, tag: str) -> QueryResult:
        from snowflake.connector import DictCursor

        with self._lock:
            if self._conn is None or self._conn.is_closed():
                self._conn = self._connect()
            with self._conn.cursor(DictCursor) as cur:
                # Tags come from our own tool names, never from user input. Checked anyway.
                if not re.fullmatch(r"[a-z_]+", tag):
                    raise ValueError(f"invalid query tag {tag!r}")
                cur.execute(f"ALTER SESSION SET QUERY_TAG = 'docops-mcp:{tag}'")
                cur.execute(sql, params)
                batch = cur.fetchmany(MAX_ROWS + 1)
                rows = [{k.lower(): _jsonable(v) for k, v in row.items()} for row in batch[:MAX_ROWS]]
                return QueryResult(rows=rows, truncated=len(batch) > MAX_ROWS, query_id=cur.sfqid)
