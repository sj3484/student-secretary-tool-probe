"""Chat gaps found in team testing on 2026-12-07: relative due dates, tasks added without a date,
and requests chat cannot carry out (delete, rename, move, mark done)."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from secretary.agent.guardrails import explicit_due_date, unsupported_change
from secretary.agent.secretary_agent import run_turn
from secretary.agent.tools import chat_title
from secretary.pipeline import import_sample_inbox
from secretary.storage.task_store import list_tasks
from tests.helpers import scripted


def add(text: str):
    return scripted([("extract_action_items", {"text": text, "source_id": "chat"})], [("upsert_task", {"candidate_id": "c1"})])


class RelativeDueDateTest(unittest.TestCase):
    # The tests fix today at Friday 2026-12-04.
    def test_words_and_dotted_dates(self):
        for message, expected in (
            ("Add HW3 due tomorrow", "2026-12-05"),
            ("Add HW3 due today", "2026-12-04"),
            ("Add the reading due tonight", "2026-12-04"),
            ("Add HW3 due the day after tomorrow", "2026-12-06"),
            ("Add HW3 due 12.9", "2026-12-09"),
            ("12.9", "2026-12-09"),
        ):
            with self.subTest(message=message):
                self.assertEqual(str(explicit_due_date(message)), expected)

    def test_not_dates(self):
        self.assertIsNone(explicit_due_date("Add homework 3.5"))
        self.assertIsNone(explicit_due_date("Add HW3 due tomorrow or Friday"))  # two days: ask
        self.assertEqual(str(explicit_due_date("Add tonight's reading due Friday")), "2026-12-04")

    def test_titles_drop_the_relative_day(self):
        self.assertEqual(chat_title("HW3 due tomorrow"), "HW3")
        self.assertEqual(chat_title("hw3 due 12.9"), "hw3")
        self.assertEqual(chat_title("Tonight's reading"), "Tonight's reading")

    def test_adding_a_task_due_tomorrow_saves_it(self):
        database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        turn = run_turn("Add HW3 due tomorrow", database, model=add("HW3"))
        self.assertEqual(turn.outcomes[0]["status"], "created")
        self.assertEqual([(t["title"], t["due"]) for t in list_tasks(database)], [("HW3", "2026-12-05")])

    def test_tomorrow_answers_the_pending_date_question(self):
        database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        run_turn("Add an essay", database, model=add("essay"))
        turn = run_turn("tomorrow", database, pending_title="Essay", model=None)
        self.assertEqual(turn.outcomes[0]["status"], "updated")
        self.assertEqual([(t["title"], t["due"]) for t in list_tasks(database)], [("Essay", "2026-12-05")])


class UndatedTaskTest(unittest.TestCase):
    def setUp(self):
        self.database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"

    def test_a_task_without_a_date_waits_under_needs_a_date(self):
        turn = run_turn("Add an essay", self.database, model=add("essay"))
        self.assertEqual(turn.outcomes[0]["status"], "created")
        self.assertEqual(turn.clarify, {"kind": "due_date", "title": "Essay"})
        self.assertIn("Needs details", turn.text)
        self.assertEqual([(t["title"], t["due"]) for t in list_tasks(self.database)], [("Essay", None)])

    def test_adding_it_again_does_not_duplicate(self):
        run_turn("Add an essay", self.database, model=add("essay"))
        again = run_turn("Add an essay", self.database, model=add("essay"))
        self.assertEqual(again.outcomes[0]["status"], "already_exists")
        self.assertEqual(len(list_tasks(self.database)), 1)

    def test_a_dated_task_with_the_same_name_is_not_duplicated(self):
        run_turn("Add an essay due Dec 11", self.database, model=add("essay"))
        again = run_turn("Add an essay", self.database, model=add("essay"))
        self.assertEqual(again.outcomes[0]["status"], "already_exists")
        self.assertEqual([(t["title"], t["due"]) for t in list_tasks(self.database)], [("Essay", "2026-12-11")])

    def test_a_later_dated_add_fills_in_the_date(self):
        run_turn("Add an essay", self.database, model=add("essay"))
        later = run_turn("Add an essay due Dec 11", self.database, model=add("essay"))
        self.assertEqual(later.outcomes[0]["status"], "updated")
        self.assertEqual([(t["title"], t["due"]) for t in list_tasks(self.database)], [("Essay", "2026-12-11")])


class UnsupportedChangeTest(unittest.TestCase):
    def test_changes_chat_cannot_make(self):
        for message, hint in (
            ("switch hw3 to Friday", "new due date"),
            ("change hw3's due date to Dec 12", "Details sets the due date"),
            ("rename hw3 to Homework 3", "Correct"),
            ("mark hw3 as done", "checkbox"),
        ):
            with self.subTest(message=message):
                reply = unsupported_change(message)
                self.assertIn("Chat can't", reply)
                self.assertIn(hint, reply)
                self.assertIn("In chat I can add a task", reply)

    def test_other_requests_go_to_the_agent(self):
        for message in ("What is due this week?", "Add hw3 due tomorrow", "move my study block to 3pm",
                        "update my plan", "Check my email", "Delete all emails", "delete hw3",
                        "Can you remove the chemistry quiz?"):
            with self.subTest(message=message):
                self.assertIsNone(unsupported_change(message))

    def test_no_task_list_and_no_model_call(self):
        database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        import_sample_inbox(database)
        before = list_tasks(database)
        # A model that would list the tasks is never called.
        turn = run_turn("delete homework 3", database, model=scripted([("retrieve_context", {})], text="Here are your tasks."))
        self.assertEqual(turn.deletion["status"], "confirm")
        self.assertIn("Reply “confirm”", turn.text)
        self.assertEqual(turn.model_requests, 0)
        self.assertEqual(list_tasks(database), before)


if __name__ == "__main__":
    unittest.main()
