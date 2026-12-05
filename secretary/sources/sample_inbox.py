"""Layer 1 · Source: the synthetic course emails used for demos and tests."""

SUBJECT = "Student Secretary Test - Homework 3"
AMBIGUOUS_EXCERPT = "Homework 3 is due next week."
BODY = (
    f"{AMBIGUOUS_EXCERPT} "
    "This is a synthetic message for the Student Secretary experiment."
)

SAMPLE_INBOX = (
    (
        "sample-algebra",
        "Linear Algebra course announcement",
        "Linear Algebra Problem Set is due 2026-12-06.",
    ),
    ("sample-homework", SUBJECT, BODY),
    ("sample-reading", "Databases course announcement", "Databases Reading is due 2026-12-09."),
)
