"""Generate synthetic document-review records for the DocOps KPI agent.

Two stories are planted on purpose so we can later check whether the agent finds them:
  1. Pharmacovigilance approvals take about 8 days longer in Q4 than in Q3.
  2. Quality documents need 2+ review cycles about 60% of the time (vs. about 25% elsewhere).

Run:  python3 generate_data.py   ->  writes documents.csv and prints a sanity check.
"""

from __future__ import annotations  # lets older Python 3 versions accept list[dict] hints

import csv
import random
from datetime import date, timedelta
from statistics import mean

random.seed(42)  # same seed -> same data every run, so results are reproducible

DEPARTMENTS = [
    "Clinical",
    "Regulatory Affairs",
    "Pharmacovigilance",
    "CMC",
    "Medical Writing",
    "Quality",
]
DOC_TYPES = [
    "Protocol",
    "Clinical Study Report",
    "Investigator Brochure",
    "SOP",
    "Safety Report",
    "Label",
]
N = 400
START = date(2025, 7, 1)   # start of Q3 2025
END = date(2025, 12, 31)   # end of Q4 2025
AS_OF = END                # the "today" of this dataset: nothing can be approved after it


def make_row(i: int) -> dict:
    dept = random.choice(DEPARTMENTS)
    doc_type = random.choice(DOC_TYPES)

    # 1. Submission date: uniform across Q3 and Q4
    submitted = START + timedelta(days=random.randint(0, (END - START).days))

    # 2. Due date: 14 to 30 days after submission
    due = submitted + timedelta(days=random.randint(14, 30))

    # 3. Status: ~80% approved, ~15% still in review, ~5% rejected
    r = random.random()
    if r < 0.80:
        status = "approved"
    elif r < 0.95:
        status = "in_review"
    else:
        status = "rejected"

    # 4. Approval time: normally 7-20 days
    days_to_approve = random.randint(7, 20)
    if dept == "Pharmacovigilance" and submitted.month >= 10:
        days_to_approve += 8  # STORY 1: PV slows down in Q4

    # 5. Review cycles: Quality needs rework far more often
    multi_cycle_chance = 0.60 if dept == "Quality" else 0.25  # STORY 2
    review_cycles = random.choice([2, 3]) if random.random() < multi_cycle_chance else 1

    # 6. Approval date only exists for approved documents
    approved_at = submitted + timedelta(days=days_to_approve) if status == "approved" else None

    # Realism check: an approval can't land after the dataset's "today".
    # Late-December submissions that would finish in January are still in review.
    if approved_at and approved_at > AS_OF:
        status, approved_at = "in_review", None

    return {
        "doc_id": f"DOC-{i:04d}",
        "title": f"{doc_type} {i}",
        "department": dept,
        "doc_type": doc_type,
        "submitted_at": submitted,
        "due_date": due,
        "approved_at": approved_at,  # None -> empty cell -> NULL in Snowflake
        "status": status,
        "review_cycles": review_cycles,
    }


def sanity_check(rows: list[dict]) -> None:
    """Print the numbers the planted stories should produce, before loading anything."""
    statuses = {s: sum(r["status"] == s for r in rows) for s in ("approved", "in_review", "rejected")}
    print("status counts:", statuses)

    pv = [r for r in rows if r["department"] == "Pharmacovigilance" and r["approved_at"]]
    for q, months in (("Q3", (7, 8, 9)), ("Q4", (10, 11, 12))):
        days = [(r["approved_at"] - r["submitted_at"]).days for r in pv if r["submitted_at"].month in months]
        print(f"Story 1  PV avg approval days {q}: {mean(days):.1f}  (n={len(days)})")

    for label, group in (("Quality", [r for r in rows if r["department"] == "Quality"]),
                         ("Others", [r for r in rows if r["department"] != "Quality"])):
        share = mean(r["review_cycles"] >= 2 for r in group)
        print(f"Story 2  {label} multi-cycle share: {share:.0%}  (n={len(group)})")


if __name__ == "__main__":
    rows = [make_row(i) for i in range(1, N + 1)]
    with open("documents.csv", "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
    print(f"wrote {len(rows)} rows to documents.csv")
    sanity_check(rows)
