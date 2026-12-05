"""Import flow: Layer 1 source → Layer 2 processing → Layer 3 storage.

The UI calls these functions. Each one shows the whole path for one source. Every source goes
through the same merge step, so a repeated notice never makes a second task and a "moved to"
notice updates the saved deadline (which marks any plan using it stale).
"""

from datetime import date
from pathlib import Path
from urllib.error import URLError

from secretary.processing.dedupe import apply_corrections, merge_records
from secretary.processing.email_parser import extract_tasks, message_records
from secretary.processing.schedule_parser import parse_course_schedule
from secretary.sources.course_schedule import fetch_schedule_html, load_snapshot
from secretary.sources.gmail import read_messages
from secretary.sources.sample_inbox import SAMPLE_INBOX
from secretary.storage.task_store import import_records, list_tasks, load_corrections, update_task_due


def read_course_schedule() -> tuple[list[dict], str]:
    """Fetch and parse the live schedule. Fall back to the snapshot if either step fails."""
    try:
        return parse_course_schedule(fetch_schedule_html()), "live"
    except (URLError, OSError, ValueError):
        return load_snapshot(), "snapshot"


def save_merged(database: Path, records: list[dict], *, refresh_dates: bool = False) -> int:
    """Merge with saved tasks, save new ones, apply deadline updates. Returns tasks added or updated.

    The student's earlier title and category fixes are applied first, so a corrected task is recognized.
    """
    records = apply_corrections(records, load_corrections(database))
    saved = list_tasks(database)
    saved_ids = {task["source_id"] for task in saved}
    # Rows already saved under the same source go straight to storage (a live refresh may update them).
    known = [record for record in records if record["source_id"] in saved_ids]
    fresh, updates = merge_records([r for r in records if r["source_id"] not in saved_ids], saved)
    changed = import_records(database, known + fresh, refresh_dates=refresh_dates)
    changed += sum(update_task_due(database, task, date.fromisoformat(due)) for task, due in updates)
    return changed


def import_course_schedule(database: Path) -> tuple[int, str]:
    """Save schedule tasks. A live read may update published dates but keeps a student's edit."""
    records, mode = read_course_schedule()
    return save_merged(database, records, refresh_dates=mode == "live"), mode


def sample_records() -> list[dict]:
    return [record for message in SAMPLE_INBOX for record in extract_tasks(*message)]


def import_sample_inbox(database: Path) -> int:
    """Parse the sample messages and save what is new."""
    return save_merged(database, sample_records())


def gmail_records(session) -> tuple[list[dict], int]:
    """Read matching Gmail messages and parse every task in them."""
    messages = read_messages(session)
    return [record for message in messages for record in message_records(*message)], len(messages)


def import_gmail(credentials, database: Path) -> tuple[int, int]:
    """Return (tasks added or updated, messages read)."""
    from google.auth.transport.requests import AuthorizedSession

    with AuthorizedSession(credentials) as session:
        records, scanned = gmail_records(session)
    return save_merged(database, records), scanned
