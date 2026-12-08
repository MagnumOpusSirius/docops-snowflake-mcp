# Challenges

Write each entry as problem, cause, fix and how it was verified.

## 2026-12-07: Impossible future dates in synthetic data
- **Problem:** the first plan used Q3 and Q4 2026, but today is December 2026, so late-Q4 documents would have had approval dates in the future.
- **Fix:** moved the data to 2025 and added an `AS_OF` date. Any approval that would land after it becomes `in_review`.
- **Verified:** no `approved_at` falls after 2025-12-31. The in-review share rose from about 15% to 20%, which is realistic.

## 2026-12-07: Setup script only partly ran
- **Problem:** the Snowflake ▶ button ran only the statement under the cursor, so `MCP_SVC` was never created.
- **Fix:** made the script idempotent with `IF NOT EXISTS` and ran it with "Run All".
- **Verified:** `SHOW USERS LIKE 'MCP_SVC'` returned one row, and `SHOW GRANTS TO ROLE DOCOPS_READER` returned four grants.

## 2026-12-07: "Read-only" role deleted the whole table (secondary roles)
- **Problem:** a least-privilege test ran `USE ROLE DOCOPS_READER` and then `DELETE FROM DOCOPS.CORE.DOCUMENTS`. The DELETE was expected to fail. Instead it removed all 400 rows.
- **Cause:** new Snowflake users default to `DEFAULT_SECONDARY_ROLES = ('ALL')`, so ACCOUNTADMIN's privileges stayed active alongside the "read-only" primary role. Switching the primary role proved nothing.
- **Fix:**
  - Restored the table with Time Travel (`INSERT … SELECT * FROM DOCUMENTS AT(OFFSET => …)`).
  - Set `ALTER USER MCP_SVC SET DEFAULT_SECONDARY_ROLES = ()` so the server's user only ever acts with `DOCOPS_READER`.
  - Rewrote the test with `USE SECONDARY ROLES NONE` and `DELETE … WHERE FALSE`, which checks the privilege without being able to destroy data.
- **Verified:** with secondary roles off, `CURRENT_SECONDARY_ROLES()` is empty and the DELETE fails with insufficient privileges. Status counts are back to 304 / 79 / 17.
- **Follow-up problem:** the restore `INSERT` ran twice, which doubled the table to 800 rows. Fixed with `TRUNCATE` plus a single `INSERT … BEFORE(STATEMENT => <delete query id>)`. One-off fix statements were then removed from the worksheet so "Run All" can't repeat them.
- **Lesson:** test security claims against the exact identity the service uses. Write destructive tests so they can't do damage if the guard is missing. Keep setup scripts idempotent and run one-off fixes exactly once.

## 2026-12-07: Agent scoped an escalation question to the wrong quarter
- **Problem:** after a Q3-vs-Q4 comparison, the agent listed only Q4 overdue documents as the most urgent. Q3 documents still in review were far more overdue (up to 148 days), and it had to correct itself in the next answer.
- **Cause:** the `get_overdue_documents` description never said that leaving out `quarter` is right for escalation questions. The model carried the quarter over from the earlier context.
- **Fix:** added that guidance to the tool description. It's a tool-design fix, not a prompt fix.
- **Verified:** in a fresh session the same question produced a single call with no quarter. DOC-0023 (148 days, Q3) ranked first, and no self-correction was needed.

## 2026-12-07: Defining "overdue" correctly
- **Problem:** `AVG(IFF(is_overdue, 1, 0))` counts rejected documents as "not overdue", which quietly lowers the rate.
- **Fix:** `is_overdue` is NULL for rejected documents, and `AVG(CASE WHEN … THEN 1 WHEN NOT … THEN 0 END)` skips the NULLs.
- **Verified:** (fill in after comparing the view with a manual count)
