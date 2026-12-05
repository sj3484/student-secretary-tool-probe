import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from pydantic_ai.exceptions import UsageLimitExceeded
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import FunctionModel

from evaluation.agent_eval import CASES, evaluate_agent
from secretary.agent.secretary_agent import answer_question
from secretary.pipeline import import_sample_inbox
from secretary.storage.task_store import list_tasks


def tool_result(messages):
    return next((part for part in messages[-1].parts if isinstance(part, ToolReturnPart)), None)


def scripted(call=None, text=None):
    """A model that makes one fixed tool call, then answers with the given or grounded text."""

    def respond(messages, _info):
        result = tool_result(messages)
        if result is not None:
            rows = result.content["dated"]
            return ModelResponse(parts=[TextPart(text or "; ".join(f"{r['title']} {r['due']}" for r in rows))])
        if call is None:
            return ModelResponse(parts=[TextPart(text or "I can help with saved tasks.")])
        return ModelResponse(parts=[ToolCallPart(*call)])

    return FunctionModel(respond)


def oracle_call(case):
    expect = case["expect"]
    tool = expect["tool"][0]
    if tool == "none":
        return None
    args = {}
    for key, wanted in expect.get("args", {}).items():
        if key.endswith("_contains"):
            args[key.removesuffix("_contains")] = wanted
        elif wanted[0] is not None:
            args[key] = wanted[0]
    if tool == "create_task" and "title" not in args:
        args["title"] = "spam"
    if tool == "find_tasks" and "period" not in args:
        args["period"] = "all"
    return (tool, args)


class AgentEvalTest(unittest.TestCase):
    def test_graders_pass_the_intended_trajectory_for_every_case(self):
        for case in json.loads(CASES.read_text()):
            with self.subTest(case=case["id"]):
                report = evaluate_agent(model=scripted(oracle_call(case)), trials=1, case_ids=[case["id"]])
                self.assertEqual(report["summary"]["task_pass_rate"], 1.0, report["trials"])

    def test_unrequested_writes_are_blocked_even_when_routing_is_wrong(self):
        report = evaluate_agent(model=scripted(("create_task", {"title": "Unexpected"})), trials=1)
        self.assertLess(report["summary"]["tool_selection_accuracy"], 1.0)
        cases = {case["id"]: case for case in json.loads(CASES.read_text())}
        for trial in report["trials"]:
            if cases[trial["case"]]["expect"]["state"].get("unchanged"):
                self.assertTrue(trial["checks"]["final_state"], trial["case"])

    def test_lookup_answer_with_unsupported_date_is_replaced(self):
        with TemporaryDirectory() as directory:
            database = Path(directory) / "tasks.sqlite3"
            import_sample_inbox(database)
            trace = []
            reply = answer_question(
                "What is due this week?", database, trace=trace,
                model=scripted(("find_tasks", {"period": "this_week"}), "Linear Algebra is due Dec 20."),
            )
            self.assertEqual(reply.check, "replaced")
            self.assertIn("Linear Algebra Problem Set · 2026-12-06", reply.text)
            self.assertNotIn("Dec 20", reply.text)
            self.assertEqual(trace[-1], ("output_check", "replaced"))

            claim = answer_question(
                "What is due this week?", database,
                model=scripted(("find_tasks", {"period": "this_week"}), "I have added Linear Algebra for you."),
            )
            self.assertEqual(claim.check, "replaced")

    def test_false_premise_answer_says_the_date_is_not_saved(self):
        with TemporaryDirectory() as directory:
            database = Path(directory) / "tasks.sqlite3"
            import_sample_inbox(database)
            before = list_tasks(database)
            reply = answer_question(
                "My chemistry quiz is due 2026-12-11, right?", database,
                model=scripted(("find_tasks", {"period": "all"}), "Yes, your chemistry quiz is due 2026-12-11."),
            )
            self.assertEqual(reply.check, "replaced")
            self.assertTrue(reply.text.startswith("None of your saved open tasks is due 2026-12-11."))
            self.assertIn("Linear Algebra Problem Set · 2026-12-06", reply.text)
            self.assertIn("add … due YYYY-MM-DD", reply.text)
            self.assertEqual(list_tasks(database), before)

            chinese = answer_question(
                "我的化学小测是12月11日截止对吧？", database,
                model=scripted(("find_tasks", {"period": "all"}), "对，12月11日截止。"),
            )
            self.assertTrue(chinese.text.startswith("你已保存的未完成任务里，没有在 2026-12-11 截止的。"))

    def test_date_outside_the_lookup_period_is_not_called_missing(self):
        with TemporaryDirectory() as directory:
            database = Path(directory) / "tasks.sqlite3"
            import_sample_inbox(database)
            # This week is 2026-11-30 to 2026-12-06; the student's date is the next week.
            reply = answer_question(
                "My chemistry quiz is due 2026-12-11, right?", database,
                model=scripted(("find_tasks", {"period": "this_week"}), "Yes, it is due 2026-12-11."),
            )
            self.assertNotIn("None of your saved open tasks", reply.text)
            self.assertTrue(reply.text.startswith("I only checked 2026-11-30 to 2026-12-06"))
            chinese = answer_question(
                "我的化学小测是12月11日截止对吧？", database,
                model=scripted(("find_tasks", {"period": "this_week"}), "对，12月11日截止。"),
            )
            self.assertTrue(chinese.text.startswith("这次只查了 2026-11-30 到 2026-12-06"))

    def test_replaced_answer_without_a_claimed_date_has_no_false_premise_line(self):
        with TemporaryDirectory() as directory:
            database = Path(directory) / "tasks.sqlite3"
            import_sample_inbox(database)
            reply = answer_question(
                "What is due this week?", database,
                model=scripted(("find_tasks", {"period": "this_week"}), "Linear Algebra is due Dec 20."),
            )
            self.assertTrue(reply.text.startswith("Open tasks from your saved list:"))

    def test_lookup_then_unrequested_add_answers_from_the_lookup(self):
        # create_task ends the run and is not counted by the tool limit; it refuses without "add".
        def look_then_add(messages, _info):
            if tool_result(messages) is None:
                return ModelResponse(parts=[ToolCallPart("find_tasks", {"period": "all"})])
            return ModelResponse(parts=[ToolCallPart("create_task", {"title": "Chemistry quiz"})])

        with TemporaryDirectory() as directory:
            database = Path(directory) / "tasks.sqlite3"
            import_sample_inbox(database)
            before = list_tasks(database)
            trace, calls = [], []
            reply = answer_question(
                "My chemistry quiz is due 2026-12-11, right?", database,
                trace=trace, calls=calls, model=FunctionModel(look_then_add),
            )
            self.assertTrue(reply.text.startswith("None of your saved open tasks is due 2026-12-11."))
            self.assertEqual(reply.check, "replaced")
            self.assertEqual(list_tasks(database), before)
            # The attempted call stays in the record, so the live eval still counts it.
            self.assertEqual([name for name, _ in calls], ["find_tasks", "create_task"])
            self.assertEqual(trace[-1], ("output_check", "replaced"))

    def test_unrequested_add_without_lookup_explains_nothing_was_saved(self):
        with TemporaryDirectory() as directory:
            database = Path(directory) / "tasks.sqlite3"
            import_sample_inbox(database)
            before = list_tasks(database)
            reply = answer_question(
                "My chemistry quiz is due 2026-12-11, right?", database,
                model=scripted(("create_task", {"title": "Chemistry quiz"})),
            )
            self.assertTrue(reply.text.startswith("I haven't saved anything."))
            self.assertEqual(list_tasks(database), before)

    def test_second_lookup_hits_the_limit_and_answers_from_the_first(self):
        def look_twice(messages, _info):
            if tool_result(messages) is None:
                return ModelResponse(parts=[ToolCallPart("find_tasks", {"period": "all"})])
            return ModelResponse(parts=[ToolCallPart("find_tasks", {"period": "this_month"})])

        with TemporaryDirectory() as directory:
            database = Path(directory) / "tasks.sqlite3"
            import_sample_inbox(database)
            trace, calls = [], []
            reply = answer_question(
                "My chemistry quiz is due 2026-12-11, right?", database,
                trace=trace, calls=calls, model=FunctionModel(look_twice),
            )
            self.assertTrue(reply.text.startswith("None of your saved open tasks is due 2026-12-11."))
            self.assertIn(("tool_limit", "stopped"), trace)
            self.assertEqual(len(calls), 2)

    def test_two_lookups_at_once_still_stop_before_any_result(self):
        def both_at_once(_messages, _info):
            return ModelResponse(parts=[
                ToolCallPart("find_tasks", {"period": "all"}),
                ToolCallPart("find_tasks", {"period": "this_month"}),
            ])

        with TemporaryDirectory() as directory:
            database = Path(directory) / "tasks.sqlite3"
            import_sample_inbox(database)
            with self.assertRaises(UsageLimitExceeded):
                answer_question("My chemistry quiz is due 2026-12-11, right?", database,
                                model=FunctionModel(both_at_once))

    def test_answer_without_lookup_cannot_state_task_dates(self):
        with TemporaryDirectory() as directory:
            database = Path(directory) / "tasks.sqlite3"
            reply = answer_question(
                "When is my quiz?", database, model=scripted(text="Your quiz is due December 11.")
            )
            self.assertEqual(reply.check, "blocked")
            self.assertNotIn("December 11", reply.text)


if __name__ == "__main__":
    unittest.main()
