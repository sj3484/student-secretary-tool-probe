"""Corner cases from the live Gmail test of 2026-12-06 (two rounds of emails sent to the test inbox and
synced with Gemini), replayed offline through the real sync path with a fake mailbox.

The live run found: a Databases "HW 3" silently merged into COMS 4995's "HW 3" (its date dropped), an old
deadline quoted in a reply saved as a new task, "HW3" not matching "HW 3", "extended by two days"
ignored, and a Chinese date flagged as relative. HTML-only email bodies were read as empty (found
offline). These tests pin the fixes."""

import base64
import tempfile
import unittest
from pathlib import Path

from secretary.agent.secretary_agent import sync_gmail_session
from secretary.processing.dedupe import same_source, sender_address, title_key
from secretary.processing.email_parser import strip_quoted
from secretary.processing.llm_extractor import extract_with_model
from secretary.sources.gmail import plain_text, read_messages
from secretary.storage.task_store import list_tasks
from tests.test_gmail_check import DAY, NOW, FakeGmail
from tests.test_llm_extractor import scripted, task

LINALG = "Linear Algebra <linalg@math.columbia.edu>"
DATABASES = "Databases <db@cs.columbia.edu>"


class DatedGmail(FakeGmail):
    """FakeGmail that also reports when each message arrived (Gmail's internalDate, in milliseconds)."""

    def __init__(self, inbox: dict, received: dict):
        super().__init__(inbox)
        self.received = received

    def get(self, url, params=None, timeout=None):
        reply = super().get(url, params, timeout)
        message_id = url.rsplit("/", 1)[-1]
        if message_id in self.received:
            reply.json.return_value["internalDate"] = str(self.received[message_id] * 1000)
        return reply


class Sync(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.database = Path(folder) / "tasks.sqlite3"

    def sync(self, gmail, extract_model=None):
        return sync_gmail_session(gmail.session, self.database, "4995student@gmail.com", after=NOW - 14 * DAY,
                                  now=NOW, model=None, extract_model=extract_model).report

    def tasks(self):
        return sorted((t["title"], t["due"], t["review"] or "") for t in list_tasks(self.database))


class SameTitleTest(Sync):
    def test_another_courses_hw_3_is_kept_and_flagged(self):
        self.sync(FakeGmail({"a": ("COMS 4995", "HW 3 is due Dec 2.", "COMS 4995 <staff@cs.columbia.edu>")}))
        self.sync(FakeGmail({"b": ("Databases update", "HW 3 is due Dec 11.", DATABASES)}))
        homework = [(due, review) for title, due, review in self.tasks() if title == "HW 3"]
        self.assertEqual([due for due, _ in homework], ["2026-12-02", "2026-12-11"])
        self.assertIn("Possible duplicate", homework[1][1])

    def test_the_newer_email_from_the_same_sender_wins_whatever_the_reading_order(self):
        # Gmail lists the newest first, so the older email is read and saved second.
        gmail = DatedGmail({
            "new": ("Correction", "Lab 6 is due Dec 12.", LINALG),
            "old": ("Lab", "Lab 6 is due Dec 9.", LINALG),
        }, {"new": NOW - DAY, "old": NOW - 3 * DAY})
        self.sync(gmail)
        self.assertEqual([(t, d) for t, d, _ in self.tasks()], [("Lab 6", "2026-12-12")])

    def test_a_correction_from_the_same_sender_updates_the_saved_date_and_says_so(self):
        self.sync(DatedGmail({"a": ("Lab", "Lab 6 is due Dec 9.", LINALG)}, {"a": NOW - 3 * DAY}))
        self.sync(DatedGmail({"b": ("Correction", "Lab 6 is due Dec 12.", LINALG)}, {"b": NOW - DAY}))
        [(title, due, review)] = self.tasks()
        self.assertEqual(due, "2026-12-12")
        self.assertIn("was 2026-12-09", review)

    def test_hw3_and_hw_3_from_one_sender_are_one_task(self):
        self.sync(FakeGmail({
            "c": ("Reminder", "Reminder: HW3 is due Dec 9.", LINALG),
            "a": ("Update", "HW 3 is due Dec 9.", LINALG),
        }))
        self.assertEqual(len(self.tasks()), 1)

    def test_title_keys(self):
        self.assertEqual(title_key("HW3"), title_key("Homework 3"))
        self.assertEqual(title_key("PS3"), title_key("Problem Set 3"))
        self.assertNotEqual(title_key("HW3"), title_key("HW 4"))

    def test_senders_and_sources(self):
        self.assertEqual(sender_address("Prof. Lee <Lee@CS.columbia.edu>"), "lee@cs.columbia.edu")
        gmail = {"source_id": "gmail:a:0", "source_sender": LINALG}
        self.assertTrue(same_source(gmail, {"source_id": "gmail:b:0", "source_sender": LINALG}))
        self.assertFalse(same_source(gmail, {"source_id": "gmail:b:0", "source_sender": DATABASES}))
        self.assertFalse(same_source(gmail, {"source_id": "sample-homework"}))
        self.assertTrue(same_source({"source_id": "sample-homework"}, {"source_id": "sample-algebra"}))
        self.assertFalse(same_source({"source_id": "gmail:a:0"}, {"source_id": "gmail:b:0"}))


class QuotedReplyTest(Sync):
    def test_a_deadline_quoted_in_a_reply_is_not_saved(self):
        self.sync(FakeGmail({
            "e": ("Re: question", "Thanks! On Dec 1, Prof wrote: > Lab 2 is due Dec 3.", LINALG),
            "f": ("Re: lab", "Got it, see you then.\n\nOn Mon, Dec 1, 2026 at 9:00 AM Prof. Lee wrote:\n"
                             "> Lab 3 is due Dec 3.\n> Bring your laptop.", LINALG),
        }))
        self.assertEqual(self.tasks(), [])

    def test_strip_quoted_keeps_the_new_part(self):
        self.assertEqual(strip_quoted("Lab 4 is due Dec 9.\n> Lab 2 is due Dec 3."), "Lab 4 is due Dec 9.")
        self.assertEqual(strip_quoted("New: Lab 4 is due Dec 9.\n-----Original Message-----\nLab 2 is due Dec 3."),
                         "New: Lab 4 is due Dec 9.")
        self.assertEqual(strip_quoted("Office hours on Monday."), "Office hours on Monday.")


class ModelPathTest(Sync):
    """The extraction model is scripted: these check what our code does with its answers."""

    def test_an_extension_without_a_date_flags_the_saved_task(self):
        self.sync(FakeGmail({"a": ("Update", "HW 4 is due Dec 10.", LINALG)}))
        model = scripted([task("d", "HW 4", None, "HW 4 has been extended by two days.")])
        report = self.sync(FakeGmail({"d": ("Deadline change", "HW 4 has been extended by two days.", LINALG)}),
                           extract_model=model)
        [(title, due, review)] = self.tasks()
        self.assertEqual(due, "2026-12-10")
        self.assertIn("Date may have changed", review)
        self.assertEqual(report["messages"][0]["result"], "flagged")

    def test_a_chinese_date_in_the_evidence_is_matched(self):
        text = "作业4截止日期是12月9日。"
        result = extract_with_model([("g", "作业", text)], scripted([task("g", "作业4", "2026-12-09", text)]))
        [record] = result["g"]["records"]
        self.assertEqual((record["due"], record["review"]), ("2026-12-09", None))


class GmailBodyTest(unittest.TestCase):
    def encode(self, text):
        return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")

    def test_an_html_only_email_is_read_as_text(self):
        html = "<div style='font-family: Georgia'><p>Quiz 5 is due Dec 11.</p><script>x()</script></div>"
        payload = {"mimeType": "multipart/alternative", "parts": [{"mimeType": "text/html", "body": {"data": self.encode(html)}}]}
        self.assertEqual(plain_text(payload), "Quiz 5 is due Dec 11.")

    def test_plain_text_is_preferred_when_both_are_sent(self):
        payload = {"mimeType": "multipart/alternative", "parts": [
            {"mimeType": "text/plain", "body": {"data": self.encode("Plain version")}},
            {"mimeType": "text/html", "body": {"data": self.encode("<p>HTML version</p>")}},
        ]}
        self.assertEqual(plain_text(payload), "Plain version")

    def test_arrival_times_are_read(self):
        gmail = DatedGmail({"a": ("Lab", "Lab 6 is due Dec 9.", LINALG)}, {"a": NOW})
        senders, received = {}, {}
        read_messages(gmail.session, "in:inbox", 10, senders=senders, received=received)
        self.assertEqual((senders, received), ({"a": LINALG}, {"a": NOW}))


if __name__ == "__main__":
    unittest.main()
