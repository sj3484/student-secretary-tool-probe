"""Shared helpers: the merge-and-save step, the sample inbox import, and the Gmail sync window.

Email (Gmail or the sample inbox) is the only data source. It goes through the agent workflow in
`secretary.agent`: the agent calls list_gmail_messages → extract_action_items → upsert_task.
"""

from datetime import date
from pathlib import Path

from secretary.processing.courses import prepare_task
from secretary.processing.dedupe import apply_corrections, merge_records
from secretary.storage.task_store import (
    add_task_note,
    import_records,
    list_tasks,
    load_corrections,
    load_sender_answers,
    update_task_due,
)


def save_merged(database: Path, records: list[dict]) -> int:
    """Merge with saved tasks, save new ones, apply deadline updates. Returns tasks added or updated.

    The student's earlier title and category fixes are applied first, so a corrected task is recognized.
    """
    records = [prepare_task(r) for r in apply_corrections(records, load_corrections(database))]
    saved = list_tasks(database)
    saved_ids = {task["source_id"] for task in saved}
    # Rows already saved under the same source go straight to storage, where they are skipped.
    known = [record for record in records if record["source_id"] in saved_ids]
    notes: list[tuple[dict, str]] = []
    fresh, updates = merge_records(
        [r for r in records if r["source_id"] not in saved_ids], saved, notes, load_sender_answers(database)
    )
    changed = import_records(database, known + fresh)
    changed += sum(update_task_due(database, task, date.fromisoformat(due)) for task, due in updates)
    for task, note in notes:  # After the date updates, which clear older date notes.
        add_task_note(database, task["source_id"], note)
    return changed


def import_sample_inbox(database: Path) -> int:
    """Sync the sample inbox with the workflow's tools and the rule parser, without a model. Returns
    the tasks added or updated. Used by tests and offline demos."""
    from secretary.agent.secretary_agent import sync_mailbox
    from secretary.agent.tools import Mailbox

    report = sync_mailbox(database, Mailbox("sample"), model=None, extract_model=None).report
    return report["added"] + report["updated"]


GMAIL_LOOKBACK_DAYS = 7
MAX_BACKFILL_DAYS = 60  # The earliest date the student can choose for a manual read.


def check_window(now: int) -> int:
    """Always read the last seven days; saved message IDs prevent repeated extraction.

    The last successful check is display metadata, not a lower bound on the next read.
    An unfinished task remains in the database and a completed task stays completed.
    """
    return now - GMAIL_LOOKBACK_DAYS * 86400
