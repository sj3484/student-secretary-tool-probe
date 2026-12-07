"""Early probes kept as design evidence. Not used by the app."""

import os

# The cases were written for 2026-12-04: pin "today" so results do not drift with the calendar.
os.environ.setdefault("STUDENT_SECRETARY_TODAY", "2026-12-04")
