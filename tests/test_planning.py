import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import FunctionModel

from secretary.agent.planner import parse_availability, replan_stale
from secretary.agent.secretary_agent import answer_question
from secretary.pipeline import import_sample_inbox
from secretary.storage.task_store import latest_plan, list_tasks, resolve_plan, update_task_due


class PlanningTest(unittest.TestCase):
    def setUp(self):
        storage = self.enterContext(TemporaryDirectory())
        self.database = Path(storage) / "tasks.sqlite3"
        import_sample_inbox(self.database)

    def change_due(self, title, due):
        task = next(task for task in list_tasks(self.database) if task["title"] == title)
        self.assertTrue(update_task_due(self.database, task, due))

    def plan_reply(self, trace=None, **args):
        def model(messages, _info):
            for part in messages[-1].parts:
                if isinstance(part, ToolReturnPart):
                    return ModelResponse(parts=[TextPart("The plan has already been confirmed.")])
            return ModelResponse(parts=[ToolCallPart("propose_plan", args)])

        reply = answer_question(
            "Help me plan this weekend.", self.database, model=FunctionModel(model), trace=trace
        )
        return reply

    def propose(self, **args):
        return self.plan_reply(**args).planning

    def test_missing_time_budget_never_creates_a_draft(self):
        self.assertEqual(self.propose()["status"], "needs_availability")
        self.assertIsNone(latest_plan(self.database))

    def test_undated_task_is_planned_around_then_picked_up_by_replan(self):
        trace = []
        reply = self.plan_reply(trace=trace, available_minutes=120)
        self.assertEqual(trace, [("propose_plan", "requested"), ("propose_plan", "success")])
        draft = reply.planning
        self.assertEqual(draft["status"], "draft")
        self.assertEqual(
            [block["title"] for block in draft["blocks"]], ["Linear Algebra Problem Set", "Databases Reading"]
        )
        self.assertIn({"title": "Homework 3", "reason": "No due date yet; set it in Tasks"}, draft["conflicts"])
        self.assertIn("Not scheduled until they have a due date: Homework 3.", reply.text)
        # Setting the date makes the draft stale on confirm; Replan then schedules Homework 3 by its deadline.
        self.change_due("Homework 3", date(2026, 12, 8))
        self.assertEqual(resolve_plan(self.database, draft["plan_id"], approve=True), "stale")
        revised = replan_stale(self.database, draft["plan_id"])
        self.assertEqual(
            [block["title"] for block in revised["blocks"]], ["Linear Algebra Problem Set", "Homework 3"]
        )

    def test_long_session_is_capped_at_eight_hours(self):
        reply = self.plan_reply(available_minutes=600, start_time="09:00")
        self.assertEqual(reply.planning["status"], "draft")
        self.assertEqual((reply.planning["minutes"], reply.planning["capped_from"]), (480, 600))
        self.assertIn("capped at 8 hours a day", reply.text)

    def test_invalid_time_budget_says_which_check_failed(self):
        cases = [
            ({"available_minutes": 10}, "10 minutes is shorter than the 30-minute minimum."),
            ({"available_minutes": 60, "study_date": "Dec 6"}, "'Dec 6' is not a date in YYYY-MM-DD format."),
            ({"available_minutes": 60, "study_date": "2026-12-01"}, "2026-12-01 is before today (2026-12-04)"),
            ({"available_minutes": 60, "start_time": "2pm"}, "'2pm' is not a start time in HH:MM format."),
            ({"available_minutes": 120, "start_time": "23:00"}, "23:00 plus 120 minutes runs past midnight"),
        ]
        for args, reason in cases:
            with self.subTest(**args):
                reply = self.plan_reply(**args)
                self.assertEqual(reply.planning["status"], "invalid_availability")
                self.assertIn(reason, reply.text)
                self.assertIn(reason, reply.planning["reason"])
        self.assertIsNone(latest_plan(self.database))

    def test_invalid_time_budget_reason_in_chinese(self):
        reply = answer_question(
            "帮我排个计划", self.database,
            model=FunctionModel(lambda messages, _info: ModelResponse(parts=[
                TextPart("ok") if isinstance(messages[-1].parts[0], ToolReturnPart)
                else ToolCallPart("propose_plan", {"available_minutes": 10})
            ])),
        )
        self.assertIn("10 分钟太短，至少需要 30 分钟", reply.text)

    def test_spoken_time_budgets_are_parsed(self):
        cases = {
            "all day": (480, None, "09:00"),
            "the whole day": (480, None, "09:00"),
            "all day Sunday": (480, "sunday", "09:00"),
            "2 hours": (120, None, None),
            "1.5 hrs on Saturday from 15:00": (90, "saturday", "15:00"),
            "90 minutes": (90, None, None),
            "the whole afternoon": (240, None, "13:00"),
            "周日一整天": (480, "sunday", "09:00"),
            "周六下午两个小时": (120, "saturday", "13:00"),
            "一个半小时": (90, None, None),
            "半小时": (30, None, None),
        }
        for text, (minutes, day, start) in cases.items():
            with self.subTest(text=text):
                self.assertEqual(
                    parse_availability(text), {"available_minutes": minutes, "day": day, "start_time": start}
                )
        for text in ("not sure", "whenever", "What is due this week?"):
            with self.subTest(text=text):
                self.assertIsNone(parse_availability(text))

    def test_all_day_reply_makes_a_draft_without_the_model(self):
        def no_model(_messages, _info):
            raise AssertionError("the availability reply should not reach the model")

        self.change_due("Homework 3", date(2026, 12, 8))
        trace = []
        reply = answer_question(
            "all day", self.database, pending_plan=True, model=FunctionModel(no_model), trace=trace
        )
        self.assertEqual(reply.planning["status"], "draft")
        self.assertEqual((reply.planning["day"], reply.planning["start"]), ("2026-12-05", "09:00"))
        self.assertEqual(trace, [("availability_reply", "parsed")])
        self.assertEqual(latest_plan(self.database)["status"], "draft")

    def test_availability_question_gives_examples(self):
        self.assertIn("all day Sunday", self.plan_reply().text)

    def test_draft_has_ordered_blocks_and_reports_capacity_conflict(self):
        self.change_due("Homework 3", date(2026, 12, 8))
        draft = self.propose(available_minutes=120)
        self.assertEqual(draft["status"], "draft")
        self.assertEqual(draft["day"], "2026-12-05")
        self.assertEqual(
            [(block["title"], block["start"], block["end"]) for block in draft["blocks"]],
            [("Linear Algebra Problem Set", "14:00", "15:00"), ("Homework 3", "15:00", "16:00")],
        )
        self.assertEqual(draft["conflicts"][0]["title"], "Databases Reading")
        self.assertEqual(latest_plan(self.database)["status"], "draft")
        self.assertEqual(resolve_plan(self.database, draft["plan_id"], approve=True), "confirmed")
        self.assertEqual(resolve_plan(self.database, draft["plan_id"], approve=True), "confirmed")

    def test_changed_deadline_invalidates_draft_and_new_draft_can_be_confirmed(self):
        self.change_due("Homework 3", date(2026, 12, 8))
        draft = self.propose(available_minutes=120, day="sunday", start_time="15:30")
        self.change_due("Linear Algebra Problem Set", date(2026, 12, 10))
        self.assertEqual(resolve_plan(self.database, draft["plan_id"], approve=True), "stale")
        self.assertEqual(latest_plan(self.database)["changed_tasks"], ["Linear Algebra Problem Set"])
        revised = replan_stale(self.database, draft["plan_id"])
        self.assertEqual(revised["status"], "draft")
        self.assertEqual(revised["replaces_plan_id"], draft["plan_id"])
        self.assertEqual((revised["day"], revised["start"], revised["minutes"]), ("2026-12-06", "15:30", 120))
        self.assertEqual(revised["blocks"][0]["title"], "Homework 3")
        self.assertEqual(replan_stale(self.database, draft["plan_id"]), {"status": "plan_changed"})
        self.assertEqual(latest_plan(self.database)["status"], "draft")
        self.assertEqual(resolve_plan(self.database, revised["plan_id"], approve=True), "confirmed")

    def test_canceled_draft_cannot_be_confirmed(self):
        self.change_due("Homework 3", date(2026, 12, 8))
        draft = self.propose(available_minutes=120, day="sunday", start_time="15:30")
        self.assertEqual((draft["day"], draft["start"]), ("2026-12-06", "15:30"))
        self.assertEqual(resolve_plan(self.database, draft["plan_id"], approve=False), "canceled")
        self.assertEqual(resolve_plan(self.database, draft["plan_id"], approve=True), "canceled")
