"""Plan changes asked for in chat with a confirmed plan: wordings found in the final check (December 14)."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from secretary.agent.planner import make_plan
from secretary.agent.secretary_agent import run_turn
from secretary.storage.task_store import confirmed_plans, import_records, latest_plan, resolve_plan


class PlanChangePhrasingTest(unittest.TestCase):
    def setUp(self):
        env = {k: v for k, v in os.environ.items() if k not in ("GEMINI_API_KEY", "ANTHROPIC_API_KEY")}
        self.enterContext(patch.dict(os.environ, {**env, "STUDENT_SECRETARY_TODAY": "2026-12-04T08:00"}, clear=True))
        self.database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        import_records(self.database, [
            {"source_id": f"hw{n}", "source_subject": "Course", "excerpt": f"Homework {n} is due December 31.",
             "title": f"Homework {n}", "due": "2026-12-31"} for n in range(1, 4)
        ])
        for day, minutes, start in (("tomorrow", 180, "11:00"), ("monday", 120, "15:00")):  # Sat Dec 5, Mon Dec 7
            plan = make_plan(self.database, day, minutes, start)
            resolve_plan(self.database, plan["plan_id"], approve=True)
        self.last = plan["plan_id"]

    def ask(self, message):
        return run_turn(message, self.database, model=None)

    def draft(self):
        plan = latest_plan(self.database)
        return plan if plan["id"] != self.last and plan["status"] == "draft" else None

    def test_cancel_a_bare_day(self):
        turn = self.ask("Cancel tomorrow")
        self.assertIn("no study on Sat Dec 5", turn.text)
        self.assertEqual(self.draft()["blocks"], [])

    def test_cancel_one_day_and_retime_another(self):
        turn = self.ask("Cancel tomorrow and give Monday 3 hours instead")
        self.assertIn("also clears Sat Dec 5", turn.text)
        self.assertIn("Monday 3 h", turn.text)

    def test_cancel_a_named_task_is_still_a_deletion(self):
        self.assertIn("No matching saved item", self.ask("Cancel tomorrow's quiz").text)

    def test_extend_and_shorten_are_relative(self):
        self.assertIn("Saturday 4 h", self.ask("Extend tomorrow's study by an hour").text)
        self.assertIn("Monday 1.5 h", self.ask("Cut Monday's study by 30 minutes").text)
        self.assertIn("Monday 3 h", self.ask("Can I study 1 more hour on Monday?").text)
        self.assertIn("Monday 1 h", self.ask("Shorten Monday's session to 1 hour").text)  # "to" is a total

    def test_relative_change_that_cannot_apply(self):
        self.assertIn("leaves no study time on Mon Dec 7", self.ask("Shorten Monday by 3 hours").text)
        self.assertIn("no confirmed study on Sun Dec 6", self.ask("Extend Sunday's study by an hour").text)
        self.assertIsNone(self.draft())

    def test_refused_moves_change_nothing(self):
        before = confirmed_plans(self.database)
        for message, reason in (("Move tomorrow's study to yesterday", "already passed"),
                                ("Move tomorrow's study to Sunday and Monday's to Tuesday", "one day per message"),
                                ("Move tomorrow's study to Sunday from 18:00 to 08:00", "ends before it starts")):
            self.assertIn(reason, self.ask(message).text, message)
            self.assertIsNone(self.draft())
        self.assertEqual(confirmed_plans(self.database), before)

    def test_edits_chat_cannot_make_point_to_edit_schedule(self):
        for message in ("Move the 12pm session tomorrow to 4pm", "Swap Saturday and Monday sessions",
                        "Can you move my study session to Sunday?"):
            turn = self.ask(message)
            self.assertIn("Plan → Edit schedule", turn.text, message)
            self.assertIn("Nothing has changed", turn.text)

    def test_keep_the_plan(self):
        self.assertIn("stays as it is", self.ask("Actually I'm free tomorrow, keep the plan").text)
        self.assertIsNone(self.draft())

    def test_schedule_question_reads_saved_blocks(self):
        text = self.ask("What's my study schedule tomorrow?").text
        self.assertIn("Sat Dec 5 11:00–12:00 · Homework 1", text)
        self.assertNotIn("Mon Dec 7", text)
        self.assertIn("no confirmed study blocks on Sun Dec 6", self.ask("What is my schedule on Sunday?").text)


if __name__ == "__main__":
    unittest.main()
