"""Study plans are not limited to the weekend. The tests fix today at Friday 2026-12-04, 08:00."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from secretary.agent.planner import horizon_days, requested_horizon
from secretary.agent.secretary_agent import run_turn
from secretary.storage.task_store import import_records
from tests.helpers import scripted


def days(message):
    return [day.isoformat() for day in horizon_days(requested_horizon(message)) or []]


class HorizonTest(unittest.TestCase):
    def test_days_the_student_names(self):
        cases = {
            "Plan Tuesday and Thursday for 2 hours": ["2026-12-08", "2026-12-10"],
            "Plan Monday to Wednesday, 2 hours": ["2026-12-07", "2026-12-08", "2026-12-09"],
            "Plan tue-thu 2h": ["2026-12-08", "2026-12-09", "2026-12-10"],
            "Plan the next 3 days, 2 hours": ["2026-12-04", "2026-12-05", "2026-12-06"],
            "Plan next week, 2 hours a day": [f"2026-12-{d:02d}" for d in range(7, 14)],
            "Plan weekdays, 1 hour": ["2026-12-04"],  # Friday: what is left of this week's weekdays
            "Plan Friday and next Monday": ["2026-12-04", "2026-12-07"],
            "Plan this weekend": ["2026-12-05", "2026-12-06"],
        }
        for message, expected in cases.items():
            with self.subTest(message=message):
                self.assertEqual(days(message), expected)

    def test_no_day_means_the_next_seven_days(self):
        self.assertIsNone(requested_horizon("Make a study plan for 2 hours"))
        self.assertEqual(horizon_days(None)[0].isoformat(), "2026-12-04")
        self.assertEqual(len(horizon_days(None)), 7)


class PlanTest(unittest.TestCase):
    def setUp(self):
        self.database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        import_records(self.database, [
            {"source_id": f"hw{n}", "source_subject": "Course", "excerpt": f"Homework {n} is due December 31.",
             "title": f"Homework {n}", "due": "2026-12-31"} for n in range(1, 7)
        ])

    def run_plan(self, message, horizon="weekend"):
        model = scripted([("retrieve_context", {})], [("build_plan", {"horizon": horizon, "availability": "2 hours"})])
        return run_turn(message, self.database, model=model)

    def test_a_plan_without_a_day_starts_today(self):
        # The model passes "weekend", but the student never said it.
        plan = self.run_plan("Make a study plan, I have 2 hours a day").plan
        self.assertEqual(plan["status"], "draft")
        self.assertEqual(plan["days"][0], "2026-12-04")
        self.assertEqual(len(plan["days"]), 7)
        self.assertEqual(plan["blocks"][0]["day"], "2026-12-04")

    def test_two_weekdays(self):
        plan = self.run_plan("Plan Tuesday and Thursday for 2 hours").plan
        self.assertEqual(plan["days"], ["2026-12-08", "2026-12-10"])
        self.assertEqual({b["day"] for b in plan["blocks"]}, {"2026-12-08", "2026-12-10"})

    def test_weekday_budgets(self):
        turn = self.run_plan("Plan Monday for 2 hours and Wednesday for 3 hours")
        self.assertEqual(turn.plan["budgets"], {"2026-12-07": {"start": "14:00", "minutes": 120},
                                                "2026-12-09": {"start": "14:00", "minutes": 180}})
        self.assertIn("Monday 2 h from 14:00, Wednesday 3 h from 14:00", turn.text)

    def test_the_question_for_several_days_names_them(self):
        model = scripted([("retrieve_context", {})], [("build_plan", {"horizon": "weekend", "availability": ""})])
        turn = run_turn("Plan Tuesday and Thursday", self.database, model=model)
        self.assertIn("on Tue Dec 8, Thu Dec 10", turn.text)
        self.assertEqual(turn.clarify["horizon"], "2026-12-08,2026-12-10")
        answer = run_turn("2 hours", self.database, pending_plan=True, pending_horizon=turn.clarify["horizon"], model=None)
        self.assertEqual(answer.plan["days"], ["2026-12-08", "2026-12-10"])


if __name__ == "__main__":
    unittest.main()
