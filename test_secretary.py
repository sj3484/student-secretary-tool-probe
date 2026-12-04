import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import FunctionModel

from secretary_agent import answer_question
from tasks import import_sample_inbox, list_tasks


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
            reply = answer_question("What is due this week?", database, model=FunctionModel(model))
            self.assertEqual(reply.text, "Linear Algebra Problem Set")
            self.assertEqual(reply.lookup["dated"][0]["due"], "2026-12-06")
            self.assertEqual(reply.lookup["needs_review"][0]["title"], "Homework 3")


if __name__ == "__main__":
    unittest.main()
