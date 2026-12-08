"""The tool registry: what the model can do, described for the model.

Each tool runs a fixed, parameterized, read-only query. The model chooses the tool and
its arguments. It never writes SQL. Validation happens here, before anything reaches
Snowflake, and errors are written so the model can fix its next call.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable

from .db import Database

AS_OF = "2025-12-31"
DEPARTMENTS = ["Clinical", "Regulatory Affairs", "Pharmacovigilance", "CMC", "Medical Writing", "Quality"]
QUARTER_PATTERN = r"^\d{4}-Q[1-4]$"

KPI_DEFINITIONS = (
    "KPI definitions: a document belongs to the quarter it was SUBMITTED in. "
    "avg_approval_days = mean calendar days from submission to approval, approved documents only "
    "(the latest quarter is biased low because its slowest documents are still in review). "
    "pct_overdue = share of documents approved after their due date or still in review past it "
    f"(rejected documents excluded). pct_multi_cycle = share needing 2+ review cycles. Data as of {AS_OF}."
)


class ToolError(Exception):
    """A problem the model can fix (bad argument, unknown quarter). Returned to it as is_error."""


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    input_schema: dict[str, Any]
    handler: Callable[[Database, dict[str, Any]], dict[str, Any]]


# --- validation ----------------------------------------------------------------------

def validate_args(schema: dict[str, Any], args: dict[str, Any]) -> list[str]:
    """A small JSON-Schema subset: required, unknown keys, type, enum, pattern, min/max."""
    props = schema.get("properties", {})
    problems = [f"missing required argument '{k}'" for k in schema.get("required", []) if k not in args]
    for key, value in args.items():
        spec = props.get(key)
        if spec is None:
            problems.append(f"unknown argument '{key}' (allowed: {', '.join(props)})")
            continue
        kind = spec["type"]
        if kind == "string" and not isinstance(value, str):
            problems.append(f"'{key}' must be a string")
            continue
        if kind == "integer" and (not isinstance(value, int) or isinstance(value, bool)):
            problems.append(f"'{key}' must be an integer")
            continue
        if "enum" in spec and value not in spec["enum"]:
            problems.append(f"'{key}' must be one of {spec['enum']}, got {value!r}")
        if "pattern" in spec and not re.fullmatch(spec["pattern"], value):
            problems.append(f"'{key}' must look like 2025-Q3, got {value!r}")
        if "minimum" in spec and value < spec["minimum"]:
            problems.append(f"'{key}' must be >= {spec['minimum']}")
        if "maximum" in spec and value > spec["maximum"]:
            problems.append(f"'{key}' must be <= {spec['maximum']}")
    return problems


def _available_quarters(db: Database) -> list[str]:
    result = db.query("SELECT DISTINCT quarter FROM KPI_BY_DEPT_QUARTER ORDER BY quarter", tag="list_quarters")
    return [r["quarter"] for r in result.rows]


def _require_quarters(db: Database, *quarters: str) -> None:
    available = _available_quarters(db)
    missing = [q for q in quarters if q not in available]
    if missing:
        raise ToolError(f"No data for {', '.join(missing)}. Available quarters: {', '.join(available)}.")


# --- handlers ------------------------------------------------------------------------

def get_kpi_summary(db: Database, args: dict[str, Any]) -> dict[str, Any]:
    quarter = args["quarter"]
    _require_quarters(db, quarter)
    sql = ("SELECT department, documents, approved, avg_approval_days, pct_overdue, pct_multi_cycle "
           "FROM KPI_BY_DEPT_QUARTER WHERE quarter = ?")
    params: tuple = (quarter,)
    if "department" in args:
        sql += " AND department = ?"
        params += (args["department"],)
    by_dept = db.query(sql + " ORDER BY department", params, tag="get_kpi_summary")

    overall = db.query(
        "SELECT COUNT(*) AS documents, COUNT_IF(status = 'approved') AS approved, "
        "ROUND(AVG(approval_days), 1) AS avg_approval_days, "
        "ROUND(100 * AVG(CASE WHEN is_overdue THEN 1 WHEN NOT is_overdue THEN 0 END), 1) AS pct_overdue, "
        "ROUND(100 * AVG(IFF(review_cycles >= 2, 1, 0)), 1) AS pct_multi_cycle "
        "FROM DOCUMENT_STATUS WHERE quarter = ?", (quarter,), tag="get_kpi_summary")
    return {"quarter": quarter, "as_of": AS_OF, "all_departments": overall.rows[0],
            "by_department": by_dept.rows}


def compare_quarters(db: Database, args: dict[str, Any]) -> dict[str, Any]:
    qa, qb = args["quarter_a"], args["quarter_b"]
    if qa == qb:
        raise ToolError("quarter_a and quarter_b must be different quarters.")
    _require_quarters(db, qa, qb)
    sql = (
        "SELECT a.department, "
        "a.avg_approval_days AS avg_days_a, b.avg_approval_days AS avg_days_b, "
        "ROUND(b.avg_approval_days - a.avg_approval_days, 1) AS avg_days_change, "
        "a.pct_overdue AS pct_overdue_a, b.pct_overdue AS pct_overdue_b, "
        "ROUND(b.pct_overdue - a.pct_overdue, 1) AS pct_overdue_change, "
        "a.pct_multi_cycle AS pct_multi_cycle_a, b.pct_multi_cycle AS pct_multi_cycle_b, "
        "ROUND(b.pct_multi_cycle - a.pct_multi_cycle, 1) AS pct_multi_cycle_change, "
        "a.documents AS documents_a, b.documents AS documents_b "
        "FROM KPI_BY_DEPT_QUARTER a JOIN KPI_BY_DEPT_QUARTER b ON a.department = b.department "
        "WHERE a.quarter = ? AND b.quarter = ?"
    )
    params: tuple = (qa, qb)
    if "department" in args:
        sql += " AND a.department = ?"
        params += (args["department"],)
    result = db.query(sql + " ORDER BY ABS(avg_days_change) DESC", params, tag="compare_quarters")
    return {"quarter_a": qa, "quarter_b": qb, "as_of": AS_OF,
            "note": "change = quarter_b minus quarter_a. Rows sorted by largest approval-time change.",
            "departments": result.rows}


def get_overdue_documents(db: Database, args: dict[str, Any]) -> dict[str, Any]:
    limit = args.get("limit", 20)  # validated integer 1-50, safe to place in the SQL
    sql = ("SELECT doc_id, title, doc_type, quarter, status, submitted_at, due_date, approved_at, "
           "days_overdue, review_cycles FROM DOCUMENT_STATUS WHERE is_overdue AND department = ?")
    params: tuple = (args["department"],)
    if "quarter" in args:
        _require_quarters(db, args["quarter"])
        sql += " AND quarter = ?"
        params += (args["quarter"],)
    result = db.query(sql + f" ORDER BY days_overdue DESC LIMIT {int(limit)}", params,
                      tag="get_overdue_documents")
    return {"department": args["department"], "quarter": args.get("quarter", "all"), "as_of": AS_OF,
            "count_returned": len(result.rows), "documents": result.rows}


# --- registry --------------------------------------------------------------------------

_quarter = {"type": "string", "pattern": QUARTER_PATTERN,
            "description": "Quarter of submission, formatted like 2025-Q3."}
_department = {"type": "string", "enum": DEPARTMENTS, "description": "Department that owns the documents."}

TOOLS = [
    Tool(
        name="get_kpi_summary",
        description=(
            "Document-approval KPIs for one quarter: company-wide totals plus one row per department "
            "(documents, approved, avg_approval_days, pct_overdue, pct_multi_cycle). Use this to answer "
            "'how are we doing in <quarter>' or to find the weakest department. " + KPI_DEFINITIONS
        ),
        input_schema={"type": "object", "properties": {"quarter": _quarter, "department": _department},
                      "required": ["quarter"], "additionalProperties": False},
        handler=get_kpi_summary,
    ),
    Tool(
        name="compare_quarters",
        description=(
            "Compare KPIs between two quarters for every department (or one), with the change for each KPI "
            "(quarter_b minus quarter_a). Sorted by the largest change in approval time. Use this for trend "
            "questions like 'what got worse from Q3 to Q4'. Put the earlier quarter in quarter_a. "
            + KPI_DEFINITIONS
        ),
        input_schema={"type": "object",
                      "properties": {"quarter_a": _quarter, "quarter_b": _quarter, "department": _department},
                      "required": ["quarter_a", "quarter_b"], "additionalProperties": False},
        handler=compare_quarters,
    ),
    Tool(
        name="get_overdue_documents",
        description=(
            "List the overdue documents for one department, most overdue first, optionally for one quarter. "
            "Overdue means approved after the due date, or still in review past it. Use this to drill into "
            "a department that a KPI tool flagged, and to cite specific document IDs as evidence. "
            "For escalation or 'what is stuck' questions, omit quarter: documents submitted in earlier "
            "quarters that are still in review are usually the most overdue."
        ),
        input_schema={"type": "object",
                      "properties": {"department": _department, "quarter": _quarter,
                                     "limit": {"type": "integer", "minimum": 1, "maximum": 50,
                                               "description": "Max documents to return (default 20)."}},
                      "required": ["department"], "additionalProperties": False},
        handler=get_overdue_documents,
    ),
]
TOOLS_BY_NAME = {t.name: t for t in TOOLS}
