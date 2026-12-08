-- The semantic layer. Every KPI rule is defined once here, and the MCP tools only read these views.
-- Safe to re-run.

USE ROLE ACCOUNTADMIN;

-- One row per document, with the derived fields every KPI needs.
-- The dataset's "today" is 2025-12-31. A live system would use CURRENT_DATE.
CREATE OR REPLACE VIEW DOCOPS.CORE.DOCUMENT_STATUS AS
SELECT
  d.*,
  YEAR(d.submitted_at) || '-Q' || QUARTER(d.submitted_at)       AS quarter,        -- e.g. 2025-Q3
  DATEDIFF('day', d.submitted_at, d.approved_at)                AS approval_days,  -- NULL unless approved
  CASE
    WHEN d.status = 'approved'  THEN d.approved_at > d.due_date
    WHEN d.status = 'in_review' THEN DATE '2025-12-31' > d.due_date
  END                                                           AS is_overdue,     -- NULL for rejected
  CASE
    WHEN d.status = 'approved'  AND d.approved_at > d.due_date
      THEN DATEDIFF('day', d.due_date, d.approved_at)
    WHEN d.status = 'in_review' AND DATE '2025-12-31' > d.due_date
      THEN DATEDIFF('day', d.due_date, DATE '2025-12-31')
  END                                                           AS days_overdue
FROM DOCOPS.CORE.DOCUMENTS d;

-- KPIs per department and quarter, built on DOCUMENT_STATUS so "overdue" means the same thing everywhere.
CREATE OR REPLACE VIEW DOCOPS.CORE.KPI_BY_DEPT_QUARTER AS
SELECT
  department,
  quarter,
  COUNT(*)                                                         AS documents,
  COUNT_IF(status = 'approved')                                    AS approved,
  ROUND(AVG(approval_days), 1)                                     AS avg_approval_days,
  ROUND(100 * AVG(CASE WHEN is_overdue THEN 1
                       WHEN NOT is_overdue THEN 0 END), 1)         AS pct_overdue,
  ROUND(100 * AVG(IFF(review_cycles >= 2, 1, 0)), 1)               AS pct_multi_cycle
FROM DOCOPS.CORE.DOCUMENT_STATUS
GROUP BY department, quarter;

-- Re-creating a view creates a new object, so re-grant to be explicit.
GRANT SELECT ON ALL VIEWS IN SCHEMA DOCOPS.CORE TO ROLE DOCOPS_READER;
