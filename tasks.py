"""Data tier for sample and manually entered tasks."""

import json
import re
import sqlite3
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from typing import Literal

from sample_message import BODY, SUBJECT

DEMO_DATE = date(2026, 12, 4)
Period = Literal["this_week", "next_week", "all"]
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
          due TEXT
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
    return connection


def import_sample_inbox(path: Path) -> int:
    """Parse the sample messages and add only sources that are new."""
    records = []
    for source_id, subject, body in SAMPLE_INBOX:
        match = re.match(r"(?P<title>.+?) is due (?P<deadline>[^.]+)\.", body)
        if match is None:
            continue
        try:
            due = date.fromisoformat(match["deadline"]).isoformat()
        except ValueError:
            due = None
        records.append((source_id, subject, match[0], match["title"], due))

    with closing(open_tasks(path)) as connection, connection:
        connection.executemany(
            """
            INSERT INTO tasks (source_id, source_subject, excerpt, title, due)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(source_id) DO NOTHING
            """,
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


def list_tasks(path: Path, period: Period = "all", today: date = DEMO_DATE) -> list[dict]:
    """Return all tasks, or a week of dated tasks plus the pending review tasks."""
    query = "SELECT source_id, source_subject, excerpt, title, due FROM tasks"
    dates = ()
    if period != "all":
        start = today - timedelta(days=today.weekday())
        if period == "next_week":
            start += timedelta(days=7)
        dates = (start.isoformat(), (start + timedelta(days=7)).isoformat())
        query += " WHERE (due >= ? AND due < ?) OR due IS NULL"
    query += " ORDER BY due IS NULL, due, title"

    with closing(open_tasks(path)) as connection:
        return [dict(row) for row in connection.execute(query, dates)]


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


def save_plan_draft(path: Path, tasks: list[dict], proposal: dict) -> int:
    """Save a proposal and the task values that were used to produce it."""
    with closing(open_tasks(path)) as connection, connection:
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
            rows = connection.execute("SELECT source_id, title, due FROM tasks")
            current = {tuple(row) for row in rows}
            status = "confirmed" if before == current else "stale"
            if status == "stale":
                proposal["changed_tasks"] = sorted({title for _, title, _ in before ^ current})
        connection.execute(
            "UPDATE plans SET status = ?, proposal = ? WHERE id = ?",
            (status, json.dumps(proposal), plan_id),
        )
        return status
