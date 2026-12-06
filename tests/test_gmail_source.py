import base64
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from secretary.agent.secretary_agent import sync_mailbox
from secretary.agent.tools import Mailbox
from secretary.pipeline import import_sample_inbox
from secretary.processing.email_parser import message_records
from secretary.sources.gmail import MESSAGES_URL, QUERY
from secretary.storage.task_store import list_tasks

INBOX = {
    "m-homework": (
        "Student Secretary Test - Homework 3",
        "Homework 3 is due next week. This is a synthetic message for the Student Secretary experiment.",
    ),
    "m-algebra": (
        "Student Secretary Test - Linear Algebra",
        "Linear Algebra Problem Set is due 2026-12-06. This is a synthetic message.",
    ),
    "m-databases": (
        "Student Secretary Test - Databases",
        "Databases Reading is due 2026-12-09. Essay 2 was moved to 2026-12-11. This is a synthetic message.",
    ),
}


def response(data):
    reply = Mock()
    reply.json.return_value = data
    return reply


def fake_session(inbox=INBOX):
    def get(url, params=None, timeout=None):
        if url == MESSAGES_URL:
            return response({"messages": [{"id": key} for key in inbox]})
        message_id = url.rsplit("/", 1)[-1]
        subject, body = inbox[message_id]
        encoded = base64.urlsafe_b64encode(body.encode()).decode().rstrip("=")
        return response({
            "id": message_id,
            "payload": {
                "mimeType": "multipart/alternative",
                "headers": [{"name": "Subject", "value": subject}],
                "parts": [
                    {"mimeType": "text/html", "body": {"data": "PGI-aWdub3JlZDwvYj4"}},
                    {"mimeType": "text/plain", "body": {"data": encoded}},
                ],
            },
        })

    session = Mock()
    session.get.side_effect = get
    return session


class GmailSourceTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.database = Path(self.folder.name) / "tasks.sqlite3"

    def tearDown(self):
        self.folder.cleanup()

    def test_one_email_can_hold_several_tasks(self):
        subject, body = INBOX["m-databases"]
        records = message_records("m-databases", subject, body)
        self.assertEqual(
            [(r["source_id"], r["title"], r["due"]) for r in records],
            [("gmail:m-databases:0", "Databases Reading", "2026-12-09"),
             ("gmail:m-databases:1", "Essay 2", "2026-12-11")],
        )

    def test_relative_date_needs_review(self):
        subject, body = INBOX["m-homework"]
        [record] = message_records("m-homework", subject, body)
        self.assertEqual((record["title"], record["due"]), ("Homework 3", None))

    def import_from(self, session):
        """Sync through the workflow's tools (no model): returns (tasks added or updated, emails read)."""
        report = sync_mailbox(self.database, Mailbox("gmail", session, "me"), model=None, extract_model=None).report
        return report["added"] + report["updated"], len(report["messages"])

    def test_searches_inbox_by_subject_and_imports_once(self):
        session = fake_session()
        self.assertEqual(self.import_from(session), (4, 3))
        self.assertEqual(session.get.call_args_list[0].kwargs["params"]["q"], QUERY)
        self.assertEqual(self.import_from(fake_session()), (0, 3))
        self.assertEqual(len(list_tasks(self.database)), 4)

    def test_skips_tasks_already_saved_from_another_source(self):
        import_sample_inbox(self.database)
        self.assertEqual(self.import_from(fake_session()), (1, 3))
        self.assertEqual(sorted(task["title"] for task in list_tasks(self.database)),
                         ["Databases Reading", "Essay 2", "Homework 3", "Linear Algebra Problem Set"])

    def test_text_without_a_deadline_adds_nothing(self):
        inbox = {"m-note": ("Student Secretary Test - Note", "Office hours are moved online this week.")}
        self.assertEqual(self.import_from(fake_session(inbox)), (0, 1))

if __name__ == "__main__":
    unittest.main()
