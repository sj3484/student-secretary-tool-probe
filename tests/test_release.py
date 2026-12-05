import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import URLError

from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from secretary.pipeline import read_course_schedule
from secretary.processing.schedule_parser import parse_course_schedule
from evaluate import grade
from secretary.agent.secretary_agent import answer_question
from secretary.pipeline import import_sample_inbox
from secretary.storage.task_store import (
    confirmed_plans,
    import_records,
    list_tasks,
    resolve_plan,
    set_task_completion,
    update_task_due,
)


class ReleaseTest(unittest.TestCase):
    def test_public_schedule_parser_and_replay(self):
        entries = "".join(
            f'<tr><td>1</td><td>{day}</td><td>Class</td><td><span class="hw-due">{task} Due</span></td></tr>'
            for day, task in (("Oct 5", "HW 1"), ("Nov 2", "HW 3"), ("Nov 16", "Project Proposal"), ("Dec 14", "Final Project"))
        )
        records = parse_course_schedule(f"<table>{entries}</table>")
        self.assertEqual(records[-1]["due"], "2026-12-14")
        with TemporaryDirectory() as directory:
            database = Path(directory) / "tasks.sqlite3"
            self.assertEqual(import_records(database, records, refresh_dates=True), 4)
            self.assertEqual(import_records(database, records, refresh_dates=True), 0)
            original = list_tasks(database)[0]
            update_task_due(database, original, date(2026, 12, 15))
            records[0]["due"] = "2026-10-06"
            self.assertEqual(import_records(database, records, refresh_dates=True), 1)
            edited = next(row for row in list_tasks(database) if row["source_id"] == original["source_id"])
            self.assertEqual(edited["due"], "2026-12-15")

    def test_network_failure_uses_snapshot(self):
        with patch("secretary.sources.course_schedule.urlopen", side_effect=URLError("offline")):
            tasks, mode = read_course_schedule()
        self.assertEqual(mode, "snapshot")
        self.assertIn("Final Project", [task["title"] for task in tasks])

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
        def create_anyway(_messages, _info):
            return ModelResponse(parts=[ToolCallPart("create_task", {"title": "Unexpected task"})])

        with TemporaryDirectory() as directory:
            database = Path(directory) / "tasks.sqlite3"
            model = FunctionModel(create_anyway)
            reply = answer_question("Show the tasks due 2026-12-11.", database, model=model)
            self.assertIsNone(reply.creation)
            self.assertEqual(list_tasks(database), [])
            reply = answer_question("Confirm the draft in chat.", database, model=model)
            self.assertIn("Confirm plan", reply.text)
            self.assertEqual(confirmed_plans(database), [])

    def test_confirmed_replacement_keeps_one_session_per_day(self):
        def plan_request(_messages, _info):
            return ModelResponse(parts=[ToolCallPart("propose_plan", {"available_minutes": 60})])

        with TemporaryDirectory() as directory:
            database = Path(directory) / "tasks.sqlite3"
            import_sample_inbox(database)
            task = next(row for row in list_tasks(database) if row["due"] is None)
            update_task_due(database, task, date(2026, 12, 8))
            model = FunctionModel(plan_request)
            for _ in range(2):
                reply = answer_question("Plan one hour on Saturday.", database, model=model)
                self.assertEqual(resolve_plan(database, reply.planning["plan_id"], approve=True), "confirmed")
            self.assertEqual(len(confirmed_plans(database)), 1)
