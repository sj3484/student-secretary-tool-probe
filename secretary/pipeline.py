"""Course schedule import and shared helpers.

Email (Gmail or the sample inbox) goes through the agent workflow in `secretary.agent`: the agent calls
list_gmail_messages → extract_action_items → upsert_task. The public course schedule is the proposal's
Canvas fallback ("manual import" of a course calendar), so it is imported directly with the same merge
step: a repeated notice never makes a second task and a "moved to" notice updates the saved deadline.
"""

from datetime import date
from pathlib import Path
from urllib.error import URLError

from secretary.processing.dedupe import apply_corrections, merge_records
from secretary.processing.schedule_parser import parse_course_schedule
from secretary.sources.course_schedule import fetch_schedule_html, load_snapshot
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


def import_sample_inbox(database: Path) -> int:
    """Sync the sample inbox with the workflow's tools and the rule parser, without a model. Returns
    the tasks added or updated. Used by tests and offline demos."""
    from secretary.agent.secretary_agent import sync_mailbox
    from secretary.agent.tools import Mailbox

    report = sync_mailbox(database, Mailbox("sample"), model=None, extract_model=None).report
    return report["added"] + report["updated"]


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
