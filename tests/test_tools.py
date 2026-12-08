"""Offline tests: a fake database stands in for Snowflake. No account, no cost.

They check the parts that must hold no matter what the model sends: validation,
parameter binding, helpful errors, the KPI catalog, and the MCP surface.
"""

import asyncio
import json
import re
from pathlib import Path

from docops.db import QueryResult
from docops.server import build_server
from docops.tools import ALL, KPI_CATALOG, KPI_NAMES, TOOLS_BY_NAME, ToolError, validate_args

ROOT = Path(__file__).resolve().parent.parent


def kpi_row(department, quarter, avg_days):
    row = {name: 10.0 for name in KPI_NAMES}
    row.update(department=department, quarter=quarter, avg_approval_days=avg_days)
    return row


class FakeDB:
    """Records every query. Answers the 'available quarters' lookup and KPI queries from canned rows."""

    def __init__(self):
        self.calls = []
        self.kpi_rows = [
            kpi_row(ALL, "2025-Q3", 13.6), kpi_row(ALL, "2025-Q4", 14.4),
            kpi_row("Pharmacovigilance", "2025-Q3", 12.8), kpi_row("Pharmacovigilance", "2025-Q4", 21.6),
            kpi_row("Clinical", "2025-Q3", 14.5), kpi_row("Clinical", "2025-Q4", 13.4),
        ]

    def query(self, sql, params=(), *, tag):
        self.calls.append((sql, params, tag))
        if "DISTINCT quarter" in sql:
            return QueryResult([{"quarter": "2025-Q3"}, {"quarter": "2025-Q4"}], False, "q0")
        if "FROM KPI_BY_DEPT_QUARTER" in sql:
            rows = [r for r in self.kpi_rows if r["quarter"] in params]
            if "department IN" in sql:
                rows = [r for r in rows if r["department"] in params]
            return QueryResult(rows, False, "q1")
        return QueryResult([{"doc_id": "DOC-0001"}], False, "q2")


def call(db, name, args):
    return TOOLS_BY_NAME[name].handler(db, args)


# --- the KPI catalog and the SQL view must agree ----------------------------------------

def test_catalog_matches_view_columns():
    sql = (ROOT / "sql" / "02_views.sql").read_text()
    kpi_view = sql[sql.index("KPI_BY_DEPT_QUARTER AS"):]
    view_columns = re.findall(r"\bAS (\w+)\s*,?\s*$", kpi_view, flags=re.MULTILINE)
    assert [c for c in view_columns if c not in ("department", "quarter")] == KPI_NAMES
    assert len(KPI_CATALOG) == 15
    assert all(k.better in ("higher", "lower", "context") for k in KPI_CATALOG)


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
    call(db, "get_kpi_summary", {"quarter": "2025-Q4", "department": "Pharmacovigilance"})
    sql, params, tag = db.calls[1]
    assert "2025-Q4" not in sql and "Pharmacovigilance" not in sql
    assert params == ("2025-Q4", "Pharmacovigilance", ALL) and tag == "get_kpi_summary"


def test_summary_separates_company_row_from_departments():
    out = call(FakeDB(), "get_kpi_summary", {"quarter": "2025-Q4"})
    assert out["all_departments"]["avg_approval_days"] == 14.4
    assert {r["department"] for r in out["by_department"]} == {"Pharmacovigilance", "Clinical"}


def test_compare_computes_changes_for_every_kpi_and_sorts_by_biggest_change():
    out = call(FakeDB(), "compare_quarters", {"quarter_a": "2025-Q3", "quarter_b": "2025-Q4"})
    depts = [d["department"] for d in out["departments"]]
    assert depts == [ALL, "Pharmacovigilance", "Clinical"]
    pv = out["departments"][1]["kpis"]
    assert set(pv) == set(KPI_NAMES)
    assert pv["avg_approval_days"] == {"a": 12.8, "b": 21.6, "change": 8.8}


def test_unknown_quarter_lists_the_available_ones():
    try:
        call(FakeDB(), "get_kpi_summary", {"quarter": "2025-Q1"})
    except ToolError as exc:
        assert "Available quarters: 2025-Q3, 2025-Q4" in str(exc)
    else:
        raise AssertionError("expected an error")


def test_compare_rejects_same_quarter():
    try:
        call(FakeDB(), "compare_quarters", {"quarter_a": "2025-Q3", "quarter_b": "2025-Q3"})
    except ToolError as exc:
        assert "must be different" in str(exc)
    else:
        raise AssertionError("expected an error")


def test_overdue_limit_defaults_to_20():
    db = FakeDB()
    call(db, "get_overdue_documents", {"department": "Pharmacovigilance"})
    assert db.calls[-1][0].endswith("LIMIT 20")


def test_list_kpis_needs_no_database():
    db = FakeDB()
    out = call(db, "list_kpis", {})
    assert len(out["kpis"]) == 15 and db.calls == []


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
