"""Source links, task deletion, and in-app reminders (the proposal's source link, edit/delete, and reminder items)."""

import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from secretary.agent.planner import build_plan
from secretary.pipeline import import_sample_inbox
from secretary.processing.email_parser import gmail_link, message_records
from secretary.storage.task_store import (
    delete_task,
    import_records,
    list_tasks,
    resolve_plan,
    save_manual_task,
)

APP = str(Path(__file__).resolve().parents[1] / "app.py")


class SourceLinkTest(unittest.TestCase):
    def test_gmail_tasks_link_to_the_original_email(self):
        [record] = message_records("18f2a", "Student Secretary Test - HW", "HW 4 is due 2026-12-10.")
        self.assertEqual(record["source_url"], "https://mail.google.com/mail/u/0/#all/18f2a")

    def test_link_opens_the_signed_in_mailbox(self):
        self.assertEqual(
            gmail_link("18f2a", "4995student@gmail.com"),
            "https://mail.google.com/mail/?authuser=4995student@gmail.com#all/18f2a",
        )


class DeleteTaskTest(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.database = Path(folder) / "tasks.sqlite3"
        import_sample_inbox(self.database)

    def titles(self):
        return [task["title"] for task in list_tasks(self.database)]

    def source_id(self, title):
        return next(task["source_id"] for task in list_tasks(self.database) if task["title"] == title)

    def test_deleted_task_leaves_every_view_and_stays_deleted_after_reimport(self):
        self.assertTrue(delete_task(self.database, self.source_id("Databases Reading")))
        self.assertNotIn("Databases Reading", self.titles())
        self.assertNotIn("Databases Reading", [t["title"] for t in list_tasks(self.database, "this_month")])
        import_sample_inbox(self.database)
        self.assertNotIn("Databases Reading", self.titles())

    def test_deleting_twice_reports_nothing_deleted(self):
        source_id = self.source_id("Databases Reading")
        self.assertTrue(delete_task(self.database, source_id))
        self.assertFalse(delete_task(self.database, source_id))

    def test_adding_a_deleted_chat_task_again_brings_it_back(self):
        save_manual_task(self.database, "Quiz", date(2026, 12, 11))
        delete_task(self.database, self.source_id("Quiz"))
        self.assertEqual(save_manual_task(self.database, "Quiz", date(2026, 12, 11))["status"], "created")
        self.assertIn("Quiz", self.titles())

    def test_deleting_a_planned_task_makes_the_draft_stale(self):
        draft = build_plan(self.database, 120, None, None, None)
        self.assertEqual(draft["status"], "draft")
        delete_task(self.database, self.source_id("Linear Algebra Problem Set"))
        self.assertEqual(resolve_plan(self.database, draft["plan_id"], approve=True), "stale")

    def test_import_still_skips_a_deleted_gmail_task(self):
        records = message_records("m1", "Student Secretary Test", "HW 4 is due 2026-12-10.")
        import_records(self.database, records)
        delete_task(self.database, records[0]["source_id"])
        import_records(self.database, records)
        self.assertNotIn("HW 4", self.titles())


class TaskScreenTest(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.database = Path(folder) / "tasks.sqlite3"
        self.enterContext(patch.dict(os.environ, {"STUDENT_SECRETARY_DB": str(self.database)}))

    def page(self):
        return AppTest.from_file(APP, default_timeout=30).run()

    @staticmethod
    def html(at):
        return " ".join(element.proto.body for element in at.get("html"))

    def test_reminder_lists_due_soon_and_overdue_tasks(self):
        save_manual_task(self.database, "Lab report", date(2026, 12, 5))  # tomorrow
        save_manual_task(self.database, "Old essay", date(2026, 12, 1))  # overdue
        text = self.html(self.page())
        self.assertIn("Due soon:</b> Lab report (tomorrow)", text)
        self.assertIn("Overdue:</b> Old essay", text)

    def test_first_run_points_to_the_imports(self):
        at = self.page()
        self.assertIn("Start here:", self.html(at))
        course = next(b for b in at.button if b.label == "Import course schedule")
        self.assertEqual(course.proto.type, "primary")

    def test_start_banner_leaves_once_tasks_exist(self):
        save_manual_task(self.database, "Final paper", date(2026, 12, 14))
        at = self.page()
        self.assertNotIn("Start here:", self.html(at))
        course = next(b for b in at.button if b.label == "Import course schedule")
        self.assertEqual(course.proto.type, "secondary")

    def test_chat_with_no_saved_tasks_suggests_importing(self):
        from types import SimpleNamespace
        reply = SimpleNamespace(text="You have no tasks due this week.", lookup=None, creation=None,
                                planning=None, check=None)
        with patch("secretary.agent.secretary_agent.answer_question", return_value=reply):
            at = self.page()
            at.chat_input[0].set_value("What is due this week?").run()
        self.assertTrue(any("You have no saved tasks yet" in m.value for m in at.markdown))

    def test_no_reminder_when_nothing_is_close(self):
        save_manual_task(self.database, "Final paper", date(2026, 12, 14))
        self.assertNotIn("Due soon", self.html(self.page()))

    def test_delete_asks_once_more_then_removes_the_task(self):
        save_manual_task(self.database, "Lab report", date(2026, 12, 5))
        source_id = list_tasks(self.database)[0]["source_id"]
        at = self.page()
        at.button(key=f"delete-{source_id}").click().run()
        self.assertEqual([task["title"] for task in list_tasks(self.database)], ["Lab report"])
        at.button(key=f"delete-yes-{source_id}").click().run()
        self.assertEqual(list_tasks(self.database), [])
