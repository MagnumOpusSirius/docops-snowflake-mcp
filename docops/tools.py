"""The tool registry: what the model can do, described for the model.

Each tool runs a fixed, parameterized, read-only query. The model chooses the tool and
its arguments. It never writes SQL. Validation happens here, before anything reaches
Snowflake, and errors are written so the model can fix its next call.

KPI formulas live in one place: the Snowflake view KPI_BY_DEPT_QUARTER (sql/02_views.sql).
KPI_CATALOG below documents them for the model. Its names must match the view's columns.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable

from .db import Database

AS_OF = "2025-12-31"
ALL = "All departments"
DEPARTMENTS = ["Clinical", "Regulatory Affairs", "Pharmacovigilance", "CMC", "Medical Writing", "Quality"]
QUARTER_PATTERN = r"^\d{4}-Q[1-4]$"


@dataclass(frozen=True)
class Kpi:
    name: str
    group: str
    unit: str
    better: str        # "higher", "lower" or "context"
    definition: str


KPI_CATALOG = [
    Kpi("documents", "volume", "count", "context", "Documents submitted in the quarter."),
    Kpi("approved", "volume", "count", "context", "Documents approved so far."),
    Kpi("rejected", "volume", "count", "context", "Documents rejected."),
    Kpi("open_documents", "volume", "count", "lower", "Documents still in review as of the data date."),
    Kpi("stuck_documents", "volume", "count", "lower", "Documents still in review AND past their due date."),
    Kpi("pct_closed", "volume", "%", "context",
        "Share of documents approved or rejected. Low values mean the quarter is still maturing, so its "
        "approval-time KPIs are incomplete and biased low (right-censoring)."),
    Kpi("avg_approval_days", "speed", "days", "lower",
        "Mean calendar days from submission to approval, approved documents only."),
    Kpi("median_approval_days", "speed", "days", "lower",
        "Median of the same. Less affected by a few very slow documents than the mean."),
    Kpi("p90_approval_days", "speed", "days", "lower",
        "90th percentile approval time: how long the slowest 10% of approved documents took."),
    Kpi("pct_overdue", "timeliness", "%", "lower",
        "Share of documents approved after their due date or still in review past it (rejected excluded)."),
    Kpi("avg_days_overdue", "timeliness", "days", "lower",
        "Among overdue documents, mean days past the due date (to approval, or to the data date if still open)."),
    Kpi("pct_multi_cycle", "quality", "%", "lower", "Share of documents that needed 2+ review cycles."),
    Kpi("avg_review_cycles", "quality", "cycles", "lower", "Mean review cycles per document."),
    Kpi("first_pass_yield", "quality", "%", "higher",
        "Share of approved documents approved on the first review cycle."),
    Kpi("pct_rejected", "quality", "%", "lower", "Rejected as a share of closed (approved + rejected) documents."),
]
KPI_NAMES = [k.name for k in KPI_CATALOG]
_COLUMNS = ", ".join(KPI_NAMES)

CAVEAT = (f"A document belongs to the quarter it was SUBMITTED in. Data as of {AS_OF}. "
          "Check pct_closed before trusting speed KPIs for a recent quarter. Call list_kpis for exact definitions.")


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
            allowed = ", ".join(props) or "none"
            problems.append(f"unknown argument '{key}' (allowed: {allowed})")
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


def _kpi_rows(db: Database, quarters: tuple[str, ...], department: str | None, tag: str) -> list[dict]:
    """Rows from the KPI view for the given quarters: one department plus the company row, or all."""
    placeholders = ", ".join("?" for _ in quarters)
    sql = f"SELECT department, quarter, {_COLUMNS} FROM KPI_BY_DEPT_QUARTER WHERE quarter IN ({placeholders})"
    params: tuple = quarters
    if department:
        sql += " AND department IN (?, ?)"
        params += (department, ALL)
    return db.query(sql + " ORDER BY department", params, tag=tag).rows


# --- handlers ------------------------------------------------------------------------

def list_kpis(db: Database, args: dict[str, Any]) -> dict[str, Any]:
    return {"as_of": AS_OF, "quarter_rule": "A document belongs to the quarter it was submitted in.",
            "kpis": [vars(k) for k in KPI_CATALOG]}


def get_kpi_summary(db: Database, args: dict[str, Any]) -> dict[str, Any]:
    quarter = args["quarter"]
    _require_quarters(db, quarter)
    rows = _kpi_rows(db, (quarter,), args.get("department"), "get_kpi_summary")
    company = next((r for r in rows if r["department"] == ALL), None)
    return {"quarter": quarter, "as_of": AS_OF, "all_departments": company,
            "by_department": [r for r in rows if r["department"] != ALL]}


def compare_quarters(db: Database, args: dict[str, Any]) -> dict[str, Any]:
    qa, qb = args["quarter_a"], args["quarter_b"]
    if qa == qb:
        raise ToolError("quarter_a and quarter_b must be different quarters.")
    _require_quarters(db, qa, qb)
    rows = _kpi_rows(db, (qa, qb), args.get("department"), "compare_quarters")
    by_key = {(r["department"], r["quarter"]): r for r in rows}

    comparisons = []
    for dept in sorted({r["department"] for r in rows}):
        a, b = by_key.get((dept, qa)), by_key.get((dept, qb))
        if not (a and b):
            continue
        kpis = {}
        for k in KPI_CATALOG:
            va, vb = a[k.name], b[k.name]
            change = round(vb - va, 2) if va is not None and vb is not None else None
            kpis[k.name] = {"a": va, "b": vb, "change": change}
        comparisons.append({"department": dept, "kpis": kpis})

    # Company row first, then departments with the biggest approval-time change.
    def sort_key(c):
        change = c["kpis"]["avg_approval_days"]["change"]
        return (c["department"] != ALL, -abs(change) if change is not None else 0)

    return {"quarter_a": qa, "quarter_b": qb, "as_of": AS_OF,
            "note": "change = b minus a. Use list_kpis to see whether higher or lower is better for each KPI.",
            "departments": sorted(comparisons, key=sort_key)}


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
        name="list_kpis",
        description=(
            "The KPI catalog: each KPI's exact definition, unit, group (volume, speed, timeliness, quality) "
            "and whether higher or lower is better. Call this before explaining what a KPI means or judging "
            "whether a change is good or bad."
        ),
        input_schema={"type": "object", "properties": {}, "additionalProperties": False},
        handler=list_kpis,
    ),
    Tool(
        name="get_kpi_summary",
        description=(
            "All 15 document-approval KPIs for one quarter: an 'All departments' row plus one row per "
            "department (or just one department if given). Use for 'how are we doing in <quarter>' and to "
            "find the weakest department. " + CAVEAT
        ),
        input_schema={"type": "object", "properties": {"quarter": _quarter, "department": _department},
                      "required": ["quarter"], "additionalProperties": False},
        handler=get_kpi_summary,
    ),
    Tool(
        name="compare_quarters",
        description=(
            "Compare all 15 KPIs between two quarters, company-wide and per department (or one department), "
            "with the change for each (quarter_b minus quarter_a). Departments are sorted by the largest "
            "change in approval time. Use for trend questions like 'what got worse from Q3 to Q4'. Put the "
            "earlier quarter in quarter_a. " + CAVEAT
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
