"""Layer 1 · Source: the synthetic course emails used for demos and tests."""

from datetime import timedelta

from secretary.config import current_date

# Due dates follow "today", so a demo on any day has upcoming deadlines (2026-12-06 and 2026-12-09 when
# today is pinned to 2026-12-04, as in the tests). From PR #29.
ALGEBRA_DUE = (current_date() + timedelta(days=2)).isoformat()
READING_DUE = (current_date() + timedelta(days=5)).isoformat()

SUBJECT = "Student Secretary Test - Homework 3"
AMBIGUOUS_EXCERPT = "Homework 3 is due next week."
BODY = (
    f"{AMBIGUOUS_EXCERPT} "
    "This is a synthetic message for the Student Secretary experiment."
)

SAMPLE_INBOX = (
    (
        "sample-algebra",
        "[MATH 2010] Linear Algebra course announcement",
        f"Linear Algebra Problem Set is due {ALGEBRA_DUE}.",
    ),
    ("sample-homework", SUBJECT, BODY),
    ("sample-reading", "[COMS 4111] Databases course announcement", f"Databases Reading is due {READING_DUE}."),
)
