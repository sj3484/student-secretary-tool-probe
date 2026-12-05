"""Data tier for sample and manually entered tasks."""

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
