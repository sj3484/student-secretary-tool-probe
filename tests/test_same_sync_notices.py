"""Notices that arrive together in one sync (found in the live Gmail test of 2026-12-12): a task and the email
that cancels it, a deadline moved by a later notice, and a deadline that had already passed when the
email arrived. Every email in a sync is read before any task is saved, so the order cannot be relied on."""
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from secretary.agent.secretary_agent import sync_gmail_session
from secretary.processing.email_parser import extract_tasks
from secretary.processing.llm_extractor import ProposedTask, verify
from secretary.storage.task_store import list_tasks
from tests.test_gmail_check import NOW, FakeGmail

STAFF = "COMS staff <staff@example.com>"


class TimedGmail(FakeGmail):
    """FakeGmail whose messages carry Gmail's arrival time (internalDate, in milliseconds)."""

    def __init__(self, inbox: dict, times: dict):
        super().__init__(inbox)
        self.times = times

    def get(self, url, params=None, timeout=None):
        reply = super().get(url, params, timeout)
        message_id = url.rsplit("/", 1)[-1]
        if message_id in self.times:
            reply.json.return_value["internalDate"] = str(self.times[message_id] * 1000)
        return reply


def sync(inbox: dict, times: dict, database: Path):
    gmail = TimedGmail(inbox, times)
    with patch.dict(os.environ, {"STUDENT_SECRETARY_TODAY": "2026-12-12T19:00"}):
        return sync_gmail_session(gmail.session, database, "me", after=NOW - 7 * 86400, now=NOW,
                                  model=None, extract_model=None, screen_model=None)


class SameSyncCancellationTest(unittest.TestCase):
    def setUp(self):
        self.database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"

    def tasks(self):
        return {(t["title"], t.get("course")): t for t in list_tasks(self.database)}

    def test_a_task_cancelled_in_the_same_sync_is_flagged_not_deleted(self):
        # Gmail lists newest first: the cancellation comes before the notice it cancels.
        sync({"cancel": ("COMS 4701 HW 6 cancelled", "HW 6 is cancelled. You do not need to submit anything.", STAFF),
              "release": ("COMS 4701 HW 6 released", "HW 6 is due December 19 at 11:59 PM ET.", STAFF)},
             {"release": NOW - 600, "cancel": NOW - 300}, self.database)
        hw6 = self.tasks()[("HW 6", "COMS 4701")]
        self.assertEqual(hw6["due"], "2026-12-19")
        self.assertIn("says this is cancelled", hw6["review"])

    def test_an_older_cancellation_does_not_flag_a_newer_notice(self):
        sync({"again": ("COMS 4701 HW 6 is back", "HW 6 is due December 19 at 11:59 PM ET.", STAFF),
              "cancel": ("COMS 4701 HW 6 cancelled", "HW 6 is cancelled.", STAFF)},
             {"cancel": NOW - 600, "again": NOW - 300}, self.database)
        self.assertNotIn("cancelled", self.tasks()[("HW 6", "COMS 4701")]["review"] or "")

    def test_a_release_after_cancellation_keeps_the_current_task_open(self):
        sync({"again": ("COMS 4701 HW 6 is back", "HW 6 is due December 20 at 11:59 PM ET.", STAFF),
              "cancel": ("COMS 4701 HW 6 cancelled", "HW 6 is cancelled.", STAFF),
              "old": ("COMS 4701 HW 6 released", "HW 6 is due December 19 at 11:59 PM ET.", STAFF)},
             {"again": NOW - 100, "cancel": NOW - 300, "old": NOW - 600}, self.database)
        current = self.tasks()[("HW 6", "COMS 4701")]
        self.assertEqual(current["due"], "2026-12-20")
        self.assertNotIn("cancelled", current["review"] or "")

    def test_another_courses_cancellation_does_not_flag_it(self):
        sync({"cancel": ("COMS 4995 HW 6 cancelled", "HW 6 is cancelled.", STAFF),
              "release": ("COMS 4701 HW 6 released", "HW 6 is due December 19 at 11:59 PM ET.", STAFF)},
             {"release": NOW - 600, "cancel": NOW - 300}, self.database)
        self.assertNotIn("cancelled", self.tasks()[("HW 6", "COMS 4701")]["review"] or "")


class SameSyncMoveTest(unittest.TestCase):
    def test_the_later_notice_wins_in_one_sync(self):
        database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        sync({"moved": ("[COMS 4111] HW 5 deadline moved earlier",
                        "HW 5 is now due December 16 at 11:59 PM ET (moved earlier from December 18).", STAFF),
              "release": ("[COMS 4111] HW 5 released", "HW 5 is due December 18 at 11:59 PM ET.", STAFF)},
             {"release": NOW - 600, "moved": NOW - 300}, database)
        hw5 = [t for t in list_tasks(database) if t["title"] == "HW 5"]
        self.assertEqual([t["due"] for t in hw5], ["2026-12-16"])


class PastDueOnArrivalTest(unittest.TestCase):
    def test_a_deadline_already_past_when_the_email_arrived_is_kept_and_noted(self):
        body = "Lab 6 was due December 8. Late submissions are no longer accepted."
        task = ProposedTask(message_id="m", title="Lab 6", category="assignment", due="2026-12-08",
                            evidence="Lab 6 was due December 8.")
        with patch.dict(os.environ, {"STUDENT_SECRETARY_TODAY": "2026-12-12T19:00"}):
            lab, _ = verify(task, ("m", "COMS 4170 Lab 6 closed", body), 0)
        self.assertEqual(lab["due"], "2026-12-08")  # kept, so the student sees what was missed
        self.assertEqual(lab["review"], "Already past due when this email was read; late work is not accepted")

    def test_the_rule_parser_notes_it_too(self):
        with patch.dict(os.environ, {"STUDENT_SECRETARY_TODAY": "2026-12-12T19:00"}):
            lab = extract_tasks("m", "COMS 4170 Lab 6", "Lab 6 is due December 8.")[0]
        self.assertEqual(lab["review"], "Already past due when this email was read")

    def test_a_future_deadline_gets_no_note(self):
        with patch.dict(os.environ, {"STUDENT_SECRETARY_TODAY": "2026-12-12T19:00"}):
            hw = extract_tasks("m", "COMS 4170 HW 7", "HW 7 is due December 18.")[0]
        self.assertIsNone(hw["review"])


if __name__ == "__main__":
    unittest.main()
