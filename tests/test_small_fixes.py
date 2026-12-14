"""Small fixes from the 2026-12-12 review: Save date clears a whole note, a move names every source day,
and a time that does not exist is refused instead of ignored."""
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from secretary.agent.plan_changes import change_request
from secretary.agent.planner import days_named
from secretary.agent.secretary_agent import run_turn
from secretary.processing.dedupe import split_notes
from secretary.storage.task_store import import_records, latest_plan, resolve_plan
from tests.helpers import scripted

TODAY = {"STUDENT_SECRETARY_TODAY": "2026-12-04T08:00"}  # a Friday


class SplitNotesTest(unittest.TestCase):
    def test_a_lower_case_part_belongs_to_the_note_before_it(self):
        self.assertEqual(split_notes("Relative date: the AI read the wording as Wed, Dec 9; check it"),
                         ["Relative date: the AI read the wording as Wed, Dec 9; check it"])
        self.assertEqual(split_notes("Unclear date: no exact date in the email; set it yourself; No payment link: pay"
                                     " only through the official portal"),
                         ["Unclear date: no exact date in the email; set it yourself",
                          "No payment link: pay only through the official portal"])

    def test_an_orphan_left_by_the_old_bug_is_dropped(self):
        self.assertEqual(split_notes("check it"), [])


class MoveDaysTest(unittest.TestCase):
    def test_tomorrow_and_a_weekday_are_both_read(self):
        with patch.dict(os.environ, TODAY):
            self.assertEqual(days_named("move tomorrow and sunday's study"), "2026-12-05,2026-12-06")
            self.assertEqual(days_named("sunday and tomorrow"), "2026-12-05,2026-12-06")
            self.assertEqual(days_named("plan tomorrow. my exam is monday"), "tomorrow")  # not joined

    def test_the_move_clears_both_days(self):
        with patch.dict(os.environ, TODAY):
            request = change_request("Move tomorrow and Sunday's study to Monday at 3pm")
        self.assertEqual([d.isoformat() for d in request["clear"]], ["2026-12-05", "2026-12-06"])
        self.assertEqual(request["move_time"], (None, "15:00"))


class BadTimeTest(unittest.TestCase):
    def test_a_time_that_does_not_exist_is_refused(self):
        database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        with patch.dict(os.environ, TODAY):
            import_records(database, [{"source_id": "a", "source_subject": "COMS 4995 HW 1",
                                       "excerpt": "HW 1 is due December 9.", "title": "HW 1", "due": "2026-12-09"}])
            run_turn("Plan tomorrow for me, 1 hour from 10am", database, model=scripted(
                [("retrieve_context", {"period": "all"})],
                [("build_plan", {"horizon": "tomorrow", "availability": "1 hour from 10am"})], text="ok"))
            resolve_plan(database, latest_plan(database)["id"], approve=True)
            for words in ("Move tomorrow's study to Monday at 25:00", "Move tomorrow's study to Monday at 13pm"):
                with self.subTest(words):
                    reply = run_turn(words, database, model=None).text
                    self.assertIn("is not a time of day", reply)
            self.assertIn("starts at 15:00", run_turn("Move tomorrow's study to Monday at 3pm", database, model=None).text)


if __name__ == "__main__":
    unittest.main()
