"""Settings shared by every layer."""

from datetime import date
from pathlib import Path

LOCAL = Path(__file__).resolve().parents[1] / ".local"  # git-ignored
DEMO_DATE = date(2026, 12, 4)  # Relative dates ("this week") are resolved against this day.
DEFAULT_DATABASE = LOCAL / "tasks.sqlite3"
# The app's Google OAuth client (Desktop app type). Every user signs in through it.
GMAIL_CLIENT_FILE = LOCAL / "gmail_client.json"
