"""Import flow: Layer 1 source → Layer 2 processing → Layer 3 storage.

The UI calls these functions. Each one shows the whole path for one source.
"""

from pathlib import Path
from urllib.error import URLError

from secretary.processing.dedupe import new_records
from secretary.processing.email_parser import message_records, parse_email_task
from secretary.processing.schedule_parser import parse_course_schedule
from secretary.sources.course_schedule import fetch_schedule_html, load_snapshot
from secretary.sources.gmail import read_messages
from secretary.sources.sample_inbox import SAMPLE_INBOX
from secretary.storage.task_store import import_records, list_tasks


def read_course_schedule() -> tuple[list[dict], str]:
    """Fetch and parse the live schedule. Fall back to the snapshot if either step fails."""
    try:
        return parse_course_schedule(fetch_schedule_html()), "live"
    except (URLError, OSError, ValueError):
        return load_snapshot(), "snapshot"


def import_course_schedule(database: Path) -> tuple[int, str]:
    """Save schedule tasks. A live read may update published dates but keeps a student's edit."""
    records, mode = read_course_schedule()
    return import_records(database, records, refresh_dates=mode == "live"), mode


def import_sample_inbox(database: Path) -> int:
    """Parse the sample messages and add only sources that are new."""
    records = [parse_email_task(*message) for message in SAMPLE_INBOX]
    return import_records(database, [record for record in records if record is not None])


def gmail_records(session, database: Path) -> tuple[list[dict], int]:
    """Read matching Gmail messages, parse every deadline sentence, and drop saved duplicates."""
    messages = read_messages(session)
    records = [record for message in messages for record in message_records(*message)]
    return new_records(records, list_tasks(database)), len(messages)


def import_gmail(credentials, database: Path) -> tuple[int, int]:
    """Return (tasks added, messages read)."""
    from google.auth.transport.requests import AuthorizedSession

    with AuthorizedSession(credentials) as session:
        records, scanned = gmail_records(session, database)
    return import_records(database, records), scanned
