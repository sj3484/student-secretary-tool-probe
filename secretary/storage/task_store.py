"""Layer 3 · Storage: SQLite tables for tasks (with their source) and study plans (with task snapshots)."""

import json
import re
import sqlite3
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from typing import Literal

from secretary.config import (
    DEFAULT_START,
    DEMO_DATE,
    MAX_DAILY_STUDY_MINUTES,
    MINUTES_PER_TASK,
    STUDY_CATEGORIES,
)
from secretary.processing.courses import assignment_title, clean_course, course_key, display_title, prepare_task, task_course, split_course_title as split_course_title_for_storage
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
    # Steps a student breaks a large task into; the planner schedules the open ones in order.
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS steps (
          id INTEGER PRIMARY KEY,
          source_id TEXT NOT NULL,
          position INTEGER NOT NULL,
          title TEXT NOT NULL,
          minutes INTEGER NOT NULL,
          done INTEGER NOT NULL DEFAULT 0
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
    connection.execute("CREATE TABLE IF NOT EXISTS task_separations (a TEXT NOT NULL, b TEXT NOT NULL, PRIMARY KEY (a, b))")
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
    "course": "TEXT",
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
}
CATEGORIES = ("assignment", "payment", "appointment", "deadline")
RECORD_DEFAULTS = {"course": None, "source_url": None, "category": "assignment", "link": None, "review": None, "extracted_by": "rules",
                   "source_sender": None, "source_received": None, "duplicate_of": None}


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
            [{**RECORD_DEFAULTS, "source_title": record["title"], **prepare_task(record)} for record in records],
        )
        return connection.total_changes


def save_manual_task(path: Path, title: str, due: date, *, course: str | None = None) -> dict:
    """Insert one chat task. A retry with the same title and date is safe."""
    title = " ".join(title.split())
    if not 1 <= len(title) <= 160:
        raise ValueError("Task title must have 1 to 160 characters.")

    course = clean_course(course) or task_course({"title": title})
    deadline = due.isoformat()
    scope = f"{course_key(course)}:" if course else ""
    source_id = f"manual:{deadline}:{scope}{title.casefold()}"
    with closing(open_tasks(path)) as connection, connection:
        # Serialise the duplicate check with the insert across chat turns/sessions.
        connection.execute("BEGIN IMMEDIATE")
        existing = next((row for row in connection.execute(
            "SELECT title, due, course, source_subject FROM tasks WHERE due = ? AND deleted = 0", (deadline,)
        ) if course and title_key(row["title"]) == title_key(title)
            and course_key(task_course(dict(row))) == course_key(course)), None)
        if existing is not None:
            return {"status": "already_exists", **dict(existing)}
        cursor = connection.execute(
            """
            INSERT INTO tasks (source_id, source_subject, excerpt, title, due, course)
            VALUES (?, 'Manual entry', 'Added in chat.', ?, ?, ?)
            ON CONFLICT(source_id) DO UPDATE SET deleted = 0 WHERE deleted = 1 AND duplicate_of IS NULL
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


def period_range(period: Period, today: date = DEMO_DATE) -> tuple[date, date] | None:
    """Start and exclusive end of a period (weeks start on Monday); None for "all"."""
    if period == "all":
        return None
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
    today: date = DEMO_DATE,
    *,
    include_completed: bool = True,
    categories: tuple[str, ...] | None = None,
) -> list[dict]:
    query = (
        "SELECT source_id, source_subject, source_url, excerpt, title, due, completed, category, link, review, "
        "source_title, estimate_minutes, actual_minutes, extracted_by, source_sender, source_received, duplicate_of, course "
        "FROM tasks"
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
    # Retain the task ID so course labels, steps, and duplicate links stay attached.
    # A date set by the student or by a later notice settles any date question; link warnings stay.
    notes = [note for note in split_notes(task.get("review")) if not note.startswith(DATE_NOTES)]
    with closing(open_tasks(path)) as connection, connection:
        result = connection.execute(
            "UPDATE OR IGNORE tasks SET source_id = ?, due = ?, review = ? WHERE source_id = ? AND due IS ?",
            (updated_id, deadline, "; ".join(notes) or None, source_id, task["due"]),
        )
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
    """Everything a plan depends on: each open study task with its estimate and open steps, plus preferences.

    Rows are [source_id, title, due, inputs as JSON]. Any change to them marks a draft stale on confirm.
    """
    rows = connection.execute(
        "SELECT source_id, title, due, estimate_minutes, course FROM tasks WHERE completed = 0 AND deleted = 0 "
        f"AND category IN ({', '.join('?' * len(STUDY_CATEGORIES))})",
        STUDY_CATEGORIES,
    ).fetchall()
    steps = open_steps(connection)
    snapshot = [
        [row["source_id"], row["title"], row["due"],
         json.dumps({"estimate": row["estimate_minutes"], "steps": steps.get(row["source_id"], []),
                     **({"course": row["course"]} if row["course"] else {})})]
        for row in rows
    ]
    snapshot.append(["~preferences", "Study preferences", None, json.dumps(read_preferences(connection), sort_keys=True)])
    return sorted(snapshot, key=lambda row: row[0])


def open_steps(connection: sqlite3.Connection) -> dict[str, list[list]]:
    steps: dict[str, list[list]] = {}
    for row in connection.execute("SELECT source_id, title, minutes FROM steps WHERE done = 0 ORDER BY source_id, position"):
        steps.setdefault(row["source_id"], []).append([row["title"], row["minutes"]])
    return steps


def planning_inputs(path: Path) -> dict:
    """One consistent read of what the planner needs, with the snapshot to save alongside the draft."""
    with closing(open_tasks(path)) as connection:
        query = (
            "SELECT source_id, title, due, category, estimate_minutes, course FROM tasks WHERE completed = 0 AND deleted = 0 "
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
            "tasks": [{**t, "title": display_title(t)} for t in tasks],
            "steps": open_steps(connection),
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
                # A confirmed plan replaces the plan it revises and any confirmed plan for the same days.
                days = plan_days(proposal)
                for row in connection.execute("SELECT id, proposal FROM plans WHERE status = 'confirmed'").fetchall():
                    if row["id"] == proposal.get("replaces_plan_id") or plan_days(json.loads(row["proposal"])) & days:
                        connection.execute("UPDATE plans SET status = 'superseded' WHERE id = ?", (row["id"],))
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


# Steps
def list_steps(path: Path) -> dict[str, list[dict]]:
    with closing(open_tasks(path)) as connection:
        steps: dict[str, list[dict]] = {}
        for row in connection.execute("SELECT id, source_id, title, minutes, done FROM steps ORDER BY source_id, position"):
            steps.setdefault(row["source_id"], []).append(dict(row))
        return steps


def save_steps(path: Path, source_id: str, steps: list[tuple[str, int]]) -> None:
    """Replace a task's steps. A step already checked off stays done if it is kept with the same title."""
    cleaned = []
    for title, minutes in steps:
        title = " ".join(str(title).split())
        if not 1 <= len(title) <= 120:
            raise ValueError("Each step needs a title of 1 to 120 characters.")
        if not 5 <= int(minutes) <= 480:
            raise ValueError("Each step must take 5 to 480 minutes.")
        cleaned.append((title, int(minutes)))
    if len(cleaned) > 20:
        raise ValueError("Use at most 20 steps.")
    with closing(open_tasks(path)) as connection, connection:
        done = {row["title"] for row in connection.execute(
            "SELECT title FROM steps WHERE source_id = ? AND done = 1", (source_id,))}
        connection.execute("DELETE FROM steps WHERE source_id = ?", (source_id,))
        connection.executemany(
            "INSERT INTO steps (source_id, position, title, minutes, done) VALUES (?, ?, ?, ?, ?)",
            [(source_id, index, title, minutes, title in done) for index, (title, minutes) in enumerate(cleaned)],
        )


def set_step_done(path: Path, step_id: int, done: bool) -> bool:
    """Check a step off or reopen it. Returns True when this completed every step, which completes the task."""
    with closing(open_tasks(path)) as connection, connection:
        row = connection.execute("SELECT source_id FROM steps WHERE id = ?", (step_id,)).fetchone()
        if row is None:
            return False
        connection.execute("UPDATE steps SET done = ? WHERE id = ?", (done, step_id))
        remaining = connection.execute(
            "SELECT COUNT(*) FROM steps WHERE source_id = ? AND done = 0", (row["source_id"],)
        ).fetchone()[0]
        if done and remaining == 0:
            connection.execute("UPDATE tasks SET completed = 1 WHERE source_id = ?", (row["source_id"],))
            return True
        return False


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


# Possible duplicates: the student says once whether two senders' same-title tasks are one task.
def resolve_duplicate(path: Path, task: dict, *, same: bool) -> dict:
    """Settle a duplicate, retaining task-level decisions even when no sender is known."""
    with closing(open_tasks(path)) as connection:
        row = connection.execute(
            "SELECT * FROM tasks WHERE source_id = ? AND deleted = 0 AND review IS ?",
            (task["source_id"], task["review"]),
        ).fetchone()
        if row is None:
            return {"status": "changed"}
        other = connection.execute("SELECT * FROM tasks WHERE source_id = ? AND deleted = 0",
                                   (row["duplicate_of"],)).fetchone() if row["duplicate_of"] else None
        pair = answer_pair(dict(row), dict(other)) if other is not None else None
    if same and other is not None:
        result = merge_duplicate_task(path, row["source_id"], other["source_id"], newer_date=True)
        if result["status"] != "merged":
            return {"status": "changed"}
    else:
        notes = [n for n in split_notes(row["review"]) if not n.startswith("Possible duplicate")]
        with closing(open_tasks(path)) as connection, connection:
            connection.execute("UPDATE tasks SET review = ?, duplicate_of = NULL WHERE source_id = ?",
                               ("; ".join(notes) or None, row["source_id"]))
            if other is not None:
                connection.execute("INSERT OR IGNORE INTO task_separations (a, b) VALUES (?, ?)",
                                   tuple(sorted((row["source_id"], other["source_id"]))))
        result = {"status": "kept", "title": row["title"], "due": row["due"]}
    if pair:
        with closing(open_tasks(path)) as connection, connection:
            connection.execute("INSERT INTO sender_answers (a, b, same) VALUES (?, ?, ?) "
                               "ON CONFLICT(a, b) DO UPDATE SET same = excluded.same", (*pair, int(same)))
    return {**result, "remembered": pair}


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


def merge_duplicate_task(path: Path, source_id: str, target_id: str, *, newer_date: bool = False) -> dict:
    """Keep one task and hide its duplicate, preserving completion, steps and both source rows."""
    if source_id == target_id:
        return {"status": "changed"}
    with closing(open_tasks(path)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        rows = {r["source_id"]: dict(r) for r in connection.execute(
            "SELECT * FROM tasks WHERE source_id IN (?, ?) AND deleted = 0", (source_id, target_id))}
        if len(rows) != 2:
            return {"status": "changed"}
        source, target = rows[source_id], rows[target_id]
        courses = course_key(task_course(source)), course_key(task_course(target))
        if all(courses) and courses[0] != courses[1]:
            return {"status": "different_courses"}
        course = task_course(target) or task_course(source)
        due = source["due"] if newer_date and source["due"] and is_newer(source, target) else target["due"] or source["due"]
        notes = [n for n in split_notes(target["review"]) if not n.startswith("Possible duplicate")]
        connection.execute(
            "UPDATE tasks SET completed = ?, course = ?, due = ?, review = ?, duplicate_of = NULL, "
            "estimate_minutes = COALESCE(estimate_minutes, ?), actual_minutes = COALESCE(actual_minutes, ?), "
            "source_url = COALESCE(source_url, ?) WHERE source_id = ?",
            (int(source["completed"] or target["completed"]), course, due, "; ".join(notes) or None,
             source["estimate_minutes"], source["actual_minutes"], source["source_url"], target_id),
        )
        # Keep the deleted source as an import marker; it cannot reappear on a later sync.
        connection.execute("UPDATE tasks SET deleted = 1, duplicate_of = ? WHERE source_id = ?", (target_id, source_id))
        connection.execute("UPDATE tasks SET duplicate_of = ? WHERE duplicate_of = ? AND deleted = 0", (target_id, source_id))
        existing = {r[0] for r in connection.execute("SELECT title FROM steps WHERE source_id = ?", (target_id,))}
        for step in connection.execute("SELECT id, title FROM steps WHERE source_id = ?", (source_id,)).fetchall():
            if step["title"] not in existing:
                connection.execute("UPDATE steps SET source_id = ? WHERE id = ?", (target_id, step["id"]))
                existing.add(step["title"])
        return {"status": "merged", "title": display_title({**target, "course": course}), "due": due}


def set_task_course(path: Path, task: dict, course: str | None) -> bool:
    course = clean_course(course) or ""
    with closing(open_tasks(path)) as connection, connection:
        result = connection.execute("UPDATE tasks SET course = ? WHERE source_id = ? AND deleted = 0 AND course IS ?",
                                    (course, task["source_id"], task.get("course")))
        return result.rowcount == 1


def reconcile_task_duplicates(path: Path) -> dict:
    """Backfill explicit course evidence; merge only same-course, same-date duplicates.

    Unknown courses are never inferred from a matching homework number or date. Ambiguous rows
    remain visible with a per-task confirmation link. No model or external service is called.
    """
    with closing(open_tasks(path)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        apart = {frozenset(r) for r in connection.execute("SELECT a, b FROM task_separations")}
        rows = connection.execute("SELECT * FROM tasks WHERE deleted = 0").fetchall()
        for row in rows:
            task = dict(row)
            course = "" if task.get("course") == "" else task_course(task)
            title = assignment_title(task["title"]) if not split_course_title_for_storage(task["title"])[0] else task["title"]
            if course != task.get("course") or title != task["title"]:
                connection.execute("UPDATE tasks SET course = ?, title = ? WHERE source_id = ?", (course, title, task["source_id"]))
    groups: dict[tuple[str, str, str], list[dict]] = {}
    for task in list_tasks(path):
        if course := course_key(task.get("course")):
            if task["due"]:
                groups.setdefault((course, title_key(task["title"]), task["due"]), []).append(task)
    merged = 0
    for group in groups.values():
        # Prefer an email source for its evidence and link, without losing a completed state.
        group.sort(key=lambda t: (not t["source_id"].startswith("gmail:"), t["source_id"]))
        for task in group[1:]:
            if frozenset((task["source_id"], group[0]["source_id"])) in apart:
                continue
            merged += merge_duplicate_task(path, task["source_id"], group[0]["source_id"])["status"] == "merged"
    tasks = list_tasks(path, include_completed=False)
    by_name: dict[str, list[dict]] = {}
    for task in tasks:
        by_name.setdefault(title_key(task["title"]), []).append(task)
    with closing(open_tasks(path)) as connection, connection:
        apart = {frozenset(r) for r in connection.execute("SELECT a, b FROM task_separations")}
        ambiguous = 0
        for task in tasks:
            other = next((t for t in by_name[title_key(task["title"])] if t["source_id"] != task["source_id"]
                          and frozenset((task["source_id"], t["source_id"])) not in apart
                          and not (task.get("course") and t.get("course")
                                   and course_key(task["course"]) != course_key(t["course"]))), None)
            notes = [n for n in split_notes(task["review"]) if not n.startswith("Possible duplicate")]
            if other:
                notes.append(f"Possible duplicate: {display_title(other)} (due {other['due'] or 'not set'}); confirm the course and task")
                ambiguous += 1
            review, duplicate = "; ".join(notes) or None, other["source_id"] if other else None
            if review != task["review"] or duplicate != task["duplicate_of"]:
                connection.execute("UPDATE tasks SET review = ?, duplicate_of = ? WHERE source_id = ? AND deleted = 0 AND review IS ?",
                                   (review, duplicate, task["source_id"], task["review"]))
    return {"merged": merged, "needs_confirmation": ambiguous}
