"""Parser benchmark data and the live agent evaluation."""

import os

# The cases were written for 2026-12-04: pin "today" so results do not drift with the calendar.
os.environ.setdefault("STUDENT_SECRETARY_TODAY", "2026-12-04")
