"""Busy for part of a planned day ("I'm busy from 12 to 2 tmr"): confirmed plans change only by hand. The chat
names the blocks that overlap and points to Plan → Edit schedule; edit_plan_block makes the change.
Today is fixed at Fri 2026-12-04 08:00."""
import os
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from secretary.agent.plan_changes import busy_span, time_problem
from secretary.agent.planner import make_plan
from secretary.agent.secretary_agent import run_turn
from secretary.storage.task_store import confirmed_plans, edit_plan_block, import_records, latest_plan, resolve_plan


class BusyTimeTest(unittest.TestCase):
    def setUp(self):
        env = {k: v for k, v in os.environ.items() if k not in ("GEMINI_API_KEY", "ANTHROPIC_API_KEY")}
        self.enterContext(patch.dict(os.environ, {**env, "STUDENT_SECRETARY_TODAY": "2026-12-04T08:00"}, clear=True))
        self.database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        import_records(self.database, [
            {"source_id": f"hw{n}", "source_subject": "Course", "excerpt": f"Homework {n} is due December 31.",
             "title": f"Homework {n}", "due": "2026-12-31"} for n in range(1, 4)
        ])
        plan = make_plan(self.database, "tomorrow", 180, "11:00")  # Sat Dec 5, 11:00-14:00.
        resolve_plan(self.database, plan["plan_id"], approve=True)
        self.plan_id = plan["plan_id"]

    def blocks(self):
        return [(b["start"], b["end"]) for p in confirmed_plans(self.database) for b in p["blocks"]]

    def block(self, index):
        plan = confirmed_plans(self.database)[0]
        return {**plan["blocks"][index], "day": plan["blocks"][index].get("day", plan["day"])}

    def test_busy_span_reads_common_wordings(self):
        self.assertEqual(busy_span("busy from 12 to 2"), ("12:00", "14:00"))
        self.assertEqual(busy_span("busy 12pm-2pm"), ("12:00", "14:00"))
        self.assertEqual(busy_span("from 11 to 1pm"), ("11:00", "13:00"))
        self.assertEqual(busy_span("noon to 1:30"), ("12:00", "13:30"))
        self.assertIsNone(busy_span("busy for 2 hours"))

    def test_busy_span_clock_edge_cases(self):
        self.assertEqual(busy_span("from 01:30 to 03:00"), ("01:30", "03:00"))  # 24-hour times are taken as written
        self.assertEqual(busy_span("from 1:30 to 3"), ("13:30", "15:00"))
        self.assertEqual(busy_span("from 9 to 5"), ("09:00", "17:00"))
        self.assertEqual(busy_span("from noon to midnight"), ("12:00", "23:59"))
        self.assertEqual(busy_span("on 2026-12-05 from 12 to 2"), ("12:00", "14:00"))  # the date is not a time
        self.assertIsNone(busy_span("I can't study 2 to 3 hours"))
        for text in ("from 14:00 to 13:00", "from 18:00 to 08:00", "from 10pm to 2am", "from 12:00 to 12:00"):
            self.assertIsInstance(busy_span(text), str, text)  # a reason, never a guessed span

    def test_unusable_busy_span_changes_nothing(self):
        before = self.blocks()
        for text in ("I'm busy from 14:00 to 13:00 tomorrow", "I'm busy from 18:00 to 08:00 tomorrow",
                     "I'm busy from 10pm to 2am tomorrow"):
            turn = run_turn(text, self.database, model=None)
            self.assertIn("doesn't work", turn.text, text)
            self.assertEqual(self.blocks(), before)
            self.assertEqual(latest_plan(self.database)["id"], self.plan_id)  # no "clear the day" draft

    def test_second_busy_span_keeps_the_day(self):
        turn = run_turn("I'm busy from 12 to 2 tomorrow and from 3 to 4", self.database, model=None)
        self.assertIn("12:00–14:00, 15:00–16:00", turn.text)

    def test_time_problem_for_planning_requests(self):
        self.assertIn("ends before it starts", time_problem("plan study tomorrow from 18:00 to 08:00"))
        self.assertIn("not a time of day", time_problem("plan 2 hours tomorrow from 25:00"))
        for text in ("plan study tomorrow from 10:00 to 12:00", "plan 2 hours from 2pm", "plan study dec 5 to 7"):
            self.assertIsNone(time_problem(text), text)

    def test_busy_hours_name_the_overlap_and_change_nothing(self):
        before = self.blocks()
        turn = run_turn("I'm busy from 12 to 2 tmr", self.database, model=None)
        self.assertIn("2 confirmed study blocks overlap", turn.text)
        self.assertIn("Plan → Edit schedule", turn.text)
        self.assertEqual(self.blocks(), before)
        self.assertEqual(latest_plan(self.database)["id"], self.plan_id)  # No draft was made.

    def test_between_and_wording(self):
        turn = run_turn("I can't study between 11 and 1pm tomorrow", self.database, model=None)
        self.assertIn("11:00–13:00", turn.text)
        self.assertEqual(turn.plan["status"], "manual_change")

    def test_busy_time_outside_the_session(self):
        turn = run_turn("I'm busy from 6 to 8 tomorrow", self.database, model=None)
        self.assertIn("nothing needs to change", turn.text)

    def test_edit_a_block_by_hand(self):
        result = edit_plan_block(self.database, self.plan_id, 1, self.block(1), start="14:00", end="15:00")
        self.assertEqual(result["status"], "saved")
        self.assertEqual(self.blocks(), [("11:00", "12:00"), ("13:00", "14:00"), ("14:00", "15:00")])

    def test_hand_edits_are_checked(self):
        cases = [("13:30", "14:30", "overlaps"), ("15:00", "14:00", "after the start"), ("1pm", "2pm", "HH:MM"),
                 ("15:00", "15:10", "15 minutes")]
        for start, end, reason in cases:
            with self.subTest(start=start, end=end):
                result = edit_plan_block(self.database, self.plan_id, 1, self.block(1), start=start, end=end)
                self.assertEqual(result["status"], "invalid")
                self.assertIn(reason, result["reason"])
        passed = edit_plan_block(self.database, self.plan_id, 1, self.block(1), start="09:00", end="10:00",
                                 now=datetime(2026, 12, 5, 9, 30))
        self.assertIn("already passed", passed["reason"])
        stale = edit_plan_block(self.database, self.plan_id, 1, {**self.block(1), "start": "10:00"}, start="15:00", end="16:00")
        self.assertEqual(stale["status"], "stale")
        self.assertEqual(self.blocks(), [("11:00", "12:00"), ("12:00", "13:00"), ("13:00", "14:00")])

    def test_remove_a_block_by_hand(self):
        result = edit_plan_block(self.database, self.plan_id, 1, self.block(1), remove=True)
        self.assertEqual(result["status"], "removed")
        self.assertEqual(self.blocks(), [("11:00", "12:00"), ("13:00", "14:00")])


if __name__ == "__main__":
    unittest.main()
