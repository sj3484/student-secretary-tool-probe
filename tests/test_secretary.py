import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import FunctionModel

from secretary.agent.secretary_agent import answer_question
from secretary.pipeline import import_sample_inbox
from secretary.storage.task_store import list_tasks


class SecretaryTest(unittest.TestCase):
    def test_import_is_repeatable_and_preserves_uncertain_dates(self):
        with TemporaryDirectory() as directory:
            database = Path(directory) / "tasks.sqlite3"
            self.assertEqual(import_sample_inbox(database), 3)
            self.assertEqual(import_sample_inbox(database), 0)
            tasks = list_tasks(database)
            self.assertEqual(len(tasks), 3)
            homework = next(task for task in tasks if task["source_id"] == "sample-homework")
            self.assertIsNone(homework["due"])
            self.assertEqual(homework["excerpt"], "Homework 3 is due next week.")

    def test_chat_tool_reads_the_database_and_excludes_other_weeks(self):
        def model(messages, _info):
            result = next(
                (part for part in messages[-1].parts if isinstance(part, ToolReturnPart)),
                None,
            )
            if result is None:
                return ModelResponse(parts=[ToolCallPart("find_tasks", {"period": "this_week"})])
            titles = [task["title"] for task in result.content["dated"]]
            return ModelResponse(parts=[TextPart(", ".join(titles))])

        with TemporaryDirectory() as directory:
            database = Path(directory) / "tasks.sqlite3"
            import_sample_inbox(database)
            trace = []
            reply = answer_question("What is due this week?", database, model=FunctionModel(model), trace=trace)
            self.assertEqual(
                trace,
                [("find_tasks", "requested"), ("find_tasks", "success"), ("output_check", "passed")],
            )
            self.assertEqual(reply.check, "passed")
            self.assertEqual(reply.text, "Linear Algebra Problem Set")
            self.assertEqual(reply.lookup["dated"][0]["due"], "2026-12-06")
            self.assertEqual(reply.lookup["needs_review"][0]["title"], "Homework 3")


    def test_creation_waits_for_one_clear_date_and_can_be_retried(self):
        def model(messages, _info):
            result = next(
                (part for part in messages[-1].parts if isinstance(part, ToolReturnPart)),
                None,
            )
            if result is None:
                return ModelResponse(parts=[ToolCallPart("create_task", {"title": "数据库作业"})])
            return ModelResponse(parts=[TextPart(result.content["status"])])

        test_model = FunctionModel(model)
        with TemporaryDirectory() as directory:
            database = Path(directory) / "tasks.sqlite3"
            first = answer_question("加一个数据库作业，下周交", database, model=test_model)
            self.assertEqual(first.creation["status"], "needs_date")
            self.assertEqual(list_tasks(database), [])

            second = answer_question(
                "12月11日", database, pending_title=first.creation["title"], model=test_model
            )
            self.assertEqual(second.creation["status"], "created")
            self.assertEqual(list_tasks(database, "next_week")[0]["due"], "2026-12-11")
            self.assertEqual(list_tasks(database)[0]["source_subject"], "Manual entry")

            retry = answer_question("加一个数据库作业，12月11日交", database, model=test_model)
            self.assertEqual(retry.creation["status"], "already_exists")
            self.assertEqual(len(list_tasks(database)), 1)


if __name__ == "__main__":
    unittest.main()
