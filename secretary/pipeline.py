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
from secretary.storage.task_store import (
    import_records,
    list_tasks,
    load_corrections,
    record_seen,
    seen_message_ids,
    set_gmail_check,
    update_task_due,
)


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


FIRST_CHECK_DAYS = 14  # A first check reads this far back.
ASK_AFTER_DAYS = 7  # A longer gap since the last check asks the student how far back to read.
MAX_BACKFILL_DAYS = 60  # The earliest date a student can choose to read from.


def check_window(last_check: int | None, now: int) -> tuple[str, int]:
    """Where the next check starts: ("first", 14 days ago), ("since", last check), or ("ask", last check)
    when the last check is more than 7 days old and the student should choose."""
    if last_check is None:
        return "first", now - FIRST_CHECK_DAYS * 86400
    if now - last_check > ASK_AFTER_DAYS * 86400:
        return "ask", last_check
    return "since", last_check


def process_messages(database: Path, messages: list[tuple[str, str, str]]) -> list[dict]:
    """Parse and save each message on its own, and say what it produced: new tasks, a changed date,
    tasks already saved, or no deadline found."""
    results = []
    for message_id, subject, body in messages:
        records = message_records(message_id, subject, body)
        if not records:
            results.append({"id": message_id, "subject": subject, "result": "no_deadline", "tasks": []})
            continue
        before = {task["source_id"]: task["due"] for task in list_tasks(database)}
        save_merged(database, records)
        after = list_tasks(database)
        added = [task["title"] for task in after if task["source_id"] not in before]
        updated = [task["title"] for task in after if task["source_id"] in before and before[task["source_id"]] != task["due"]]
        if added:
            result, titles = "added", added + updated
        elif updated:
            result, titles = "updated", updated
        else:
            result, titles = "known", [record["title"] for record in records]
        results.append({"id": message_id, "subject": subject, "result": result, "tasks": titles, "added": len(added), "updated": len(updated)})
    return results


def check_gmail_session(session, database: Path, account: str, *, after: int, now: int) -> dict:
    """Read the messages received after `after` that were not read before, save their tasks, and report
    one line per new message."""
    seen = seen_message_ids(database, account)
    stats: dict = {}
    messages = read_messages(session, after=after, skip=seen, stats=stats)
    messages = [message for message in messages if message[0] not in seen]
    results = process_messages(database, messages)
    record_seen(database, account, results, now)
    if not stats.get("more"):
        # With messages left over, the window stays where it was, so the next check continues
        # with the older unread ones (the ones read now are skipped as seen).
        set_gmail_check(database, account, now)
    return {
        "after": after,
        "checked_at": now,
        "messages": results,
        "added": sum(r.get("added", 0) for r in results),
        "updated": sum(r.get("updated", 0) for r in results),
        "no_deadline": sum(r["result"] == "no_deadline" for r in results),
        "more": bool(stats.get("more")),
    }


def check_gmail(credentials, database: Path, account: str, *, after: int, now: int) -> dict:
    from google.auth.transport.requests import AuthorizedSession

    with AuthorizedSession(credentials) as session:
        return check_gmail_session(session, database, account, after=after, now=now)
