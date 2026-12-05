"""Proposal section 6, scenario by scenario.

The labeled-set targets (recall, precision, explicit dates, source links) are checked in
test_release.test_benchmark_targets. This file tests the named scenarios and the full path
from input to dashboard, reminder, and revised plan.
"""

import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, patch

from pydantic_ai.exceptions import ModelHTTPError, UsageLimitExceeded
from streamlit.testing.v1 import AppTest

from secretary.agent.planner import build_plan, replan_stale
from secretary.pipeline import import_course_schedule, import_sample_inbox, save_merged
from secretary.processing.dates import parse_deadline
from secretary.processing.email_parser import extract_tasks, link_problem, message_records
from secretary.storage.task_store import latest_plan, list_tasks, resolve_plan

APP = str(Path(__file__).resolve().parents[1] / "app.py")


class Database(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.database = Path(folder) / "tasks.sqlite3"

    def receive(self, message_id: str, body: str, subject: str = "Student Secretary Test") -> int:
        """Import one Gmail message through the real merge path."""
        return save_merged(self.database, message_records(message_id, subject, body))

    def tasks(self) -> dict[str, dict]:
        return {task["title"]: task for task in list_tasks(self.database)}


class DuplicateAnnouncementTest(Database):
    def test_the_same_notice_twice_makes_one_task(self):
        self.assertEqual(self.receive("m1", "Lab 6 is due December 9."), 1)
        self.assertEqual(self.receive("m2", "Reminder: Lab 6 is due December 9."), 0)
        self.assertEqual(list(self.tasks()), ["Lab 6"])

    def test_abbreviated_title_is_the_same_task(self):
        self.receive("m1", "HW 4 is due December 10.")
        self.receive("m2", "Homework 4 is due December 10.")
        self.assertEqual(len(list_tasks(self.database)), 1)

    def test_course_schedule_and_email_agree_on_one_task(self):
        import_sample_inbox(self.database)  # "Homework 3 is due next week."
        with patch("secretary.pipeline.fetch_schedule_html", side_effect=OSError):
            import_course_schedule(self.database)  # snapshot has "HW 3" due 2026-11-02
        homework = [t for t in list_tasks(self.database) if t["title"] in ("HW 3", "Homework 3")]
        self.assertEqual([(t["title"], t["due"]) for t in homework], [("Homework 3", "2026-11-02")])


class VagueAndChangedDeadlineTest(Database):
    def test_vague_date_waits_for_review_then_a_clear_notice_fills_it(self):
        self.receive("m1", "Homework 3 is due next week.")
        task = self.tasks()["Homework 3"]
        self.assertIsNone(task["due"])
        self.assertIn("Relative date", task["review"])
        self.assertEqual(self.receive("m2", "Homework 3 is due December 10."), 1)
        task = self.tasks()["Homework 3"]
        self.assertEqual((task["due"], task["review"]), ("2026-12-10", None))
        self.assertEqual(len(list_tasks(self.database)), 1)

    def test_moved_deadline_updates_the_task_instead_of_adding_one(self):
        self.receive("m1", "Essay 2 is due December 11.")
        self.receive("m2", "Essay 2 was moved to December 15.")
        self.assertEqual([(t["title"], t["due"]) for t in list_tasks(self.database)], [("Essay 2", "2026-12-15")])

    def test_a_different_date_without_moved_to_does_not_overwrite(self):
        self.receive("m1", "Essay 2 is due December 11.")
        self.receive("m2", "Essay 2 is due December 20.")
        self.assertEqual(self.tasks()["Essay 2"]["due"], "2026-12-11")


class TimeZoneTest(unittest.TestCase):
    def test_deadlines_are_converted_to_the_students_zone(self):
        cases = {
            "December 9 at 11:59 PM PT": date(2026, 12, 10),   # 2:59 AM Eastern the next day
            "December 12 at 8:00 am Beijing time": date(2026, 12, 11),
            "December 8 at 11:59 pm UTC": date(2026, 12, 8),
            "Friday, December 11, 2026 at 9 a.m. CST": date(2026, 12, 11),
            "2026-12-07T02:30:00Z": date(2026, 12, 6),
            "December 10 at 3:00 pm ET": date(2026, 12, 10),
            "December 10": date(2026, 12, 10),
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(parse_deadline(text), (expected, None))

    def test_a_time_without_a_zone_is_flagged_not_guessed(self):
        due, reason = parse_deadline("2026-12-10T18:00:00")
        self.assertIsNone(due)
        self.assertIn("no time zone", reason)


class PaymentLinkTest(unittest.TestCase):
    def test_missing_and_suspicious_payment_links_are_flagged(self):
        flagged = {
            "Your lab fee is due December 11.": "No payment link",
            "Pay your housing deposit by Dec 12 at http://columbia.edu/pay.": "not secure",
            "Your balance is due December 18. Pay at https://columbia-bursar.net/pay.": "imitates",
            "Your fine is due December 20. Pay at https://bit.ly/x1.": "shortened",
            "Your parking invoice is due December 10. Pay at https://203.0.113.7/pay.": "IP address",
            "Your tuition is due December 15. Pay at https://pay-tuition.com/now.": "not on a school site",
        }
        for text, reason in flagged.items():
            with self.subTest(text=text):
                [task] = extract_tasks("x", "Bursar", text)
                self.assertEqual(task["category"], "payment")
                self.assertIn(reason, task["review"])

    def test_school_payment_link_is_trusted(self):
        [task] = extract_tasks("x", "Bursar", "Your tuition is due December 15. Pay at https://ssol.columbia.edu/pay.")
        self.assertIsNone(task["review"])
        self.assertIsNone(link_problem(task["link"], "payment"))


class SchedulingConflictTest(Database):
    def test_payments_and_appointments_get_no_study_block(self):
        self.receive("m1", "Lab 6 is due December 9.")
        self.receive("m2", "Your tuition is due December 15. Pay at https://ssol.columbia.edu/pay.")
        self.receive("m3", "Advising appointment is scheduled for December 10 at 3:00 pm ET.")
        draft = build_plan(self.database, 180, None, None, None)
        self.assertEqual([block["title"] for block in draft["blocks"]], ["Lab 6"])
        # The plan's snapshot covers study tasks only, so a payment does not make it stale.
        self.assertEqual(resolve_plan(self.database, draft["plan_id"], approve=True), "confirmed")


class ScreenTest(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.database = Path(folder) / "tasks.sqlite3"
        self.enterContext(patch.dict(os.environ, {"STUDENT_SECRETARY_DB": str(self.database)}))

    def page(self, signed_in=False):
        at = AppTest.from_file(APP, default_timeout=30)
        if signed_in:
            at.session_state["gmail_credentials"] = MagicMock(valid=True)
            at.session_state["gmail_account"] = "4995student@gmail.com"
        return at.run()

    @staticmethod
    def text(at):
        return " ".join([e.proto.body for e in at.get("html")] + [m.value for m in at.markdown])

    def import_gmail(self, at, messages):
        with patch("secretary.pipeline.read_messages", return_value=messages), \
                patch("google.auth.transport.requests.AuthorizedSession"):
            next(b for b in at.button if b.label == "Import from Gmail").click().run()
        return at

    def test_full_path_input_dashboard_reminder_revised_plan(self):
        at = self.page(signed_in=True)
        # 1. Input: two course emails arrive through Gmail.
        self.import_gmail(at, [
            ("m1", "Student Secretary Test - Lab", "Lab 6 is due December 5. Essay 2 is due December 11."),
        ])
        # 2. Dashboard: both tasks are listed with their source.
        page = self.text(at)
        self.assertIn("Lab 6", page)
        self.assertIn("Essay 2", page)
        self.assertIn("Gmail", page)
        # 3. Reminder: Lab 6 is due tomorrow.
        self.assertIn("Due soon:</b> Lab 6 (tomorrow)", page)
        # 4. A study plan draft waits for approval.
        draft = build_plan(self.database, 120, None, None, None)
        self.assertEqual(draft["status"], "draft")
        # 5. A new notice moves a deadline the draft used.
        self.import_gmail(at, [("m2", "Student Secretary Test - Essay", "Essay 2 was moved to December 18.")])
        self.assertEqual({t["title"]: t["due"] for t in list_tasks(self.database)}["Essay 2"], "2026-12-18")
        # 6. Confirming now is refused as stale, and the page names the changed task.
        self.assertEqual(resolve_plan(self.database, draft["plan_id"], approve=True), "stale")
        at.run()
        self.assertTrue(any("Essay 2" in w.value for w in at.warning))
        # 7. Replan proposes a revised draft; nothing is confirmed until the student approves it.
        revised = replan_stale(self.database, draft["plan_id"])
        self.assertEqual(revised["status"], "draft")
        self.assertEqual(latest_plan(self.database)["status"], "draft")

    def test_suspicious_link_is_shown_as_text_and_flagged(self):
        save_merged(self.database, message_records(
            "m1", "Bursar", "Your balance is due December 18. Pay at https://columbia-bursar.net/pay."))
        at = self.page()
        self.assertIn("Check before acting", self.text(at))
        self.assertNotIn("Open link from email", [b.label for b in at.get("link_button")])
        self.assertIn("https://columbia-bursar.net/pay", [c.value for c in at.code])

    def test_gmail_unavailable_keeps_saved_tasks(self):
        save_merged(self.database, message_records("m1", "Lab", "Lab 6 is due December 9."))
        at = self.page(signed_in=True)
        with patch("secretary.pipeline.read_messages", side_effect=OSError("network down")), \
                patch("google.auth.transport.requests.AuthorizedSession"):
            next(b for b in at.button if b.label == "Import from Gmail").click().run()
        self.assertIn("Lab 6", self.text(at))
        self.assertTrue(any("Gmail could not be read" in t.value for t in at.toast))

    def test_model_unavailable_keeps_saved_tasks(self):
        save_merged(self.database, message_records("m1", "Lab", "Lab 6 is due December 9."))
        error = ModelHTTPError(status_code=503, model_name="gemini")
        with patch("secretary.agent.secretary_agent.answer_question", side_effect=error):
            at = self.page()
            at.chat_input[0].set_value("What is due this week?").run()
        self.assertIn("The model is unavailable", self.text(at))
        self.assertIn("Lab 6", self.text(at))

    def test_tool_limit_stop_is_not_reported_as_an_outage(self):
        save_merged(self.database, message_records("m1", "Lab", "Lab 6 is due December 9."))
        error = UsageLimitExceeded("The next tool call(s) would exceed the tool_calls_limit of 1 (tool_calls=2)")
        with patch("secretary.agent.secretary_agent.answer_question", side_effect=error):
            at = self.page()
            at.chat_input[0].set_value("My chemistry quiz is due 2026-12-11, right?").run()
        text = self.text(at)
        self.assertNotIn("The model is unavailable", text)
        self.assertIn("stopped without changing anything", text)
        self.assertTrue(any("one tool call per message" in c.value for c in at.caption))
        self.assertEqual([task["title"] for task in list_tasks(self.database)], ["Lab 6"])


if __name__ == "__main__":
    unittest.main()
