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

-- 15 KPIs per department and quarter, plus an 'All departments' row per quarter.
-- GROUPING SETS computes both in one pass, so company-wide numbers use the same formulas.
CREATE OR REPLACE VIEW DOCOPS.CORE.KPI_BY_DEPT_QUARTER AS
SELECT
  IFF(GROUPING(department) = 1, 'All departments', department)    AS department,
  quarter,
  -- volume and flow
  COUNT(*)                                                         AS documents,
  COUNT_IF(status = 'approved')                                    AS approved,
  COUNT_IF(status = 'rejected')                                    AS rejected,
  COUNT_IF(status = 'in_review')                                   AS open_documents,
  COUNT_IF(status = 'in_review' AND is_overdue)                    AS stuck_documents,
  ROUND(100 * COUNT_IF(status <> 'in_review') / COUNT(*), 1)       AS pct_closed,
  -- speed
  ROUND(AVG(approval_days), 1)                                     AS avg_approval_days,
  ROUND(MEDIAN(approval_days), 1)                                  AS median_approval_days,
  ROUND(PERCENTILE_CONT(0.9) WITHIN GROUP (ORDER BY approval_days), 1) AS p90_approval_days,
  -- timeliness
  ROUND(100 * AVG(CASE WHEN is_overdue THEN 1
                       WHEN NOT is_overdue THEN 0 END), 1)         AS pct_overdue,
  ROUND(AVG(days_overdue), 1)                                      AS avg_days_overdue,
  -- quality
  ROUND(100 * AVG(IFF(review_cycles >= 2, 1, 0)), 1)               AS pct_multi_cycle,
  ROUND(AVG(review_cycles), 2)                                     AS avg_review_cycles,
  ROUND(100 * COUNT_IF(status = 'approved' AND review_cycles = 1)
            / NULLIF(COUNT_IF(status = 'approved'), 0), 1)         AS first_pass_yield,
  ROUND(100 * COUNT_IF(status = 'rejected')
            / NULLIF(COUNT_IF(status <> 'in_review'), 0), 1)       AS pct_rejected
FROM DOCOPS.CORE.DOCUMENT_STATUS
GROUP BY GROUPING SETS ((department, quarter), (quarter));

-- Re-creating a view creates a new object, so re-grant to be explicit.
GRANT SELECT ON ALL VIEWS IN SCHEMA DOCOPS.CORE TO ROLE DOCOPS_READER;
