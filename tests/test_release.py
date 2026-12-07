import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from evaluate import grade
from secretary.agent.secretary_agent import run_turn
from secretary.pipeline import import_sample_inbox
from secretary.storage.task_store import (
    confirmed_plans,
    list_tasks,
    resolve_plan,
    set_task_completion,
    update_task_due,
)
from tests.helpers import scripted


class ReleaseTest(unittest.TestCase):
    def test_today_is_the_real_date_unless_pinned(self):
        from secretary import config

        self.assertEqual(config.DEMO_DATE, date(2026, 12, 4))  # tests/__init__.py pins the cases' day
        with patch.dict("os.environ", {config.TODAY_ENV: "2026-12-07"}):
            self.assertEqual(config.current_date(), date(2026, 12, 7))
        with patch.dict("os.environ", {config.TODAY_ENV: ""}):
            self.assertLessEqual(abs((config.current_date() - date.today()).days), 1)  # New York vs. local

    def test_completed_task_does_not_appear_in_open_memory(self):
        with TemporaryDirectory() as directory:
            database = Path(directory) / "tasks.sqlite3"
            import_sample_inbox(database)
            set_task_completion(database, "sample-algebra", True)
            self.assertNotIn("sample-algebra", [task["source_id"] for task in list_tasks(database, include_completed=False)])
            self.assertTrue(next(task for task in list_tasks(database) if task["source_id"] == "sample-algebra")["completed"])

    def test_benchmark_targets(self):
        metrics = grade()
        self.assertGreaterEqual(metrics["cases"], 30)
        self.assertGreaterEqual(metrics["recall"], 0.90)
        self.assertGreaterEqual(metrics["precision"], 0.85)
        self.assertGreaterEqual(metrics["explicit_date_accuracy"], 0.90)
        # Proposal section 6 also asks for source-link accuracy and irrelevant messages in the set.
        self.assertGreaterEqual(metrics["link_accuracy"], 0.90)
        self.assertGreaterEqual(metrics["irrelevant_cases"], 5)
        self.assertTrue(metrics["meets_proposal_targets"])

    def test_chat_approval_and_unrequested_creation_cannot_write(self):
        create_anyway = scripted(
            [("extract_action_items", {"text": "Unexpected task", "source_id": "chat"})],
            [("upsert_task", {"candidate_id": "c1"})],
        )
        with TemporaryDirectory() as directory:
            database = Path(directory) / "tasks.sqlite3"
            turn = run_turn("Show the tasks due 2026-12-11.", database, model=create_anyway)
            self.assertEqual(turn.outcomes, [])
            self.assertIn("refused", turn.events[0]["result"])
            self.assertEqual(list_tasks(database), [])
            turn = run_turn("Confirm the draft in chat.", database, model=create_anyway)
            self.assertIn("Approve or Reject", turn.text)
            self.assertEqual(turn.events, [])
            self.assertEqual(confirmed_plans(database), [])

    def test_confirmed_replacement_keeps_one_session_per_day(self):
        plan_request = scripted(
            [("retrieve_context", {})], [("build_plan", {"horizon": "saturday", "availability": "one hour"})]
        )
        with TemporaryDirectory() as directory:
            database = Path(directory) / "tasks.sqlite3"
            import_sample_inbox(database)
            task = next(row for row in list_tasks(database) if row["due"] is None)
            update_task_due(database, task, date(2026, 12, 8))
            for _ in range(2):
                turn = run_turn("Plan one hour on Saturday.", database, model=plan_request)
                self.assertEqual(resolve_plan(database, turn.plan["plan_id"], approve=True), "confirmed")
            self.assertEqual(len(confirmed_plans(database)), 1)

    def test_dates_are_shown_in_english_whatever_the_locale(self):
        # strftime("%a") printed Chinese weekdays on a computer with a Chinese locale.
        from secretary.processing.dates import day_name, month_name, short_date

        self.assertEqual(short_date(date(2026, 12, 5)), "Sat, Dec 5")
        self.assertEqual((day_name(date(2026, 12, 6), False), month_name(date(2026, 12, 6), False)), ("Sunday", "December"))
        with patch("time.strftime", side_effect=AssertionError("locale-dependent")):
            self.assertEqual(short_date(date(2026, 12, 7)), "Mon, Dec 7")
