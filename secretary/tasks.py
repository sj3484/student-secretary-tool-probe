"""Data tier for sample and manually entered tasks."""

import json
import re
import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from secretary.sample_message import BODY, SUBJECT

DEMO_DATE = date(2026, 12, 4)
Period = Literal["today", "this_week", "next_week", "this_month", "all"]
SAMPLE_INBOX = (
    (
        "sample-algebra",
        "Linear Algebra course announcement",
        "Linear Algebra Problem Set is due 2026-12-06.",
    ),
    ("sample-homework", SUBJECT, BODY),
    ("sample-reading", "Databases course announcement", "Databases Reading is due 2026-12-09."),
)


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
          completed INTEGER NOT NULL DEFAULT 0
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
    columns = {row["name"] for row in connection.execute("PRAGMA table_info(tasks)")}
    if not {"source_url", "source_due", "completed"}.issubset(columns):
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in connection.execute("PRAGMA table_info(tasks)")}
            if "source_url" not in columns:
                connection.execute("ALTER TABLE tasks ADD COLUMN source_url TEXT")
            if "source_due" not in columns:
                connection.execute("ALTER TABLE tasks ADD COLUMN source_due TEXT")
            if "completed" not in columns:
                connection.execute("ALTER TABLE tasks ADD COLUMN completed INTEGER NOT NULL DEFAULT 0")
    return connection


def parse_email_task(source_id: str, subject: str, body: str) -> dict | None:
    """Convert one sample-course announcement to a pending or dated task."""
    text = " ".join(body.split())
    match = re.search(
        r"(?:^|(?<=[.!?]) )(?P<title>[^.?!]{1,160}?) (?:is due|was moved to) "
        r"(?P<deadline>[^.?!]{1,80})(?=[.!?](?: |$)|$)",
        text,
        flags=re.IGNORECASE,
    )
    if match is None:
        return None
    value = match["deadline"].strip()
    if not re.match(r"\d|(?:this|next) (?:week|month)\b|(?:soon|tomorrow|TBD)\b", value, re.I):
        return None
    try:
        try:
            deadline = date.fromisoformat(value)
        except ValueError:
            timestamp = datetime.fromisoformat(value)
            if timestamp.tzinfo is None:
                raise ValueError("An exact timestamp requires an offset.")
            deadline = timestamp.astimezone(ZoneInfo("America/New_York")).date()
    except ValueError:
        deadline = None
    return {
        "source_id": source_id,
        "source_subject": subject,
        "source_url": None,
        "title": match["title"].strip(),
        "due": deadline.isoformat() if deadline else None,
        "excerpt": f"{match['title'].strip()} {match[0].split(match['title'], 1)[-1].strip()}.",
    }


def import_sample_inbox(path: Path) -> int:
    """Parse the sample messages and add only sources that are new."""
    records = [parse_email_task(*message) for message in SAMPLE_INBOX]
    return import_records(path, [record for record in records if record is not None])


def import_records(path: Path, records: list[dict], *, refresh_dates: bool = False) -> int:
    on_conflict = "DO NOTHING"
    if refresh_dates:
        on_conflict = """
            DO UPDATE SET
              due = CASE WHEN tasks.due IS tasks.source_due THEN excluded.due ELSE tasks.due END,
              source_due = excluded.source_due,
              excerpt = excluded.excerpt
            WHERE tasks.source_due IS NOT excluded.source_due OR tasks.excerpt != excluded.excerpt
        """
    with closing(open_tasks(path)) as connection, connection:
        connection.executemany(
            """
            INSERT INTO tasks (source_id, source_subject, source_url, excerpt, title, due, source_due)
            VALUES (:source_id, :source_subject, :source_url, :excerpt, :title, :due, :due)
            ON CONFLICT(source_id)
            """ + on_conflict,
            records,
        )
        return connection.total_changes


def save_manual_task(path: Path, title: str, due: date) -> dict:
    """Insert one chat task. A retry with the same title and date is safe."""
    title = " ".join(title.split())
    if not 1 <= len(title) <= 160:
        raise ValueError("Task title must have 1 to 160 characters.")

    deadline = due.isoformat()
    source_id = f"manual:{deadline}:{title.casefold()}"
    with closing(open_tasks(path)) as connection, connection:
        cursor = connection.execute(
            """
            INSERT INTO tasks (source_id, source_subject, excerpt, title, due)
            VALUES (?, 'Manual entry', 'Added in chat.', ?, ?)
            ON CONFLICT(source_id) DO NOTHING
            """,
            (source_id, title, deadline),
        )
        saved = connection.execute(
            "SELECT title, due FROM tasks WHERE source_id = ?", (source_id,)
        ).fetchone()
    return {
        "status": "created" if cursor.rowcount == 1 else "already_exists",
        **dict(saved),
    }


def list_tasks(
    path: Path, period: Period = "all", today: date = DEMO_DATE, *, include_completed: bool = True
) -> list[dict]:
    query = "SELECT source_id, source_subject, source_url, excerpt, title, due, completed FROM tasks"
    filters = []
    dates = ()
    if not include_completed:
        filters.append("completed = 0")
    if period != "all":
        start = today - timedelta(days=today.weekday())
        end = start + timedelta(days=7)
        if period == "today":
            start, end = today, today + timedelta(days=1)
        elif period == "next_week":
            start, end = end, end + timedelta(days=7)
        elif period == "this_month":
            start = today.replace(day=1)
            end = (start + timedelta(days=32)).replace(day=1)
        dates = (start.isoformat(), end.isoformat())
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


def confirmed_plans(path: Path) -> list[dict]:
    with closing(open_tasks(path)) as connection:
        rows = connection.execute(
            "SELECT proposal FROM plans WHERE status = 'confirmed' ORDER BY id DESC LIMIT 14"
        )
        return [json.loads(row["proposal"]) for row in rows]


def update_task_due(path: Path, task: dict, due: date) -> bool:
    """Apply a deadline edit if the task still has the displayed value."""
    deadline = due.isoformat()
    source_id = task["source_id"]
    updated_id = source_id
    if source_id.startswith("manual:"):
        updated_id = f"manual:{deadline}:{task['title'].casefold()}"
    with closing(open_tasks(path)) as connection, connection:
        result = connection.execute(
            "UPDATE OR IGNORE tasks SET source_id = ?, due = ? WHERE source_id = ? AND due IS ?",
            (updated_id, deadline, source_id, task["due"]),
        )
        return result.rowcount == 1


def task_snapshot(tasks) -> list[list]:
    return sorted([row["source_id"], row["title"], row["due"]] for row in tasks)


def save_plan_draft(
    path: Path, tasks: list[dict], proposal: dict, *, replaces: int | None = None
) -> int | None:
    """Save a proposal and the task values that were used to produce it."""
    with closing(open_tasks(path)) as connection, connection:
        if replaces is not None:
            connection.execute("BEGIN IMMEDIATE")
            previous = connection.execute(
                "SELECT id, status FROM plans ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if previous is None or previous["id"] != replaces or previous["status"] != "stale":
                return None
        result = connection.execute(
            "INSERT INTO plans (task_snapshot, proposal) VALUES (?, ?)",
            (json.dumps(task_snapshot(tasks)), json.dumps(proposal)),
        )
        return result.lastrowid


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
            rows = connection.execute("SELECT source_id, title, due FROM tasks WHERE completed = 0")
            current = {tuple(row) for row in rows}
            status = "confirmed" if before == current else "stale"
            if status == "confirmed":
                connection.execute(
                    "UPDATE plans SET status = 'superseded' WHERE status = 'confirmed' "
                    "AND json_extract(proposal, '$.day') = ?",
                    (proposal["day"],),
                )
            if status == "stale":
                proposal["changed_tasks"] = sorted({title for _, title, _ in before ^ current})
        connection.execute(
            "UPDATE plans SET status = ?, proposal = ? WHERE id = ?",
            (status, json.dumps(proposal), plan_id),
        )
        return status
