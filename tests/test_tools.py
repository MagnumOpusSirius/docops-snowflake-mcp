"""Offline tests: a fake database stands in for Snowflake. No account, no cost.

They check the parts that must hold no matter what the model sends: validation,
parameter binding, helpful errors, and the MCP surface.
"""

import asyncio
import json

from docops.db import QueryResult
from docops.server import build_server
from docops.tools import TOOLS_BY_NAME, validate_args


class FakeDB:
    """Records every query. Answers the 'available quarters' lookup, returns canned rows otherwise."""

    def __init__(self, rows=None):
        self.calls = []
        self.rows = rows if rows is not None else [{"department": "Quality", "documents": 36}]

    def query(self, sql, params=(), *, tag):
        self.calls.append((sql, params, tag))
        if "DISTINCT quarter" in sql:
            return QueryResult([{"quarter": "2025-Q3"}, {"quarter": "2025-Q4"}], False, "q0")
        return QueryResult(self.rows, False, "q1")


def call(db, name, args):
    return TOOLS_BY_NAME[name].handler(db, args)


# --- validation ---------------------------------------------------------------------

def test_rejects_bad_quarter_format_unknown_department_and_extra_keys():
    schema = TOOLS_BY_NAME["compare_quarters"].input_schema
    problems = validate_args(schema, {"quarter_a": "Q3 2025", "quarter_b": "2025-Q4",
                                      "department": "Sales", "sql": "DROP TABLE x"})
    text = " ".join(problems)
    assert "must look like 2025-Q3" in text
    assert "must be one of" in text
    assert "unknown argument 'sql'" in text


def test_limit_bounds_and_type():
    schema = TOOLS_BY_NAME["get_overdue_documents"].input_schema
    assert validate_args(schema, {"department": "Quality", "limit": 500})
    assert validate_args(schema, {"department": "Quality", "limit": True})
    assert not validate_args(schema, {"department": "Quality", "limit": 10})


def test_injection_attempt_never_reaches_sql_text():
    schema = TOOLS_BY_NAME["get_overdue_documents"].input_schema
    assert validate_args(schema, {"department": "Quality' OR 1=1 --"})  # blocked by the enum


# --- handlers -------------------------------------------------------------------------

def test_values_are_bound_not_interpolated():
    db = FakeDB()
    call(db, "get_kpi_summary", {"quarter": "2025-Q4", "department": "Quality"})
    sql, params, tag = db.calls[1]
    assert "2025-Q4" not in sql and "Quality" not in sql
    assert params == ("2025-Q4", "Quality") and tag == "get_kpi_summary"


def test_unknown_quarter_lists_the_available_ones():
    db = FakeDB()
    try:
        call(db, "get_kpi_summary", {"quarter": "2025-Q1"})
    except Exception as exc:
        assert "Available quarters: 2025-Q3, 2025-Q4" in str(exc)
    else:
        raise AssertionError("expected an error")


def test_compare_rejects_same_quarter():
    try:
        call(FakeDB(), "compare_quarters", {"quarter_a": "2025-Q3", "quarter_b": "2025-Q3"})
    except Exception as exc:
        assert "must be different" in str(exc)
    else:
        raise AssertionError("expected an error")


def test_overdue_limit_defaults_to_20():
    db = FakeDB()
    call(db, "get_overdue_documents", {"department": "Pharmacovigilance"})
    assert db.calls[-1][0].endswith("LIMIT 20")


# --- MCP surface -----------------------------------------------------------------------

def test_mcp_lists_read_only_tools_and_returns_errors_as_results(tmp_path):
    from mcp import Client

    audit = tmp_path / "audit.jsonl"

    async def scenario():
        async with Client(build_server(FakeDB(), audit_path=audit)) as client:
            listed = await client.list_tools()
            ok = await client.call_tool("get_kpi_summary", {"quarter": "2025-Q4"})
            bad = await client.call_tool("get_kpi_summary", {"quarter": "last quarter"})
            unknown = await client.call_tool("drop_table", {})
            return listed, ok, bad, unknown

    listed, ok, bad, unknown = asyncio.run(scenario())
    assert {t.name for t in listed.tools} == set(TOOLS_BY_NAME)
    assert all(t.annotations.read_only_hint for t in listed.tools)
    assert not ok.is_error and json.loads(ok.content[0].text)["quarter"] == "2025-Q4"
    assert bad.is_error and "2025-Q3" in bad.content[0].text
    assert unknown.is_error

    records = [json.loads(line) for line in audit.read_text().splitlines()]
    assert [r["ok"] for r in records] == [True, False, False]
    assert all("ms" in r for r in records)
