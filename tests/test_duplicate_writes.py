"""Regressions for retries, aliases, and concurrent duplicate task writes."""

import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from secretary.agent.secretary_agent import run_turn
from secretary.agent.tools import Mailbox, Workflow
from secretary.processing.email_parser import message_records
from secretary.storage.task_store import import_records, list_tasks, save_manual_task
from tests.helpers import scripted


class DuplicateWriteTest(unittest.TestCase):
    def setUp(self):
        self.database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"

    def add(self, title):
        return run_turn("Add HW 3 for COMS 4995 due 2026-12-10", self.database, model=scripted(
            [("extract_action_items", {"source_id": "chat", "text": title})],
            [("upsert_task", {"candidate_id": "c1"})],
        ), extract_model=None)

    def test_chat_alias_does_not_create_a_second_task(self):
        save_manual_task(self.database, "Homework 3", date(2026, 12, 10), course="COMS 4995")
        self.add("HW 3")
        self.assertEqual(len(list_tasks(self.database)), 1)

    def test_chat_does_not_duplicate_an_email_task(self):
        import_records(self.database, message_records("one", "[COMS 4995] Course", "HW 3 is due 2026-12-10."))
        self.add("HW 3")
        self.assertEqual(len(list_tasks(self.database)), 1)

    def test_adding_a_completed_task_again_does_not_reopen_it(self):
        from secretary.storage.task_store import set_task_completion
        save_manual_task(self.database, "Homework 3", date(2026, 12, 10), course="COMS 4995")
        original = list_tasks(self.database)[0]
        set_task_completion(self.database, original["source_id"], True)
        self.add("HW 3")
        tasks = list_tasks(self.database)
        self.assertEqual(len(tasks), 1)
        self.assertTrue(tasks[0]["completed"])

    def test_manual_aliases_are_safe_across_concurrent_writers(self):
        save_manual_task(self.database, "Homework 3", date(2026, 12, 10), course="COMS 4995")
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda title: save_manual_task(self.database, title, date(2026, 12, 10), course="COMS 4995"),
                          ["HW 3", "HW3", "Homework #3", "Homework 3"]))
        self.assertEqual(len(list_tasks(self.database)), 1)

    def test_concurrent_extraction_of_one_email_runs_once(self):
        workflow = Workflow(self.database, mailbox=Mailbox("sample"))
        workflow.list_gmail_messages()
        from secretary.processing.email_parser import extract_tasks

        def slow_extract(*args):
            time.sleep(0.03)
            return extract_tasks(*args)

        with patch("secretary.agent.tools.extract_tasks", side_effect=slow_extract) as extract:
            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(workflow.extract_email, ["sample-algebra"] * 4))
        self.assertEqual(extract.call_count, 1)
        self.assertEqual(len(workflow.candidates), 1)
        self.assertTrue(all(result == results[0] for result in results))
