import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import FunctionModel

from evaluation.agent_eval import CASES, evaluate_agent
from secretary.agent.secretary_agent import answer_question
from secretary.pipeline import import_sample_inbox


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
