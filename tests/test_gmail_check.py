"""Checking Gmail for new mail: the read window, skipping messages already read, one result per email
(including emails where no deadline was found), paging, and the configurable search."""

import base64
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

from streamlit.testing.v1 import AppTest

from secretary.agent.secretary_agent import sync_gmail_session
from secretary.pipeline import check_window
from secretary.sources.gmail import MESSAGES_URL, QUERY, QUERY_ENV, gmail_query, read_messages
from secretary.storage.task_store import last_gmail_check, list_tasks, set_gmail_check

APP = str(Path(__file__).resolve().parents[1] / "app.py")
DAY = 86400
NOW = 1_796_500_000


class FakeGmail:
    """A mailbox behind the two Gmail endpoints the app calls. Pages hold `page_size` IDs."""

    def __init__(self, inbox: dict, page_size: int = 100):
        self.inbox = inbox
        self.page_size = page_size
        self.queries = []
        self.downloaded = []
        self.session = Mock()
        self.session.get.side_effect = self.get

    def get(self, url, params=None, timeout=None):
        reply = Mock()
        if url == MESSAGES_URL:
            self.queries.append(params["q"])
            ids = list(self.inbox)
            start = int(params.get("pageToken", 0))
            page = {"messages": [{"id": i} for i in ids[start:start + self.page_size]]}
            if start + self.page_size < len(ids):
                page["nextPageToken"] = str(start + self.page_size)
            reply.json.return_value = page
            return reply
        message_id = url.rsplit("/", 1)[-1]
        self.downloaded.append(message_id)
        subject, body, *sender = self.inbox[message_id]
        data = base64.urlsafe_b64encode(body.encode()).decode().rstrip("=")
        headers = [{"name": "Subject", "value": subject}] + [{"name": "From", "value": s} for s in sender]
        reply.json.return_value = {"payload": {"mimeType": "text/plain", "headers": headers, "body": {"data": data}}}
        return reply


class WindowTest(unittest.TestCase):
    def test_first_check_reads_two_weeks_then_continues_from_the_last_check(self):
        self.assertEqual(check_window(None, NOW), ("first", NOW - 14 * DAY))
        self.assertEqual(check_window(NOW - 3 * DAY, NOW), ("since", NOW - 3 * DAY))
        self.assertEqual(check_window(NOW - 10 * DAY, NOW), ("ask", NOW - 10 * DAY))

    def test_search_is_configurable(self):
        with patch.dict(os.environ, {QUERY_ENV: ""}):
            self.assertEqual(gmail_query(), QUERY)
        with patch.dict(os.environ, {QUERY_ENV: "label:Courses"}):
            self.assertEqual(gmail_query(), "label:Courses")
            gmail = FakeGmail({})
            read_messages(gmail.session, after=NOW)
            self.assertEqual(gmail.queries, [f"label:Courses after:{NOW}"])


class ReadTest(unittest.TestCase):
    def test_read_messages_skip_without_downloading_and_page_to_the_limit(self):
        inbox = {f"m{i}": ("Student Secretary Test", f"Lab {i} is due December 9.") for i in range(5)}
        gmail = FakeGmail(inbox, page_size=2)
        stats = {}
        messages = read_messages(gmail.session, limit=2, skip={"m0", "m1"}, stats=stats)
        self.assertEqual([m[0] for m in messages], ["m2", "m3"])
        self.assertEqual(gmail.downloaded, ["m2", "m3"])  # m0 and m1 were never downloaded again
        self.assertEqual(stats, {"unread": 2, "more": True})


class CheckTest(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.database = Path(folder) / "tasks.sqlite3"
        self.account = "4995student@gmail.com"

    def check(self, gmail, after=NOW - 14 * DAY, now=NOW):
        turn = sync_gmail_session(gmail.session, self.database, self.account, after=after, now=now,
                                  model=None, extract_model=None)
        return turn.report

    def test_each_email_gets_a_result_and_a_second_check_reads_nothing(self):
        gmail = FakeGmail({
            "a": ("Student Secretary Test - Lab", "Lab 6 is due December 9. Essay 2 is due December 11."),
            "b": ("Student Secretary Test - Office hours", "Office hours move to Room 301 this week."),
        })
        report = self.check(gmail)
        self.assertEqual([(m["id"], m["result"], m["tasks"]) for m in report["messages"]], [
            ("a", "added", ["Lab 6", "Essay 2"]),
            ("b", "no_deadline", []),
        ])
        self.assertEqual((report["added"], report["updated"], report["no_deadline"]), (2, 0, 1))
        self.assertEqual(last_gmail_check(self.database, self.account), NOW)

        gmail.downloaded.clear()
        again = self.check(gmail, after=NOW, now=NOW + 60)
        self.assertEqual(again["messages"], [])
        self.assertEqual(gmail.downloaded, [])

    def test_repeat_and_moved_notices_are_reported_as_such(self):
        self.check(FakeGmail({"a": ("Course", "Lab 6 is due December 9.")}))
        report = self.check(FakeGmail({
            "b": ("Course", "Reminder: Lab 6 is due December 9."),
            "c": ("Course", "Lab 6 was moved to December 12."),
        }), after=NOW, now=NOW + 60)
        self.assertEqual([(m["result"], m["tasks"]) for m in report["messages"]],
                         [("known", ["Lab 6"]), ("updated", ["Lab 6"])])
        self.assertEqual([(t["title"], t["due"]) for t in list_tasks(self.database)], [("Lab 6", "2026-12-12")])

    def test_window_does_not_move_while_unread_mail_is_left(self):
        inbox = {f"m{i}": ("Course", f"Lab {i} is due December 9.") for i in range(3)}
        with patch("secretary.agent.tools.MAX_LIST", 2):
            gmail = FakeGmail(inbox, page_size=2)
            if True:
                first = self.check(gmail)
                self.assertTrue(first["more"])
                self.assertIsNone(last_gmail_check(self.database, self.account))
                second = self.check(gmail, now=NOW + 60)
        self.assertEqual([m["id"] for m in second["messages"]], ["m2"])
        self.assertFalse(second["more"])
        self.assertEqual(last_gmail_check(self.database, self.account), NOW + 60)


class ScreenTest(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.database = Path(folder) / "tasks.sqlite3"
        self.enterContext(patch.dict(os.environ, {"STUDENT_SECRETARY_DB": str(self.database)}))
        os.environ.pop(QUERY_ENV, None)
        self.account = "4995student@gmail.com"

    def page(self):
        at = AppTest.from_file(APP, default_timeout=30)
        at.session_state["gmail_credentials"] = MagicMock(valid=True)
        at.session_state["gmail_account"] = self.account
        return at.run()

    def click(self, at, label, messages):
        with patch("secretary.sources.gmail.read_messages", return_value=messages) as read, \
                patch("google.auth.transport.requests.AuthorizedSession"):
            next(b for b in at.button if b.label == label).click().run()
        return read

    def test_result_list_names_the_email_with_no_deadline(self):
        at = self.page()
        self.assertTrue(any("Not checked yet" in c.value and QUERY in c.value for c in at.caption))
        read = self.click(at, "Sync Gmail", [
            ("a", "Student Secretary Test - Lab", "Lab 6 is due December 9."),
            ("b", "Student Secretary Test - Office hours", "Office hours move to Room 301."),
        ])
        self.assertAlmostEqual(read.call_args.kwargs["after"], time.time() - 14 * DAY, delta=60)
        self.assertFalse(at.exception)
        self.assertTrue(any(e.label.startswith("Last sync · 2 new emails · 1 task added · 1 with no deadline found")
                            for e in at.expander))
        text = " ".join(m.value for m in at.markdown)
        self.assertIn("No deadline found", text)
        self.assertIn("Office hours", text)
        self.assertIn("#all/b", text)  # a link to open that email in Gmail

    def test_after_a_long_gap_the_student_chooses_how_far_back(self):
        set_gmail_check(self.database, self.account, int(time.time()) - 10 * DAY)
        at = self.page()
        read = self.click(at, "Sync Gmail", [])
        read.assert_not_called()
        self.assertTrue(any("10 days ago" in i.value for i in at.info))
        read = self.click(at, "Only the last 7 days", [])
        self.assertAlmostEqual(read.call_args.kwargs["after"], time.time() - 7 * DAY, delta=60)
        self.assertTrue(any(t.value == "No new emails" for t in at.toast))


if __name__ == "__main__":
    unittest.main()
