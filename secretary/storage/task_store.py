"""Layer 3 · Storage: SQLite tables for tasks (with their source) and study plans (with task snapshots)."""

import json
import re
import sqlite3
from collections.abc import Iterable
from contextlib import closing
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Literal

from secretary.config import (
    DEFAULT_START,
    current_date,
    MAX_DAILY_STUDY_MINUTES,
    MINUTES_PER_TASK,
    STUDY_CATEGORIES,
)
from secretary.processing.courses import clean_course, course_key, identity, task_course
from secretary.processing.dedupe import answer_pair, correction_key, is_newer, split_notes, title_key

Period = Literal["today", "this_week", "next_week", "this_month", "all"]


def open_tasks(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS tasks (
          source_id TEXT PRIMARY KEY NOT NULL,
          source_subject TEXT NOT NULL,
          excerpt TEXT NOT NULL,
          title TEXT NOT NULL,
          due TEXT,
          source_url TEXT,
          source_due TEXT,
          completed INTEGER NOT NULL DEFAULT 0,
          deleted INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS plans (
          id INTEGER PRIMARY KEY,
          status TEXT NOT NULL DEFAULT 'draft',
          task_snapshot TEXT NOT NULL,
          proposal TEXT NOT NULL
        )
        """
    )
    # Study preferences, one JSON value per key (see PREFERENCE_DEFAULTS).
    connection.execute(
        "CREATE TABLE IF NOT EXISTS preferences (key TEXT PRIMARY KEY NOT NULL, value TEXT NOT NULL)"
    )
    # A student's fix to an imported task, keyed by the normalized title the extractor produced and, when
    # known, the task's course or sender ("homework 3 @ coms4995"), so it is not reused for another course.
    # Later imports of the same notice reuse the fix (see processing.dedupe.apply_corrections).
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS corrections (
          key TEXT PRIMARY KEY NOT NULL,
          title TEXT,
          category TEXT
        )
        """
    )
    # The student's answers to "Possible duplicate": two senders (sorted) teach the same course, or not.
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS sender_answers (
          a TEXT NOT NULL,
          b TEXT NOT NULL,
          same INTEGER NOT NULL,
          PRIMARY KEY (a, b)
        )
        """
    )
    # Every Gmail message the app has read, with what came of it, so a check only processes new mail
    # and the student can see which emails produced no task.
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS seen_messages (
          account TEXT NOT NULL,
          message_id TEXT NOT NULL,
          subject TEXT NOT NULL,
          result TEXT NOT NULL,
          tasks TEXT NOT NULL,
          checked_at INTEGER NOT NULL,
          PRIMARY KEY (account, message_id)
        )
        """
    )
    # When each Gmail account was last checked (Unix seconds). Kept apart from preferences so a check
    # never makes a plan draft stale.
    connection.execute("CREATE TABLE IF NOT EXISTS sync_state (key TEXT PRIMARY KEY NOT NULL, value TEXT NOT NULL)")
    # The activity panel: every tool call the workflow made, what it extracted or saved, and decisions.
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS activity (
          id INTEGER PRIMARY KEY,
          at TEXT NOT NULL,
          kind TEXT NOT NULL,
          text TEXT NOT NULL
        )
        """
    )
    columns = {row["name"] for row in connection.execute("PRAGMA table_info(tasks)")}
    if not set(ADDED_COLUMNS).issubset(columns):
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in connection.execute("PRAGMA table_info(tasks)")}
            for name, definition in ADDED_COLUMNS.items():
                if name not in columns:
                    connection.execute(f"ALTER TABLE tasks ADD COLUMN {name} {definition}")
    return connection


# Columns added after the first version; older databases gain them on open.
ADDED_COLUMNS = {
    "source_url": "TEXT",
    "source_due": "TEXT",
    "completed": "INTEGER NOT NULL DEFAULT 0",
    "deleted": "INTEGER NOT NULL DEFAULT 0",
    "category": "TEXT NOT NULL DEFAULT 'assignment'",  # assignment, payment, appointment, deadline
    "link": "TEXT",  # a link found in the email, such as a payment page
    "review": "TEXT",  # why the student should check this task; NULL means high confidence
    "source_title": "TEXT",  # the title the extractor produced, kept when the student renames the task
    "estimate_minutes": "INTEGER",  # the student's own estimate; NULL means learned or default
    "actual_minutes": "INTEGER",  # how long the task took, entered by the student
    "extracted_by": "TEXT NOT NULL DEFAULT 'rules'",  # rules (regex or schedule parser) or model (Gemini, verified)
    "source_sender": "TEXT",  # an email task's From header; tells one course's notices from another's
    "source_received": "INTEGER",  # when that email arrived (Unix seconds), so the newer notice wins
    "duplicate_of": "TEXT",  # the saved task a "Possible duplicate" note means, until the student answers
    # The course the student gave ("COMS 4995", "Algebra"). NULL: not set, so an email task's subject line is
    # read instead; "": the student cleared it. Existing rows are never rewritten when the column is added.
    "course": "TEXT",
}
CATEGORIES = ("assignment", "payment", "appointment", "deadline")
RECORD_DEFAULTS = {"source_url": None, "category": "assignment", "link": None, "review": None, "extracted_by": "rules",
                   "source_sender": None, "source_received": None, "duplicate_of": None, "course": None}


def import_records(path: Path, records: list[dict]) -> int:
    """Insert new tasks. A row already saved under the same source_id is left as it is."""
    with closing(open_tasks(path)) as connection, connection:
        connection.executemany(
            """
            INSERT INTO tasks (source_id, source_subject, source_url, excerpt, title, due, source_due,
                               category, link, review, source_title, extracted_by, source_sender, source_received,
                               duplicate_of, course)
            VALUES (:source_id, :source_subject, :source_url, :excerpt, :title, :due, :due,
                    :category, :link, :review, :source_title, :extracted_by, :source_sender, :source_received,
                    :duplicate_of, :course)
            ON CONFLICT(source_id) DO NOTHING
            """,
            [{**RECORD_DEFAULTS, "source_title": record["title"], **record} for record in records],
        )
        return connection.total_changes


def manual_id(deadline: str | None, title: str, course: str | None) -> str:
    """A chat task's source_id: its date, its course when known, and its title."""
    scope = f"{course_key(course)}:" if course_key(course) else ""
    return f"manual:{deadline or 'undated'}:{scope}{title.casefold()}"


def save_manual_task(path: Path, title: str, due: date | None, course: str | None = None) -> dict:
    """Insert one chat task; without a date it waits under "Needs details". A retry with the same
    title, course, and date is safe. The same homework of two courses ("Algebra" and "Physics" HW3) is two tasks."""
    title = " ".join(title.split())
    if not 1 <= len(title) <= 160:
        raise ValueError("Task title must have 1 to 160 characters.")
    course = clean_course(course)

    deadline = due.isoformat() if due else None
    source_id = manual_id(deadline, title, course)
    mine = identity({"title": title, "course": course, "source_subject": "Manual entry"})
    with closing(open_tasks(path)) as connection, connection:
        # Serialise the duplicate check with the insert across chat turns/sessions.
        connection.execute("BEGIN IMMEDIATE")
        existing = next((row for row in connection.execute(
            "SELECT title, due, course, source_subject FROM tasks WHERE due IS ? AND deleted = 0", (deadline,)
        ) if identity(dict(row)) == mine), None)
        if existing is not None:
            return {"status": "already_exists", "title": existing["title"], "due": existing["due"]}
        cursor = connection.execute(
            """
            INSERT INTO tasks (source_id, source_subject, excerpt, title, due, course)
            VALUES (?, 'Manual entry', 'Added in chat.', ?, ?, ?)
            ON CONFLICT(source_id) DO UPDATE SET deleted = 0 WHERE deleted = 1
            """,
            (source_id, title, deadline, course),
        )
        saved = connection.execute(
            "SELECT title, due FROM tasks WHERE source_id = ?", (source_id,)
        ).fetchone()
    return {
        "status": "created" if cursor.rowcount == 1 else "already_exists",
        **dict(saved),
    }


def period_range(period: Period, today: date | None = None) -> tuple[date, date] | None:
    """Start and exclusive end of a period (weeks start on Monday); None for "all"."""
    if period == "all":
        return None
    today = today or current_date()
    start = today - timedelta(days=today.weekday())
    end = start + timedelta(days=7)
    if period == "today":
        start, end = today, today + timedelta(days=1)
    elif period == "next_week":
        start, end = end, end + timedelta(days=7)
    elif period == "this_month":
        start = today.replace(day=1)
        end = (start + timedelta(days=32)).replace(day=1)
    return start, end


def list_tasks(
    path: Path,
    period: Period = "all",
    today: date | None = None,
    *,
    include_completed: bool = True,
    categories: tuple[str, ...] | None = None,
) -> list[dict]:
    query = (
        "SELECT source_id, source_subject, source_url, excerpt, title, due, completed, category, link, review, "
        "source_title, estimate_minutes, actual_minutes, extracted_by, source_sender, source_received, duplicate_of, "
        "course FROM tasks"
    )
    filters = ["deleted = 0"]
    dates = ()
    if not include_completed:
        filters.append("completed = 0")
    if categories is not None:
        filters.append(f"category IN ({', '.join('?' * len(categories))})")
        dates = tuple(categories)
    window = period_range(period, today)
    if window is not None:
        start, end = window
        dates += (start.isoformat(), end.isoformat())
        filters.append("((due >= ? AND due < ?) OR due IS NULL)")
    if filters:
        query += " WHERE " + " AND ".join(filters)
    query += " ORDER BY completed, due IS NULL, due, title"

    with closing(open_tasks(path)) as connection:
        return [dict(row) for row in connection.execute(query, dates)]


def set_task_completion(path: Path, source_id: str, completed: bool) -> None:
    with closing(open_tasks(path)) as connection, connection:
        connection.execute(
            "UPDATE tasks SET completed = ? WHERE source_id = ?", (completed, source_id)
        )


def delete_task(path: Path, source_id: str) -> bool:
    """Remove a task from every view. The row is kept as a marker so a re-import does not bring it back."""
    with closing(open_tasks(path)) as connection, connection:
        result = connection.execute(
            "UPDATE tasks SET deleted = 1 WHERE source_id = ? AND deleted = 0", (source_id,)
        )
        return result.rowcount == 1


def deletion_plans(path: Path) -> list[dict]:
    """Active plans available for explicit deletion, including drafts and old confirmed sessions."""
    with closing(open_tasks(path)) as connection:
        return [{**json.loads(row["proposal"]), "id": row["id"], "status": row["status"]}
                for row in connection.execute("SELECT id, status, proposal FROM plans "
                                              "WHERE status IN ('confirmed', 'draft', 'stale') ORDER BY id")]


def _task_deletion_effects(connection: sqlite3.Connection, task_ids: set[str]) -> dict:
    sessions = []
    legacy_warning = False
    for row in connection.execute(
        "SELECT id, task_snapshot, proposal FROM plans WHERE status = 'confirmed' ORDER BY id"
    ):
        proposal = json.loads(row["proposal"])
        historical_tasks = {}
        for source_id, title, due, *_ in json.loads(row["task_snapshot"]):
            if source_id != "~preferences":
                historical_tasks.setdefault((title, due), set()).add(source_id)

        for index, block in enumerate(proposal.get("blocks", [])):
            linked = block.get("task_id")
            if linked:
                if linked not in task_ids:
                    continue
            else:
                matches = historical_tasks.get((block["title"], block.get("due")), set())
                if not matches & task_ids:
                    continue
                if not matches <= task_ids:
                    legacy_warning = True
                    continue
            # Preview a single line of display text without interpreting the title as Markdown.
            title = re.sub(r"([\\`*_\[\]~<>!&:$])", r"\\\1", " ".join(block["title"].split()))
            day = block.get("day", proposal["day"])
            sessions.append({
                "plan_id": row["id"], "index": index, "block": block,
                "label": f"Study: {day} {block['start']}–{block['end']} · {title} · Plan #{row['id']}",
            })
    return {"sessions": sessions, "legacy_warning": legacy_warning}


def task_deletion_effects(path: Path, task_ids: Iterable[str]) -> dict:
    """Preview confirmed sessions removed by these task IDs, in plan ID and block index order."""
    ids = set(task_ids)
    if not ids:
        return {"sessions": [], "legacy_warning": False}
    with closing(open_tasks(path)) as connection:
        return _task_deletion_effects(connection, ids)


def _remove_plan_blocks(proposal: dict, indexes: set[int]) -> str:
    original_day = proposal["day"]
    affected_days = set()
    kept = []
    for index, block in enumerate(proposal["blocks"]):
        if index in indexes:
            affected_days.add(block.get("day", original_day))
        else:
            kept.append(block)
    proposal["blocks"] = kept
    if not kept:
        return "canceled"

    kept_by_day = {}
    for block in kept:
        kept_by_day.setdefault(block.get("day", original_day), []).append(block)
    days = sorted((plan_days(proposal) - affected_days) | kept_by_day.keys())
    proposal["days"], proposal["day"] = days, days[0]
    budgets = proposal["budgets"] = proposal.get("budgets") or {}

    def minutes(clock):
        hour, minute = map(int, clock.split(":"))
        return hour * 60 + minute

    for day in sorted(affected_days):
        blocks = kept_by_day.get(day)
        if blocks:
            budgets[day] = {"start": min(b["start"] for b in blocks),
                            "minutes": sum(minutes(b["end"]) - minutes(b["start"]) for b in blocks)}
        else:
            budgets.pop(day, None)
    return "confirmed"


def delete_selection(path: Path, items: list[dict], *, task_effects: dict | None = None) -> dict:
    """Apply exactly the previewed objects in one transaction, or do nothing if any changed.

    Tasks use the existing deleted marker; plans use canceled. Removing a single calendar study block
    keeps the other blocks and their tasks. Task deletions also require the effects from the preview.
    """
    if not items:
        return {"status": "stale"}
    with closing(open_tasks(path)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        blocks_to_remove = {}
        for item in items:
            before = item["snapshot"]
            if item["kind"] == "task":
                row = connection.execute("SELECT * FROM tasks WHERE source_id = ? AND deleted = 0", (item["id"],)).fetchone()
                if row is None or any(row[key] != value for key, value in before.items()):
                    return {"status": "stale"}
            else:
                row = connection.execute("SELECT id, status, proposal FROM plans WHERE id = ?", (item["id"],)).fetchone()
                if row is None or row["status"] not in ("confirmed", "draft", "stale"):
                    return {"status": "stale"}
                now = {**json.loads(row["proposal"]), "id": row["id"], "status": row["status"]}
                if now != before:
                    return {"status": "stale"}
                if item["kind"] == "session":
                    if row["status"] != "confirmed" or not 0 <= item["index"] < len(now.get("blocks", [])):
                        return {"status": "stale"}
                    blocks_to_remove.setdefault(item["id"], set()).add(item["index"])
        task_ids = {i["id"] for i in items if i["kind"] == "task"}
        plan_ids = {i["id"] for i in items if i["kind"] == "plan"}
        if task_ids:
            effects = _task_deletion_effects(connection, task_ids)
            if effects != task_effects:
                return {"status": "stale"}
            for session in effects["sessions"]:
                blocks_to_remove.setdefault(session["plan_id"], set()).add(session["index"])

        for plan_id in plan_ids:
            connection.execute("UPDATE plans SET status = 'canceled' WHERE id = ?", (plan_id,))
        for plan_id, indexes in blocks_to_remove.items():
            if plan_id not in plan_ids:
                row = connection.execute("SELECT proposal FROM plans WHERE id = ?", (plan_id,)).fetchone()
                proposal = json.loads(row["proposal"])
                status = _remove_plan_blocks(proposal, indexes)
                connection.execute("UPDATE plans SET status = ?, proposal = ? WHERE id = ?",
                                   (status, json.dumps(proposal), plan_id))
        for source_id in task_ids:
            connection.execute("UPDATE tasks SET deleted = 1 WHERE source_id = ?", (source_id,))
    return {"status": "deleted"}


def edit_plan_block(path: Path, plan_id: int, index: int, before: dict, *, start: str | None = None,
                    end: str | None = None, remove: bool = False, now: datetime | None = None) -> dict:
    """Change one confirmed study block by hand: new start and end the same day, or remove it.

    `before` is the block as the student saw it; if it changed since, nothing is written ("stale").
    Returns {"status": "saved" | "removed" | "stale" | "invalid", "reason"?}.
    """
    def minutes(clock: str) -> int:
        hour, minute = map(int, clock.split(":"))
        return hour * 60 + minute

    with closing(open_tasks(path)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute("SELECT status, proposal FROM plans WHERE id = ?", (plan_id,)).fetchone()
        if row is None or row["status"] != "confirmed":
            return {"status": "stale"}
        proposal = json.loads(row["proposal"])
        blocks = proposal.get("blocks", [])
        if not 0 <= index < len(blocks) or {**blocks[index], "day": blocks[index].get("day", proposal["day"])} != before:
            return {"status": "stale"}
        if remove:
            status = _remove_plan_blocks(proposal, {index})
            connection.execute("UPDATE plans SET status = ?, proposal = ? WHERE id = ?",
                               (status, json.dumps(proposal), plan_id))
            return {"status": "removed"}
        if not all(re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", t or "") for t in (start, end)):
            return {"status": "invalid", "reason": "Use HH:MM times, like 14:00."}
        if minutes(end) <= minutes(start):
            return {"status": "invalid", "reason": "The end must be after the start, on the same day."}
        if minutes(end) - minutes(start) < 15:
            return {"status": "invalid", "reason": "A study block must be at least 15 minutes."}
        day = before["day"]
        if now is not None and datetime.combine(date.fromisoformat(day), time.fromisoformat(start)) < now:
            return {"status": "invalid", "reason": f"{start} on {day} has already passed."}
        for other_plan in connection.execute("SELECT id, proposal FROM plans WHERE status = 'confirmed'"):
            other = json.loads(other_plan["proposal"])
            for other_index, block in enumerate(other.get("blocks", [])):
                if other_plan["id"] == plan_id and other_index == index:
                    continue
                if block.get("day", other["day"]) == day and block["start"] < end and block["end"] > start:
                    return {"status": "invalid",
                            "reason": f"It overlaps {block['title']} ({block['start']}–{block['end']})."}
        blocks[index] = {**blocks[index], "start": start, "end": end}
        blocks.sort(key=lambda b: (b.get("day", proposal["day"]), b["start"]))
        day_blocks = [b for b in blocks if b.get("day", proposal["day"]) == day]
        budgets = proposal["budgets"] = proposal.get("budgets") or {}
        budgets[day] = {"start": min(b["start"] for b in day_blocks),
                        "minutes": sum(minutes(b["end"]) - minutes(b["start"]) for b in day_blocks)}
        proposal["edited"] = True
        connection.execute("UPDATE plans SET proposal = ? WHERE id = ?", (json.dumps(proposal), plan_id))
    return {"status": "saved"}


def confirmed_plans(path: Path) -> list[dict]:
    with closing(open_tasks(path)) as connection:
        rows = connection.execute(
            "SELECT id, task_snapshot, proposal FROM plans WHERE status = 'confirmed' ORDER BY id DESC LIMIT 14"
        )
        return [
            {**json.loads(row["proposal"]), "id": row["id"], "snapshot": json.loads(row["task_snapshot"])}
            for row in rows
        ]


def get_plan(path: Path, plan_id: int) -> dict | None:
    with closing(open_tasks(path)) as connection:
        row = connection.execute("SELECT id, status, proposal FROM plans WHERE id = ?", (plan_id,)).fetchone()
    return None if row is None else {"id": row["id"], "status": row["status"], **json.loads(row["proposal"])}


def update_task_due(path: Path, task: dict, due: date) -> bool:
    """Apply a deadline edit if the task still has the displayed value."""
    deadline = due.isoformat()
    source_id = task["source_id"]
    updated_id = source_id
    if source_id.startswith("manual:"):
        updated_id = manual_id(deadline, task["title"], task.get("course"))
    # A date set by the student or by a later notice settles any date question; link warnings stay.
    notes = [note for note in split_notes(task.get("review")) if not note.startswith(DATE_NOTES)]
    with closing(open_tasks(path)) as connection, connection:
        result = connection.execute(
            "UPDATE OR IGNORE tasks SET source_id = ?, due = ?, review = ? WHERE source_id = ? AND due IS ?",
            (updated_id, deadline, "; ".join(notes) or None, source_id, task["due"]),
        )
        if result.rowcount == 1 and updated_id != source_id:
            # Keep the link under its new ID, including for older blocks resolved from the snapshot.
            # Keep the historical title and due date so the plan can still detect deadline changes.
            for row in connection.execute(
                "SELECT id, task_snapshot, proposal FROM plans WHERE status = 'confirmed'"
            ).fetchall():
                proposal = json.loads(row["proposal"])
                snapshot = json.loads(row["task_snapshot"])
                linked = [block for block in proposal.get("blocks", []) if block.get("task_id") == source_id]
                historical = [task_row for task_row in snapshot if task_row[0] == source_id]
                if linked or historical:
                    for block in linked:
                        block["task_id"] = updated_id
                    for task_row in historical:
                        task_row[0] = updated_id
                    connection.execute("UPDATE plans SET task_snapshot = ?, proposal = ? WHERE id = ?",
                                       (json.dumps(snapshot), json.dumps(proposal), row["id"]))
        return result.rowcount == 1


DATE_NOTES = ("Relative date", "Invalid date", "Unclear date", "Time ", "Invalid time",
              "Date changed", "Date may have changed", "Possible duplicate")


def add_task_note(path: Path, source_id: str, note: str) -> bool:
    """Flag a saved task for the student to check (a later notice changed or may change its date)."""
    with closing(open_tasks(path)) as connection, connection:
        row = connection.execute("SELECT review FROM tasks WHERE source_id = ?", (source_id,)).fetchone()
        if row is None:
            return False
        notes = [n for n in split_notes(row["review"]) if n != note]
        connection.execute("UPDATE tasks SET review = ? WHERE source_id = ?", ("; ".join([*notes, note]), source_id))
        return True


def study_snapshot(connection: sqlite3.Connection) -> list[list]:
    """Everything a plan depends on: each open study task with its estimate, plus preferences.

    Rows are [source_id, title, due, inputs as JSON]. Any change to them marks a draft stale on confirm.
    """
    rows = connection.execute(
        "SELECT source_id, title, due, estimate_minutes FROM tasks WHERE completed = 0 AND deleted = 0 "
        f"AND category IN ({', '.join('?' * len(STUDY_CATEGORIES))})",
        STUDY_CATEGORIES,
    ).fetchall()
    # Keep the legacy empty steps field so unchanged older drafts remain approvable.
    snapshot = [
        [row["source_id"], row["title"], row["due"],
         json.dumps({"estimate": row["estimate_minutes"], "steps": []})]
        for row in rows
    ]
    snapshot.append(["~preferences", "Study preferences", None, json.dumps(read_preferences(connection), sort_keys=True)])
    return sorted(snapshot, key=lambda row: row[0])


def planning_inputs(path: Path) -> dict:
    """One consistent read of what the planner needs, with the snapshot to save alongside the draft."""
    with closing(open_tasks(path)) as connection:
        query = (
            "SELECT source_id, title, due, category, estimate_minutes FROM tasks WHERE completed = 0 AND deleted = 0 "
            f"AND category IN ({', '.join('?' * len(STUDY_CATEGORIES))}) ORDER BY due IS NULL, due, title"
        )
        tasks = [dict(row) for row in connection.execute(query, STUDY_CATEGORIES)]
        history = [
            dict(row) for row in connection.execute(
                "SELECT category, actual_minutes FROM tasks WHERE completed = 1 AND deleted = 0 "
                "AND actual_minutes IS NOT NULL"
            )
        ]
        return {
            "tasks": tasks,
            "history": history,
            "preferences": read_preferences(connection),
            "snapshot": study_snapshot(connection),
        }


def save_plan_draft(
    path: Path, snapshot: list[list], proposal: dict, *, replaces: int | None = None
) -> int | None:
    """Save a proposal and the inputs that were used to produce it.

    A revision (replaces) is saved only while the plan it revises is still stale or confirmed; the
    revised plan stays in force until the student approves the new draft.
    """
    with closing(open_tasks(path)) as connection, connection:
        if replaces is not None:
            connection.execute("BEGIN IMMEDIATE")
            previous = connection.execute("SELECT status FROM plans WHERE id = ?", (replaces,)).fetchone()
            if previous is None or previous["status"] not in ("stale", "confirmed"):
                return None
            if previous["status"] == "stale":  # A stale draft was never in force; its revision replaces it now.
                connection.execute("UPDATE plans SET status = 'superseded' WHERE id = ?", (replaces,))
        # Only one draft waits for approval at a time.
        connection.execute("UPDATE plans SET status = 'superseded' WHERE status = 'draft'")
        result = connection.execute(
            "INSERT INTO plans (task_snapshot, proposal) VALUES (?, ?)",
            (json.dumps(snapshot), json.dumps(proposal)),
        )
        return result.lastrowid


def plan_days(proposal: dict) -> set[str]:
    return set(proposal.get("days") or [proposal["day"]])


def overlaps_in(connection: sqlite3.Connection, proposal: dict) -> list[dict]:
    """Confirmed plans that share days with this proposal (other than a plan it revises): which days, how
    many study blocks there would be replaced, and which of the proposal's tasks those plans also schedule
    on their other days (they would then be studied twice)."""
    days = plan_days(proposal)
    titles = {block["title"] for block in proposal.get("blocks", [])}
    found = []
    for row in connection.execute("SELECT id, proposal FROM plans WHERE status = 'confirmed' ORDER BY id").fetchall():
        if row["id"] == proposal.get("replaces_plan_id"):
            continue
        saved = json.loads(row["proposal"])
        shared = sorted(plan_days(saved) & days)
        if not shared or not saved.get("blocks"):  # An approved "clear this day" plan has nothing left to replace.
            continue
        blocks = saved.get("blocks", [])
        kept = [block for block in blocks if block.get("day", saved["day"]) not in shared]
        found.append({
            "plan_id": row["id"],
            "days": shared,
            "blocks": len(blocks) - len(kept),
            "keeps_days": sorted(plan_days(saved) - set(shared)),
            "repeated": sorted(titles & {block["title"] for block in kept}),
        })
    return found


def plan_overlaps(path: Path, proposal: dict) -> list[dict]:
    with closing(open_tasks(path)) as connection:
        return overlaps_in(connection, proposal)


def latest_plan(path: Path) -> dict | None:
    """Read the latest proposal and its persisted status."""
    with closing(open_tasks(path)) as connection:
        row = connection.execute(
            "SELECT id, status, proposal FROM plans ORDER BY id DESC LIMIT 1"
        ).fetchone()
    if row is None:
        return None
    return {"id": row["id"], "status": row["status"], **json.loads(row["proposal"])}


def resolve_plan(path: Path, plan_id: int, *, approve: bool) -> str:
    """Confirm or cancel a draft and check for stale tasks in the same write transaction."""
    with closing(open_tasks(path)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        plan = connection.execute(
            "SELECT status, task_snapshot, proposal FROM plans WHERE id = ?", (plan_id,)
        ).fetchone()
        if plan is None:
            return "missing"
        if plan["status"] != "draft":
            return plan["status"]

        status = "canceled"
        proposal = json.loads(plan["proposal"])
        if approve:
            before = {tuple(row) for row in json.loads(plan["task_snapshot"])}
            current = {tuple(row) for row in study_snapshot(connection)}
            status = "confirmed" if before == current else "stale"
            if status == "confirmed":
                # A confirmed plan replaces the plan it revises. Another confirmed plan loses only the days the
                # two share ("plan tomorrow" over a weekly plan keeps the week's other days); the draft named
                # those days to the student before approval (overlaps_in).
                replaced = proposal.get("replaces_plan_id")
                overlaps = overlaps_in(connection, proposal)
                if replaced is not None:
                    connection.execute(
                        "UPDATE plans SET status = 'superseded' WHERE id = ? AND status = 'confirmed'", (replaced,))
                for overlap in overlaps:
                    row = connection.execute("SELECT proposal FROM plans WHERE id = ?", (overlap["plan_id"],)).fetchone()
                    saved = json.loads(row["proposal"])
                    if not overlap["keeps_days"]:
                        connection.execute("UPDATE plans SET status = 'superseded' WHERE id = ?", (overlap["plan_id"],))
                        continue
                    shared = set(overlap["days"])
                    saved["blocks"] = [b for b in saved.get("blocks", []) if b.get("day", saved["day"]) not in shared]
                    saved["days"] = overlap["keeps_days"]
                    saved["day"] = overlap["keeps_days"][0]
                    if saved.get("budgets"):
                        saved["budgets"] = {d: b for d, b in saved["budgets"].items() if d not in shared}
                    saved.setdefault("trimmed", []).append({"days": overlap["days"], "by_plan_id": plan_id})
                    connection.execute("UPDATE plans SET proposal = ? WHERE id = ?", (json.dumps(saved), overlap["plan_id"]))
                if overlaps:
                    proposal["replaced_days"] = [{"plan_id": o["plan_id"], "days": o["days"],
                                                  "kept": bool(o["keeps_days"])} for o in overlaps]
            if status == "stale":
                proposal["changed_tasks"] = sorted({row[1] for row in before ^ current})
        connection.execute(
            "UPDATE plans SET status = ?, proposal = ? WHERE id = ?",
            (status, json.dumps(proposal), plan_id),
        )
        return status


# Study preferences. The planner applies them instead of asking; the student edits them in the Plan tab.
PREFERENCE_DEFAULTS = {
    "default_start": DEFAULT_START,
    "max_daily_minutes": MAX_DAILY_STUDY_MINUTES,
    "default_task_minutes": MINUTES_PER_TASK,
    # Times the planner never uses: [{"label": "Lunch", "start": "12:00", "end": "13:00", "days": "every day"}]
    "protected": [],
}
PROTECTED_DAYS = ("every day", "weekdays", "weekends", "mon", "tue", "wed", "thu", "fri", "sat", "sun")
CLOCK = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d")


def read_preferences(connection: sqlite3.Connection) -> dict:
    saved = {row["key"]: json.loads(row["value"]) for row in connection.execute("SELECT key, value FROM preferences")}
    return {key: saved.get(key, default) for key, default in PREFERENCE_DEFAULTS.items()}


def load_preferences(path: Path) -> dict:
    with closing(open_tasks(path)) as connection:
        return read_preferences(connection)


def check_preferences(preferences: dict) -> list[str]:
    """Problems that would make the planner misbehave; empty when the preferences can be saved."""
    problems = []
    if not CLOCK.fullmatch(str(preferences["default_start"])):
        problems.append("Default start time must be HH:MM.")
    if not 60 <= int(preferences["max_daily_minutes"]) <= 720:
        problems.append("Daily maximum must be between 1 and 12 hours.")
    if not 15 <= int(preferences["default_task_minutes"]) <= 480:
        problems.append("Default task length must be between 15 and 480 minutes.")
    for window in preferences["protected"]:
        name = window.get("label") or "A protected time"
        if not (CLOCK.fullmatch(str(window.get("start"))) and CLOCK.fullmatch(str(window.get("end")))):
            problems.append(f"{name}: start and end must be HH:MM.")
        elif window["start"] >= window["end"]:
            problems.append(f"{name}: the end must be after the start, on the same day.")
        if window.get("days", "every day") not in PROTECTED_DAYS:
            problems.append(f"{name}: days must be one of {', '.join(PROTECTED_DAYS)}.")
        if len(str(window.get("label", ""))) > 40:
            problems.append(f"{name}: keep the label under 40 characters.")
    return problems


def save_preferences(path: Path, preferences: dict) -> list[str]:
    """Validate and save. Returns the problems found; nothing is saved if there are any."""
    merged = {**PREFERENCE_DEFAULTS, **preferences}
    merged["protected"] = [
        {"label": str(w.get("label") or "Protected").strip()[:40] or "Protected", "start": w.get("start"),
         "end": w.get("end"), "days": w.get("days") or "every day"}
        for w in merged["protected"]
    ]
    problems = check_preferences(merged)
    if problems:
        return problems
    with closing(open_tasks(path)) as connection, connection:
        connection.executemany(
            "INSERT INTO preferences (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            [(key, json.dumps(merged[key])) for key in PREFERENCE_DEFAULTS],
        )
    return []


# Time: the student's estimate and how long a task actually took (used to learn estimates).
def set_task_minutes(path: Path, source_id: str, *, estimate: int | None, actual: int | None) -> None:
    for value in (estimate, actual):
        if value is not None and not 5 <= value <= 1440:
            raise ValueError("Minutes must be between 5 and 1440.")
    with closing(open_tasks(path)) as connection, connection:
        connection.execute(
            "UPDATE tasks SET estimate_minutes = ?, actual_minutes = ? WHERE source_id = ?",
            (estimate, actual, source_id),
        )


def adjust_task_estimate(path: Path, source_id: str, minutes: int, *, relative: bool) -> dict:
    """Atomically edit a saved study estimate; preserve actual time and existing plan proposals."""
    from secretary.agent.planner import estimate as effective_estimate

    with closing(open_tasks(path)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute("SELECT * FROM tasks WHERE source_id = ? AND deleted = 0", (source_id,)).fetchone()
        if row is None:
            return {"status": "missing"}
        task = dict(row)
        if task["completed"]:
            return {"status": "completed"}
        if task["category"] not in STUDY_CATEGORIES:
            return {"status": "not_study"}
        history = [dict(r) for r in connection.execute(
            "SELECT category, actual_minutes FROM tasks WHERE completed = 1 AND deleted = 0 AND actual_minutes IS NOT NULL")]
        before = effective_estimate(task, history, read_preferences(connection))[0]
        if not isinstance(minutes, int) or isinstance(minutes, bool) or minutes <= 0:
            return {"status": "invalid"}
        after = before + minutes if relative else minutes
        if not 5 <= after <= 1440:
            return {"status": "invalid"}
        connection.execute("UPDATE tasks SET estimate_minutes = ? WHERE source_id = ?", (after, source_id))
        return {"status": "updated", "before": before, "after": after}


# Corrections: a student's fix to an imported title or category is reused by later imports.
def correct_task(path: Path, task: dict, *, title: str | None = None, category: str | None = None) -> bool:
    """Apply a title or category fix if the task still shows the values the student saw."""
    if title is not None:
        title = " ".join(title.split())
        if not 1 <= len(title) <= 160:
            raise ValueError("Task title must have 1 to 160 characters.")
    if category is not None and category not in CATEGORIES:
        raise ValueError(f"Category must be one of {', '.join(CATEGORIES)}.")
    new_title = title or task["title"]
    new_category = category or task["category"]
    imported = task["source_subject"] != "Manual entry"
    with closing(open_tasks(path)) as connection, connection:
        result = connection.execute(
            "UPDATE tasks SET title = ?, category = ? WHERE source_id = ? AND title = ? AND category = ?",
            (new_title, new_category, task["source_id"], task["title"], task["category"]),
        )
        if result.rowcount != 1:
            return False
        if imported:
            key = correction_key(task)
            connection.execute(
                """
                INSERT INTO corrections (key, title, category) VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET title = excluded.title, category = excluded.category
                """,
                (key, new_title, new_category),
            )
        return True


def set_task_course(path: Path, task: dict, course: str | None) -> bool:
    """Set or clear a task's course if the task still shows the course the student saw. Clearing stores "",
    so an email task's subject line is no longer read as its course."""
    value = clean_course(course) or ""
    with closing(open_tasks(path)) as connection, connection:
        result = connection.execute(
            "UPDATE tasks SET course = ? WHERE source_id = ? AND deleted = 0 AND course IS ?",
            (value, task["source_id"], task.get("course")),
        )
        return result.rowcount == 1


def known_courses(path: Path) -> tuple[str, ...]:
    """Courses of the saved open tasks, as labels ("Algebra", "COMS 4995"), one per course."""
    labels: dict[str, str] = {}
    for task in list_tasks(path, include_completed=False):
        if course := task_course(task):
            labels.setdefault(course_key(course), course)
    return tuple(labels.values())


# Possible duplicates: the student says once whether two senders' same-title tasks are one task.
def resolve_duplicate(path: Path, task: dict, *, same: bool) -> dict:
    """Settle a "Possible duplicate" task and remember the answer for its two senders.

    same=True merges it into the saved task it may repeat: that task keeps the newer email's date and the
    flagged copy is deleted. same=False keeps both and clears the flag. Either way, the two senders are
    remembered (unless one is unknown or a platform), so their later notices are merged or kept apart
    without asking. Returns {"status": "merged" | "kept" | "changed", "title", "due", "remembered"}."""
    with closing(open_tasks(path)) as connection, connection:
        row = connection.execute(
            "SELECT * FROM tasks WHERE source_id = ? AND deleted = 0 AND review IS ?", (task["source_id"], task["review"])
        ).fetchone()
        if row is None:
            return {"status": "changed"}
        other = connection.execute(
            "SELECT * FROM tasks WHERE source_id = ? AND deleted = 0", (row["duplicate_of"],)
        ).fetchone() if row["duplicate_of"] else None
        pair = answer_pair(dict(row), dict(other)) if other is not None else None
        if pair:
            connection.execute(
                "INSERT INTO sender_answers (a, b, same) VALUES (?, ?, ?) "
                "ON CONFLICT(a, b) DO UPDATE SET same = excluded.same",
                (*pair, int(same)),
            )
        if same and other is not None:
            due = row["due"] if row["due"] and is_newer(dict(row), dict(other)) else other["due"] or row["due"]
            connection.execute("UPDATE tasks SET due = ? WHERE source_id = ?", (due, other["source_id"]))
            connection.execute("UPDATE tasks SET deleted = 1 WHERE source_id = ?", (row["source_id"],))
            return {"status": "merged", "title": other["title"], "due": due, "remembered": pair}
        notes = [n for n in split_notes(row["review"]) if not n.startswith("Possible duplicate")]
        connection.execute(
            "UPDATE tasks SET review = ?, duplicate_of = NULL WHERE source_id = ?",
            ("; ".join(notes) or None, row["source_id"]),
        )
        return {"status": "kept", "title": row["title"], "due": row["due"], "remembered": pair}


def load_sender_answers(path: Path) -> dict[tuple[str, str], bool]:
    with closing(open_tasks(path)) as connection:
        return {(r["a"], r["b"]): bool(r["same"]) for r in connection.execute("SELECT a, b, same FROM sender_answers")}


def forget_sender_answer(path: Path, a: str, b: str) -> bool:
    with closing(open_tasks(path)) as connection, connection:
        return connection.execute("DELETE FROM sender_answers WHERE a = ? AND b = ?", (a, b)).rowcount == 1


def load_corrections(path: Path) -> dict[str, dict]:
    with closing(open_tasks(path)) as connection:
        return {
            row["key"]: {"title": row["title"], "category": row["category"]}
            for row in connection.execute("SELECT key, title, category FROM corrections")
        }


# Gmail checks
def seen_message_ids(path: Path, account: str) -> set[str]:
    with closing(open_tasks(path)) as connection:
        return {row["message_id"] for row in connection.execute(
            "SELECT message_id FROM seen_messages WHERE account = ?", (account,))}


def record_seen(path: Path, account: str, results: list[dict], checked_at: int) -> None:
    """Record the emails a sync finished. One marked retry (the model failed and the rules read it) is left
    out, so the next sync reads it with the model again; tasks already saved from it are not duplicated."""
    results = [r for r in results if not r.get("retry")]
    with closing(open_tasks(path)) as connection, connection:
        connection.executemany(
            """
            INSERT INTO seen_messages (account, message_id, subject, result, tasks, checked_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(account, message_id) DO NOTHING
            """,
            [(account, r["id"], r["subject"], r["result"], json.dumps(r["tasks"]), checked_at) for r in results],
        )


def last_gmail_check(path: Path, account: str) -> int | None:
    with closing(open_tasks(path)) as connection:
        row = connection.execute("SELECT value FROM sync_state WHERE key = ?", (f"gmail:{account}",)).fetchone()
    return int(row["value"]) if row else None


def set_gmail_check(path: Path, account: str, checked_at: int) -> None:
    with closing(open_tasks(path)) as connection, connection:
        connection.execute(
            "INSERT INTO sync_state (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (f"gmail:{account}", str(checked_at)),
        )


# Activity panel
def log_activity(path: Path, entries: list[tuple[str, str]]) -> None:
    """Append (kind, text) rows: kind is a tool name, "approval", "import", or "app"."""
    from datetime import datetime

    stamp = datetime.now().strftime("%H:%M:%S")
    with closing(open_tasks(path)) as connection, connection:
        connection.executemany(
            "INSERT INTO activity (at, kind, text) VALUES (?, ?, ?)", [(stamp, kind, text) for kind, text in entries]
        )


def recent_activity(path: Path, limit: int = 200) -> list[dict]:
    with closing(open_tasks(path)) as connection:
        return [dict(row) for row in connection.execute(
            "SELECT id, at, kind, text FROM activity ORDER BY id DESC LIMIT ?", (limit,))]


def normalize_task_reviews(path: Path) -> int:
    """Repair legacy duplicated review fragments without changing any task facts or decisions."""
    changed = 0
    with closing(open_tasks(path)) as connection, connection:
        rows = connection.execute("SELECT source_id, review FROM tasks WHERE review IS NOT NULL").fetchall()
        for row in rows:
            review = "; ".join(split_notes(row["review"])) or None
            if review != row["review"]:
                changed += connection.execute(
                    "UPDATE tasks SET review = ? WHERE source_id = ? AND review IS ?",
                    (review, row["source_id"], row["review"]),
                ).rowcount
    return changed
