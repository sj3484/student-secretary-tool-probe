"""Settings shared by every layer."""

import os
from datetime import date, datetime
from pathlib import Path

LOCAL = Path(__file__).resolve().parents[1] / ".local"  # git-ignored
# "Today" for relative dates ("Saturday", "this week"), overdue badges, and the extraction prompt.
# The app uses the real date in New York. STUDENT_SECRETARY_TODAY=YYYY-MM-DD pins it: the tests and the
# evaluation pin 2026-12-04, the day their cases were written for, so their results do not drift.
TODAY_ENV = "STUDENT_SECRETARY_TODAY"


def current_date() -> date:
    pinned = os.environ.get(TODAY_ENV, "").strip()
    if pinned:
        return date.fromisoformat(pinned)
    try:
        from zoneinfo import ZoneInfo

        return datetime.now(ZoneInfo("America/New_York")).date()
    except Exception:  # No time-zone data (Windows without tzdata): the computer's own date.
        return date.today()


DEMO_DATE = current_date()  # Read once when the app starts; restart the app on a new day.
DEFAULT_DATABASE = LOCAL / "tasks.sqlite3"
MAX_CHAT_CHARS = 1000  # Longest chat message the app accepts (the input box and run_turn).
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
    (r"\b(?:all|whole|full|entire)[ -]day\b", MAX_DAILY_STUDY_MINUTES, "09:00"),
    (r"\bafternoon\b", 240, "13:00"),
    (r"\bmorning\b", 180, "09:00"),
    (r"\b(?:evening|tonight|at night)\b", 180, "18:00"),  # Not bare "night": "I studied last night".
]

# Gemini models (free tier). The chat agent and the email extractor use the same pair.
GEMINI_MODEL = "gemini-3.5-flash-lite"
GEMINI_BACKUP_MODEL = "gemini-3.1-flash-lite"
# Testing switch: STUDENT_SECRETARY_MODEL=claude runs chat and extraction on Claude Haiku through the
# Anthropic API (paid, needs ANTHROPIC_API_KEY), so development runs leave the Gemini free-tier quota for
# the evaluation and the demo. Unset, or any other value, means Gemini, the model the evaluation reports.
MODEL_ENV = "STUDENT_SECRETARY_MODEL"
CLAUDE_MODEL = "claude-haiku-5-5"
# How Gmail messages become tasks: "model" (Gemini reads each new email, code verifies the result;
# rules are the fallback when no API key is set or the model fails) or "rules" (regex only, no email
# text leaves the computer).
EXTRACT_ENV = "STUDENT_SECRETARY_EXTRACT"
EXTRACT_BATCH = 8  # Emails per model request.
EXTRACT_MAX_CHARS = 4000  # Characters of each email body sent to the model.
