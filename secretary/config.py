"""Settings shared by every layer."""

from datetime import date
from pathlib import Path

LOCAL = Path(__file__).resolve().parents[1] / ".local"  # git-ignored
DEMO_DATE = date(2026, 12, 4)  # Relative dates ("this week") are resolved against this day.
DEFAULT_DATABASE = LOCAL / "tasks.sqlite3"
# The app's Google OAuth client (Desktop app type). Every user signs in through it.
GMAIL_CLIENT_FILE = LOCAL / "gmail_client.json"

# Sites a link in an email may point to without a warning. A payment link anywhere else, an http
# link, a bare IP, a URL shortener, or a look-alike of these names is flagged for the student to review.
TRUSTED_LINK_DOMAINS = (
    "columbia.edu", "barnard.edu", "designing-agents.github.io", "gradescope.com", "edstem.org",
    "piazza.com", "zoom.us", "google.com",
)
# Task categories the planner gives study time to. Payments, appointments, and admin deadlines are reminders only.
STUDY_CATEGORIES = ("assignment",)

# Study-planning defaults. The planner applies these on its own instead of asking the student.
MAX_DAILY_STUDY_MINUTES = 480  # A student studies at most 8 hours a day; longer requests are capped.
MIN_SESSION_MINUTES = 30
MINUTES_PER_TASK = 60  # Each task gets one block of this length, earliest deadline first.
DEFAULT_START = "14:00"  # When the student gives no start time.
# Spoken time budgets: (pattern, minutes, start time). "All day" means the whole daily maximum.
PARTS_OF_DAY = [
    (r"\b(?:all|whole|full|entire)[ -]day\b|整天|全天", MAX_DAILY_STUDY_MINUTES, "09:00"),
    (r"\b(?:all|whole|the)\s+afternoon\b|下午", 240, "13:00"),
    (r"\b(?:all|whole|the)\s+morning\b|上午|早上", 180, "09:00"),
    (r"\b(?:all|whole|the)\s+evening\b|晚上", 180, "18:00"),
]
