"""Task follow-ups must not trap new questions, and drafts must not hide confirmed sessions."""
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from secretary.agent.guardrails import explicit_due_date
from secretary.agent.planner import make_plan
from secretary.agent.secretary_agent import run_turn
from secretary.storage.task_store import confirmed_plans, import_records, list_tasks, resolve_plan
from tests.helpers import scripted

APP = str(Path(__file__).resolve().parents[1] / "app.py")


def add(title):
    return scripted([("extract_action_items", {"text": title, "source_id": "chat"})],
                    [("upsert_task", {"candidate_id": "c1"})])


class ClearWorkflowTest(unittest.TestCase):
    def setUp(self):
        self.database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"

    def seed(self):
        import_records(self.database, [{"source_id": "original", "title": "Essay", "course": "COMS 4995",
            "source_subject": "[COMS 4995] Essay", "excerpt": "Essay is due December 20.", "due": "2026-12-20"}])

    def test_short_dashed_deadline_is_saved_separately_from_title(self):
        for i, wording in enumerate(("add hw3 to 12-09", "add hw3 due 12-09")):
            with self.subTest(wording=wording):
                self.database = self.database.parent / f"wording-{i}.sqlite3"
                turn = run_turn(wording, self.database, model=add("hw3 due 12-09"), extract_model=None)
                task = list_tasks(self.database)[0]
                self.assertEqual(task["title"], "Hw3")
                self.assertEqual(task["due"], "2026-12-09")
                self.assertEqual(turn.clarify["kind"], "course")
                self.assertNotIn("What is the due date", turn.text)
                self.assertLess(len(turn.text), 200)

    def test_dashed_date_follow_up_does_not_make_a_second_task(self):
        first = run_turn("Add HW3", self.database, model=add("HW3"))
        turn = run_turn("12-09", self.database, pending_title=first.clarify["title"], model=None)
        self.assertEqual(len(list_tasks(self.database)), 1)
        self.assertEqual(list_tasks(self.database)[0]["due"], "2026-12-09")
        self.assertEqual(turn.clarify["kind"], "course")

    def test_short_date_never_matches_an_iso_date_fragment(self):
        self.assertEqual(str(explicit_due_date("2026-12-09")), "2026-12-09")
        self.assertIsNone(explicit_due_date("12-32"))

    def test_new_deadline_question_leaves_pending_course_in_needs_details(self):
        first = run_turn("Add HW3 due Dec 9", self.database, model=add("HW3"))
        before = list_tasks(self.database)
        turn = run_turn("what's the due date of hw3", self.database, pending_course=first.clarify,
                        model=scripted([("retrieve_context", {})]), extract_model=None)
        self.assertIn("2026-12-09", turn.text)
        self.assertNotIn("Please include the department", turn.text)
        self.assertIsNone(turn.clarify)
        self.assertEqual(list_tasks(self.database), before)

    def test_pending_course_does_not_swallow_an_email_request(self):
        first = run_turn("Add HW3 due Dec 9", self.database, model=add("HW3"))
        turn = run_turn("Check my email", self.database, pending_course=first.clarify,
                        model=scripted([("list_gmail_messages", {})]))
        self.assertTrue(turn.workflow.not_connected)
        self.assertNotIn("Please include the department", turn.text)

    def test_bare_course_number_resolves_only_a_unique_known_department(self):
        self.seed()
        first = run_turn("Add HW3 due Dec 9", self.database, model=add("HW3"))
        done = run_turn("4995", self.database, pending_course=first.clarify, model=None)
        self.assertIn("Saved: COMS 4995", done.text)
        self.assertIsNone(done.clarify)

    def test_unknown_bare_number_asks_once_without_guessing(self):
        first = run_turn("Add HW3 due Dec 9", self.database, model=add("HW3"))
        answer = run_turn("4995", self.database, pending_course=first.clarify, model=None)
        self.assertEqual(answer.text, "Please include the department, for example COMS 4995.")
        self.assertIsNotNone(answer.clarify)
        self.assertIsNone(list_tasks(self.database)[0]["course"])

    def test_two_departments_with_same_number_are_not_guessed(self):
        self.seed()
        import_records(self.database, [{"source_id": "other", "title": "Lab 6", "course": "PHYS 4995",
            "source_subject": "[PHYS 4995] Lab 6", "excerpt": "Lab 6 due Dec 20.", "due": "2026-12-20"}])
        first = run_turn("Add HW3 due Dec 9", self.database, model=add("HW3"))
        answer = run_turn("4995", self.database, pending_course=first.clarify, model=None)
        self.assertIsNotNone(answer.clarify)
        self.assertNotIn("Saved:", answer.text)

    def test_current_schedule_remains_visible_with_a_new_draft_and_after_rejection(self):
        self.seed()
        first = make_plan(self.database, "tomorrow", 60, "10:00")
        resolve_plan(self.database, first["plan_id"], approve=True)
        second = make_plan(self.database, "2026-12-06", 60, "10:00")
        resolve_plan(self.database, second["plan_id"], approve=True)
        draft = make_plan(self.database, "tomorrow", 30, "11:00")
        before = confirmed_plans(self.database)
        with patch.dict(os.environ, {"STUDENT_SECRETARY_DB": str(self.database)}):
            app = AppTest.from_file(APP, default_timeout=30).run()
            self.assertFalse(app.exception)
            texts = [m.value for m in app.markdown]
            self.assertLess(texts.index("**Current schedule**"), texts.index("**New draft**"))
            days = " ".join(e.proto.body for e in app.get("html"))
            self.assertIn("Dec 5", days)
            self.assertIn("Dec 6", days)
            self.assertTrue(any(e.label == "Study preferences" for e in app.expander))
            self.assertEqual(app.button(key=f"reject-{draft['plan_id']}").label, "Keep current schedule")
            app.button(key=f"reject-{draft['plan_id']}").click().run()
            self.assertFalse(app.exception)
            self.assertEqual(confirmed_plans(self.database), before)
            self.assertIn("**Current schedule**", [m.value for m in app.markdown])
            self.assertNotIn("**New draft**", [m.value for m in app.markdown])
            replacement = make_plan(self.database, "tomorrow", 30, "11:00")
            app.run()
            app.button(key=f"approve-{replacement['plan_id']}").click().run()
            self.assertFalse(app.exception)
            ids = {p["id"] for p in confirmed_plans(self.database)}
            self.assertIn(second["plan_id"], ids)  # the other day's plan survives replacement
            self.assertIn(replacement["plan_id"], ids)
            self.assertNotIn(first["plan_id"], ids)
            self.assertIn("Dec 6", " ".join(e.proto.body for e in app.get("html")))

    def test_chat_shows_tool_trace_and_does_not_leave_a_stale_course_hint(self):
        with patch.dict(os.environ, {"STUDENT_SECRETARY_DB": str(self.database)}):
            with patch("secretary.agent.secretary_agent.run_turn", side_effect=[
                run_turn("Add HW3 due Dec 9", self.database, model=add("HW3")),
                run_turn("List my tasks", self.database, model=scripted([("retrieve_context", {})])),
            ]):
                app = AppTest.from_file(APP, default_timeout=30).run()
                app.chat_input[0].set_value("Add HW3 due Dec 9").run()
                app.chat_input[0].set_value("List my tasks").run()
                self.assertFalse(app.exception)
                self.assertNotIn("Reply with the course number", app.chat_input[0].placeholder)
                for _ in range(2):
                    captions = [c.value for msg in app.chat_message for c in msg.caption]
                    self.assertTrue(any("retrieve_context" in c for c in captions))
                    self.assertTrue(any("upsert_task" in c for c in captions))
                    app.run()
                    self.assertFalse(app.exception)

    def test_source_count_includes_pending_tasks(self):
        import_records(self.database, [
            {"source_id": "sample-ready", "title": "Ready", "course": "COMS 4995",
             "source_subject": "Course", "excerpt": "Ready due Dec 20.", "due": "2026-12-20"},
            {"source_id": "sample-pending", "title": "Pending", "source_subject": "Course",
             "excerpt": "Pending due Dec 21.", "due": "2026-12-21"},
            {"source_id": "gmail:pending", "title": "Reading group", "source_subject": "Reading group",
             "excerpt": "Reading group soon.", "due": None},
        ])
        with patch.dict(os.environ, {"STUDENT_SECRETARY_DB": str(self.database)}):
            app = AppTest.from_file(APP, default_timeout=30).run()
            self.assertFalse(app.exception)
            html = " ".join(e.proto.body for e in app.get("html"))
            self.assertIn("2 tasks saved in total from the sample inbox · 1 needs details", html)
            self.assertIn("1 task saved in total from Gmail · 1 needs details", html)
            self.assertIn("Needs details (2)", [tab.label for tab in app.tabs])

    def test_task_detail_tabs_are_consistent_for_assignments_and_reminders(self):
        self.seed()
        import_records(self.database, [{"source_id": "reminder", "title": "Quiz 7", "course": "COMS 4995",
            "category": "appointment", "source_subject": "[COMS 4995] Quiz", "excerpt": "Quiz is on December 20.",
            "due": "2026-12-20"}])
        with patch.dict(os.environ, {"STUDENT_SECRETARY_DB": str(self.database)}):
            app = AppTest.from_file(APP, default_timeout=30).run()
            self.assertFalse(app.exception)
            self.assertEqual(sum(t.label == "Time" for t in app.tabs), 2)
            self.assertEqual(sum(t.label == "Correct" for t in app.tabs), 2)
