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
from secretary.processing.dedupe import apply_corrections, correction_key, merge_records, same_source, sender_address, title_key
from secretary.processing.email_parser import strip_quoted
from secretary.processing.llm_extractor import extract_with_model
from secretary.sources.gmail import plain_text, read_messages
from secretary.storage.task_store import list_tasks, load_sender_answers, resolve_duplicate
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


GRADESCOPE = "Gradescope <no-reply@gradescope.com>"


def notice(title, due, sender, subject="Update", change=False, source_id="gmail:new:0"):
    return {"source_id": source_id, "title": title, "due": due, "source_sender": sender,
            "source_subject": subject, "excerpt": f"{title} is due {due}.", "change": change, "review": None}


class CrossCourseTest(unittest.TestCase):
    """Another course's notice never changes a saved task with the same name (review of #13)."""

    saved = notice("HW 3", "2026-12-11", "Prof. Lee <lee@db.columbia.edu>", "Databases HW 3", source_id="gmail:db:0")

    def merge(self, record, saved=None):
        notes = []
        fresh, updates = merge_records([record], [saved or self.saved], notes)
        return fresh, updates, notes

    def test_a_moved_to_notice_from_another_sender_is_kept_apart(self):
        fresh, updates, _ = self.merge(notice("HW 3", "2026-12-14", "Algorithms <algo@cs.columbia.edu>", change=True))
        self.assertEqual(updates, [])
        self.assertIn("Possible duplicate", fresh[0]["review"])

    def test_a_platform_sender_is_not_one_course(self):
        saved = {**self.saved, "source_sender": GRADESCOPE, "source_subject": "New assignment"}
        self.assertFalse(same_source(notice("HW 3", "2026-12-14", GRADESCOPE), saved))
        fresh, updates, notes = self.merge(notice("HW 3", "2026-12-14", GRADESCOPE, change=True), saved)
        self.assertEqual((updates, notes), ([], []))
        self.assertEqual(len(fresh), 1)

    def test_a_platform_notice_naming_the_same_course_updates_it(self):
        saved = {**self.saved, "source_sender": GRADESCOPE, "source_subject": "[COMS 4111] HW 3 released"}
        record = notice("HW 3", "2026-12-14", GRADESCOPE, "COMS4111: HW 3 was moved", change=True)
        self.assertTrue(same_source(record, saved))
        self.assertEqual(self.merge(record, saved)[1], [(saved, "2026-12-14")])

    def test_two_courses_named_in_the_subject_are_apart_even_from_one_sender(self):
        saved = {**self.saved, "source_subject": "COMS 4111 HW 3"}
        self.assertFalse(same_source(notice("HW 3", "2026-12-14", saved["source_sender"], "COMS 4995 HW 3"), saved))

    def test_another_senders_date_does_not_fill_an_undated_task(self):
        undated = {**self.saved, "due": None}
        fresh, updates, _ = self.merge(notice("HW 3", "2026-12-14", "Algorithms <algo@cs.columbia.edu>"), undated)
        self.assertEqual(updates, [])
        self.assertIn("has no date yet", fresh[0]["review"])

    def test_a_vague_change_from_another_sender_does_not_flag_this_task(self):
        record = {**notice("HW 3", None, "Algorithms <algo@cs.columbia.edu>"), "excerpt": "HW 3 has been extended."}
        self.assertEqual(self.merge(record)[2], [])

    def test_a_rename_applies_only_to_the_same_courses_notices(self):
        fix = {"title": "Databases HW 3", "category": None}
        corrections = {correction_key(self.saved): fix}
        mine = notice("HW 3", "2026-12-11", self.saved["source_sender"], "Databases HW 3")
        other = notice("HW 3", "2026-12-14", "Algorithms <algo@cs.columbia.edu>")
        renamed = apply_corrections([mine, other], corrections)
        self.assertEqual([r["title"] for r in renamed], ["Databases HW 3", "HW 3"])
        # A fix saved before fixes were tied to a source still applies by title.
        self.assertEqual(apply_corrections([other], {"homework 3": fix})[0]["title"], "Databases HW 3")


PROF, TA, TA2 = "Prof. Lee <lee@cs.columbia.edu>", "TA Kim <kim@columbia.edu>", "TA Ray <ray@columbia.edu>"


class RememberedAnswerTest(Sync):
    """The student answers a possible duplicate once; later notices from the same two senders follow it."""

    def flagged(self):
        return next(t for t in list_tasks(self.database) if t["duplicate_of"])

    def first_two(self):
        self.sync(DatedGmail({"a": ("Lab", "HW 3 is due Dec 11.", PROF)}, {"a": NOW - 3 * DAY}))
        self.sync(DatedGmail({"b": ("Reminder", "HW 3 is due Dec 12.", TA)}, {"b": NOW - 2 * DAY}))
        self.assertIn("Possible duplicate", self.flagged()["review"])

    def test_same_task_merges_and_later_notices_from_either_sender_update_it(self):
        self.first_two()
        result = resolve_duplicate(self.database, self.flagged(), same=True)
        self.assertEqual((result["status"], result["due"]), ("merged", "2026-12-12"))  # the newer email's date
        self.assertEqual(load_sender_answers(self.database), {("kim@columbia.edu", "lee@cs.columbia.edu"): True})
        self.sync(DatedGmail({"c": ("Update", "HW 3 was moved to Dec 15.", TA)}, {"c": NOW - DAY}))
        [(title, due, review)] = self.tasks()
        self.assertEqual((title, due), ("HW 3", "2026-12-15"))
        self.assertNotIn("Possible duplicate", review)

    def test_a_second_ta_matched_to_the_professor_joins_the_same_group(self):
        self.first_two()
        resolve_duplicate(self.database, self.flagged(), same=True)
        self.sync(DatedGmail({"d": ("Reminder", "Lab 2 is due Dec 9.", TA2)}, {"d": NOW - 2 * DAY}))
        self.sync(DatedGmail({"e": ("Lab", "Lab 2 is due Dec 10.", PROF)}, {"e": NOW - DAY}))
        resolve_duplicate(self.database, self.flagged(), same=True)
        # Kim and Ray were each matched only to Lee, but count as one source with each other too.
        self.sync(DatedGmail({"f": ("Update", "HW 3 was moved to Dec 16.", TA2)}, {"f": NOW}))
        self.assertIn(("HW 3", "2026-12-16", ""), self.tasks())

    def test_different_task_keeps_both_and_does_not_ask_again(self):
        self.first_two()
        result = resolve_duplicate(self.database, self.flagged(), same=False)
        self.assertEqual(result["status"], "kept")
        self.assertEqual([(t, d, r) for t, d, r in self.tasks()], [("HW 3", "2026-12-11", ""), ("HW 3", "2026-12-12", "")])
        self.sync(DatedGmail({"g": ("Lab", "Lab 4 is due Dec 20.", PROF)}, {"g": NOW - DAY}))
        self.sync(DatedGmail({"h": ("Lab", "Lab 4 is due Dec 21.", TA)}, {"h": NOW}))
        self.assertEqual([r for t, _, r in self.tasks() if t == "Lab 4"], ["", ""])

    def test_a_platform_answer_settles_the_task_but_is_not_remembered(self):
        self.sync(DatedGmail({"a": ("Lab", "HW 3 is due Dec 11.", PROF)}, {"a": NOW - 3 * DAY}))
        self.sync(DatedGmail({"b": ("New", "HW 3 is due Dec 12.", GRADESCOPE)}, {"b": NOW - 2 * DAY}))
        result = resolve_duplicate(self.database, self.flagged(), same=True)
        self.assertEqual((result["status"], result["remembered"]), ("merged", None))
        self.assertEqual(load_sender_answers(self.database), {})

    def test_an_answer_on_an_out_of_date_screen_changes_nothing(self):
        self.first_two()
        stale = {**self.flagged(), "review": "something else"}
        self.assertEqual(resolve_duplicate(self.database, stale, same=True)["status"], "changed")
        self.assertEqual(len(self.tasks()), 2)

class NoteTest(Sync):
    def test_saving_a_date_clears_a_date_note_without_leaving_part_of_it(self):
        from datetime import date
        from secretary.storage.task_store import update_task_due
        self.sync(DatedGmail({"a": ("Lab", "Lab 6 is due Dec 9.", LINALG)}, {"a": NOW - 3 * DAY}))
        self.sync(DatedGmail({"b": ("Correction", "Lab 6 is due Dec 12.", LINALG)}, {"b": NOW - DAY}))
        [task] = list_tasks(self.database)
        self.assertTrue(task["review"].endswith("; check"))
        self.assertTrue(update_task_due(self.database, task, date(2026, 12, 13)))
        self.assertIsNone(list_tasks(self.database)[0]["review"])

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
