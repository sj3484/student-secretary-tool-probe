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

from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.models.function import FunctionModel
from streamlit.testing.v1 import AppTest

from secretary.agent.planner import make_plan
from tests.helpers import scripted
from secretary.pipeline import import_sample_inbox, save_merged
from secretary.processing.dates import parse_deadline
from secretary.processing.email_parser import extract_tasks, link_problem, message_records
from secretary.storage.task_store import confirmed_plans, latest_plan, list_tasks, resolve_plan

APP = str(Path(__file__).resolve().parents[1] / "app.py")


class Database(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.database = Path(folder) / "tasks.sqlite3"

    def receive(self, message_id: str, body: str, subject: str = "Student Secretary Test",
                sender: str = "Prof. Lee <lee@cs.columbia.edu>", received: int | None = None) -> int:
        """Import one Gmail message from a sender through the real merge path."""
        records = [{**r, "source_sender": sender, "source_received": received}
                   for r in message_records(message_id, subject, body)]
        return save_merged(self.database, records)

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

    def test_a_later_email_gives_a_waiting_task_its_date(self):
        import_sample_inbox(self.database)  # "Homework 3 is due next week."
        self.receive("m1", "HW 3 is due November 2.")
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

    def test_a_later_notice_from_the_same_sender_changes_the_date_and_says_so(self):
        self.receive("m1", "Essay 2 is due December 11.", received=100)
        self.receive("m2", "Essay 2 is due December 20.", received=200)
        [essay] = list_tasks(self.database)
        self.assertEqual(essay["due"], "2026-12-20")
        self.assertIn("Date changed by a later notice (was 2026-12-11)", essay["review"])

    def test_an_older_notice_from_the_same_sender_does_not_win(self):
        self.receive("m2", "Essay 2 is due December 20.", received=200)
        self.receive("m1", "Essay 2 is due December 11.", received=100)  # Read later, sent earlier.
        [essay] = list_tasks(self.database)
        self.assertEqual((essay["due"], essay["review"]), ("2026-12-20", None))

    def test_the_same_title_from_another_source_is_kept_and_flagged(self):
        self.receive("m1", "HW 3 is due December 9.", sender="Linear Algebra <linalg@math.columbia.edu>")
        self.receive("m2", "HW 3 is due December 11.", sender="Databases <db@cs.columbia.edu>")
        homework = sorted((t["due"], t["review"] or "") for t in list_tasks(self.database))
        self.assertEqual([due for due, _ in homework], ["2026-12-09", "2026-12-11"])
        self.assertIn("Possible duplicate", homework[1][1])

    def test_a_change_without_a_date_flags_the_saved_task(self):
        self.receive("m1", "HW 4 is due December 10.")
        records = [{"source_id": "gmail:m2:0", "source_subject": "Deadline change", "title": "HW 4", "due": None,
                    "excerpt": "HW 4 has been extended by two days.", "source_sender": "Prof. Lee <lee@cs.columbia.edu>"}]
        save_merged(self.database, records)
        [homework] = list_tasks(self.database)
        self.assertEqual(homework["due"], "2026-12-10")
        self.assertIn("Date may have changed", homework["review"])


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

    def test_a_redirect_is_judged_by_where_it_goes(self):
        # Seen live: Gmail wrapped a look-alike payment link as google.com/url?q=..., and google.com is trusted.
        wrapped = "https://www.google.com/url?q=https://columbia-tuition.example/pay&source=gmail&sa=E"
        self.assertEqual(link_problem(wrapped, "payment"),
                         "Link redirects to columbia-tuition.example: Link imitates a school site (columbia-tuition.example)")
        self.assertIn("shortened", link_problem("https://www.google.com/url?url=https://bit.ly/x1", "payment"))
        self.assertIsNone(link_problem("https://www.google.com/url?q=https://ssol.columbia.edu/pay", "payment"))
        self.assertIsNone(link_problem("https://www.google.com/search?q=tuition", "payment"))
        # A trusted address in the query must not vouch for an untrusted link.
        self.assertIn("not on a school site",
                      link_problem("https://pay-tuition.com/pay?continue=https://ssol.columbia.edu/", "payment"))
        self.assertIn("imitates", link_problem("https://columbia-bursar.net/x?url=https://columbia.edu", "payment"))

    def test_school_payment_link_is_trusted(self):
        [task] = extract_tasks("x", "Bursar", "Your tuition is due December 15. Pay at https://ssol.columbia.edu/pay.")
        self.assertIsNone(task["review"])
        self.assertIsNone(link_problem(task["link"], "payment"))


class SchedulingConflictTest(Database):
    def test_payments_and_appointments_get_no_study_block(self):
        self.receive("m1", "Lab 6 is due December 9.")
        self.receive("m2", "Your tuition is due December 15. Pay at https://ssol.columbia.edu/pay.")
        self.receive("m3", "Advising appointment is scheduled for December 10 at 3:00 pm ET.")
        draft = make_plan(self.database, "saturday", 180)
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
        with patch("secretary.sources.gmail.read_messages", return_value=[]), \
                patch("google.auth.transport.requests.AuthorizedSession"):
            return at.run()

    @staticmethod
    def text(at):
        return " ".join([e.proto.body for e in at.get("html")] + [m.value for m in at.markdown])

    def import_gmail(self, at, messages):
        """Click Sync Gmail. No model in tests: the app runs the workflow's tools itself."""
        with patch("secretary.sources.gmail.read_messages", return_value=messages), \
                patch("google.auth.transport.requests.AuthorizedSession"):
            next(b for b in at.button if b.label == "Sync Gmail").click().run()
        return at

    def test_full_path_input_dashboard_reminder_revised_plan(self):
        at = self.page(signed_in=True)
        # 1. Input: course emails arrive through Gmail and the sync saves their tasks.
        self.import_gmail(at, [
            ("m1", "Student Secretary Test - Lab", "Lab 6 is due December 5. Essay 2 is due December 11."),
        ])
        # 2. Dashboard: both tasks are listed with their source; the activity panel shows the tool calls.
        page = self.text(at)
        self.assertIn("Lab 6", page)
        self.assertIn("Essay 2", page)
        self.assertIn("Gmail", page)
        self.assertIn("<code>upsert_task</code>(c1) → created · Lab 6", page)
        # 3. Reminder: Lab 6 is due tomorrow.
        self.assertIn("Due soon:</b> Lab 6 (tomorrow)", page)
        # 4. A study plan for Sunday is approved.
        draft = make_plan(self.database, "sunday", 120)
        self.assertEqual([b["title"] for b in draft["blocks"]], ["Essay 2"])
        self.assertEqual(resolve_plan(self.database, draft["plan_id"], approve=True), "confirmed")
        # 5. A new notice moves Essay 2 before its study block.
        self.import_gmail(at, [("m2", "Student Secretary Test - Essay", "Essay 2 was moved to December 5.")])
        self.assertEqual({t["title"]: t["due"] for t in list_tasks(self.database)}["Essay 2"], "2026-12-05")
        # 6. Sync explains the conflict without planning. The student explicitly requests a revision.
        self.assertEqual(latest_plan(self.database)["id"], draft["plan_id"])
        self.assertIn("Plan conflict:", self.text(at))
        with patch("secretary.agent.secretary_agent.chat_model", return_value=scripted(
                [("retrieve_context", {})], [("build_plan", {})])):
            at.chat_input[0].set_value("Please revise my plan.").run()
        revision = latest_plan(self.database)
        self.assertEqual((revision["status"], revision["replaces_plan_id"]), ("draft", draft["plan_id"]))
        page = self.text(at)
        self.assertIn(f"Plan #{revision['id']} is waiting for you", page)
        self.assertIn("Essay 2 is now due 2026-12-05, before its study block on 2026-12-06", page)
        self.assertEqual(confirmed_plans(self.database)[0]["id"], draft["plan_id"])
        # 7. The student approves in the chat panel; the turn ends there.
        at.button(key=f"chat-approve-{revision['id']}").click().run()
        self.assertEqual([p["id"] for p in confirmed_plans(self.database)], [revision["id"]])
        self.assertIn(f"Plan #{revision['id']} is confirmed", self.text(at))

    def test_suspicious_link_is_shown_as_text_and_flagged(self):
        save_merged(self.database, message_records(
            "m1", "Bursar", "Your balance is due December 18. Pay at https://columbia-bursar.net/pay."))
        at = self.page()
        # The warning is shown in the task's menu (rows and the banner carry no flag).
        self.assertTrue(any("Link imitates a school site (columbia-bursar.net)" in w.value for w in at.warning))
        self.assertFalse(any("orange-badge[Check]" in m.value for m in at.markdown))
        self.assertNotIn("Open link from email", [b.label for b in at.get("link_button")])
        self.assertIn("https://columbia-bursar.net/pay", [c.value for c in at.code])

    def test_gmail_unavailable_keeps_saved_tasks(self):
        save_merged(self.database, message_records("m1", "Lab", "Lab 6 is due December 9."))
        at = self.page(signed_in=True)
        with patch("secretary.sources.gmail.read_messages", side_effect=OSError("network down")), \
                patch("google.auth.transport.requests.AuthorizedSession"):
            next(b for b in at.button if b.label == "Sync Gmail").click().run()
        self.assertIn("Lab 6", self.text(at))
        self.assertTrue(any("Gmail could not be read" in t.value for t in at.toast))

    def test_model_unavailable_keeps_saved_tasks(self):
        save_merged(self.database, message_records("m1", "Lab", "Lab 6 is due December 9."))
        def down(_messages, _info):
            raise ModelHTTPError(status_code=503, model_name="gemini")

        with patch("secretary.agent.secretary_agent.chat_model", return_value=FunctionModel(down)):
            at = self.page()
            at.chat_input[0].set_value("What is due this week?").run()
        self.assertIn("The model is unavailable", self.text(at))
        self.assertIn("Lab 6", self.text(at))


if __name__ == "__main__":
    unittest.main()
