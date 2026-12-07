"""Extraction gaps found in team testing on 2026-12-07: cancellation notices saved as tasks, tasks lost
for good after one model failure, and dates the rule parser could not read."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from secretary.agent.secretary_agent import sync_gmail_session
from secretary.processing.dates import parse_deadline
from secretary.processing.email_parser import extract_tasks
from secretary.processing.llm_extractor import extract_with_model
from secretary.storage.task_store import list_tasks, seen_message_ids
from tests.test_gmail_check import NOW, FakeGmail
from tests.test_llm_extractor import scripted, task


def titles(records):
    return [(record["title"], record["due"]) for record in records]


class CancelledTest(unittest.TestCase):
    def test_the_rules_skip_a_cancelled_deadline(self):
        self.assertEqual(extract_tasks("m", "Course", "Quiz 2 is due Dec 10. Update: Quiz 2 has been cancelled."), [])
        self.assertEqual(extract_tasks("m", "Course", "Homework 5 is due Dec 12 but is now cancelled."), [])
        self.assertEqual(extract_tasks("m", "Quiz 2 cancelled", "Quiz 2 is due Dec 10."), [])  # said in the subject

    def test_other_tasks_and_cancellation_forms_stay(self):
        kept = extract_tasks("m", "Course", "Homework 4 is due Dec 10. Quiz 2 is cancelled.")
        self.assertEqual(titles(kept), [("Homework 4", "2026-12-10")])
        self.assertEqual(kept[0]["source_id"], "m")
        form = extract_tasks("m", "Housing", "The housing cancellation form is due Dec 10.")
        self.assertEqual(titles(form), [("Housing cancellation form", "2026-12-10")])
        # "Quiz 2" is not "Quiz 21".
        self.assertEqual(titles(extract_tasks("m", "Course", "Quiz 21 is due Dec 11. Quiz 2 was cancelled.")),
                         [("Quiz 21", "2026-12-11")])

    def test_the_model_check_rejects_a_cancelled_deadline(self):
        message = ("a", "Course update", "Quiz 2 on Dec 10 has been cancelled. HW 6 is due Dec 12.")
        found = extract_with_model([message], scripted([
            task("a", "Quiz 2", "2026-12-10", "Quiz 2 on Dec 10 has been cancelled."),
            task("a", "HW 6", "2026-12-12", "HW 6 is due Dec 12."),
        ]))["a"]
        self.assertEqual(titles(found["records"]), [("HW 6", "2026-12-12")])
        self.assertEqual(found["rejected"], ["'Quiz 2': the email says it is cancelled"])

    def test_a_saved_task_is_flagged_not_deleted(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        database = Path(folder) / "tasks.sqlite3"
        gmail = FakeGmail({"a": ("Course", "Quiz 2 is due Dec 10.")})
        sync_gmail_session(gmail.session, database, "me", after=NOW - 86400, now=NOW)
        gmail.inbox["b"] = ("Course update", "Quiz 2 has been cancelled.")
        report = sync_gmail_session(gmail.session, database, "me", after=NOW - 86400, now=NOW + 60).report
        self.assertEqual([(m["id"], m["result"]) for m in report["messages"]], [("b", "flagged")])
        [saved] = list_tasks(database)
        self.assertEqual((saved["title"], saved["due"]), ("Quiz 2", "2026-12-10"))
        self.assertIn("says this is cancelled", saved["review"])
        # The same notice read again does not add the note twice.
        again = sync_gmail_session(gmail.session, database, "me", after=NOW - 86400, now=NOW + 120).report
        self.assertEqual(again["messages"], [])
        self.assertEqual(list_tasks(database)[0]["review"].count("cancelled"), 1)


class ModelFailureTest(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.database = Path(folder) / "tasks.sqlite3"
        self.enterContext(patch.dict(os.environ, {"STUDENT_SECRETARY_EXTRACT": "model"}))
        # The rules read only the first sentence; the model reads all three.
        self.gmail = FakeGmail({"a": ("Course", "Lab 6 is due December 9. Deadline for HW5: Dec 10. Quiz 3 | 12/14")})

    def sync(self, extract_model, now):
        return sync_gmail_session(self.gmail.session, self.database, "me", after=NOW - 86400, now=now,
                                  extract_model=extract_model).report

    def test_an_email_the_model_failed_on_is_read_again(self):
        with patch("secretary.agent.tools.extract_with_model", Mock(side_effect=RuntimeError("quota"))):
            first = self.sync(object(), NOW)
        self.assertTrue(first["messages"][0]["retry"])
        self.assertEqual(titles(list_tasks(self.database)), [("Lab 6", "2026-12-09")])
        self.assertEqual(seen_message_ids(self.database, "me"), set())  # not recorded as processed

        model = scripted([
            task("a", "HW5", "2026-12-10", "Deadline for HW5: Dec 10."),
            task("a", "Lab 6", "2026-12-09", "Lab 6 is due December 9."),
            task("a", "Quiz 3", "2026-12-14", "Quiz 3 | 12/14"),
        ])
        second = self.sync(model, NOW + 60)
        self.assertFalse(second["messages"][0]["retry"])
        # The model's tasks are added; the one the rules saved is not duplicated.
        self.assertEqual(sorted(titles(list_tasks(self.database))),
                         [("HW5", "2026-12-10"), ("Lab 6", "2026-12-09"), ("Quiz 3", "2026-12-14")])
        self.assertEqual(seen_message_ids(self.database, "me"), {"a"})

    def test_rules_by_choice_are_final(self):
        with patch.dict(os.environ, {"STUDENT_SECRETARY_EXTRACT": "rules"}):
            report = sync_gmail_session(self.gmail.session, self.database, "me", after=NOW - 86400, now=NOW).report
        self.assertFalse(report["messages"][0]["retry"])
        self.assertEqual(seen_message_ids(self.database, "me"), {"a"})


class DateFormatTest(unittest.TestCase):
    # The tests fix today at 2026-12-04.
    def test_more_formats(self):
        for text, expected in (
            ("10 Dec", "2026-12-10"),
            ("10th of December 2026", "2026-12-10"),
            ("Thursday, 10 Dec, 5pm PT", "2026-12-10"),
            ("2026/12/11", "2026-12-11"),
            ("2026.12.11", "2026-12-11"),
            ("12/11", "2026-12-11"),
            ("12/11/2026", "2026-12-11"),
            ("12月11日", "2026-12-11"),
            ("Dec 10", "2026-12-10"),
        ):
            with self.subTest(text=text):
                due, review = parse_deadline(text)
                self.assertEqual((str(due), review), (expected, None))

    def test_impossible_dates_are_left_for_the_student(self):
        for text in ("13/11", "2026/13/01", "31 Feb"):
            with self.subTest(text=text):
                due, review = parse_deadline(text)
                self.assertIsNone(due)
                self.assertTrue(review)

    def test_in_an_email(self):
        records = extract_tasks("m", "Course", "Homework 4 is due 10 Dec. Lab 2 is due 2026/12/11. Submit the essay by 12/12.")
        self.assertEqual(titles(records), [("Homework 4", "2026-12-10"), ("Lab 2", "2026-12-11"), ("Essay", "2026-12-12")])


if __name__ == "__main__":
    unittest.main()
