"""The ten chat cases from team testing on 2026-12-07, one test (or more) each. The tests fix today at
Friday 2026-12-04, 08:00."""
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from secretary.agent.guardrails import due_for, retracted
from secretary.agent.planner import day_budgets, make_plan, revise_plan
from secretary.agent.secretary_agent import run_turn
from secretary.pipeline import import_sample_inbox
from secretary.storage.task_store import (
    resolve_plan,
    import_records,
    latest_plan,
    list_tasks,
    set_task_completion,
)
from tests.helpers import scripted


def add(*names):
    return scripted([("extract_action_items", {"text": n, "source_id": "chat"}) for n in names],
                    [("upsert_task", {"candidate_id": f"c{i + 1}"}) for i in range(len(names))])


def lookup(period="all"):
    return scripted([("retrieve_context", {"period": period})], text="Here are your tasks.")


def saved(database):
    return [(t["title"], t["due"]) for t in list_tasks(database)]


class AddTest(unittest.TestCase):
    def setUp(self):
        self.database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"

    # 1
    def test_each_task_keeps_its_own_date(self):
        turn = run_turn("Add HW due Dec 9 and Quiz due Dec 11", self.database, model=add("HW", "Quiz"))
        self.assertEqual(saved(self.database), [("HW", "2026-12-09"), ("Quiz", "2026-12-11")])
        # Without a course number each waits under Needs details, and the first one's number is asked.
        self.assertTrue(turn.text.startswith("Added: HW, due 2026-12-09. Saved in Needs details"))
        self.assertIn("Added: Quiz, due 2026-12-11.", turn.text)
        self.assertIn("What is the course number for HW?", turn.text)

    def test_clauses_share_a_later_date_but_never_an_earlier_one(self):
        self.assertEqual(str(due_for("HW", "Add HW and Quiz due Dec 11")), "2026-12-11")
        self.assertEqual(str(due_for("Quiz", "Add HW and Quiz due Dec 11")), "2026-12-11")
        self.assertIsNone(due_for("Quiz", "Add HW due Dec 9 and Quiz"))
        self.assertEqual(str(due_for("HW", "Add HW, due Dec 9, 2026")), "2026-12-09")
        self.assertEqual(str(due_for("Research and writing", "Add research and writing due Friday")), "2026-12-04")

    # 2
    def test_a_date_without_a_year_is_the_nearest_one(self):
        turn = run_turn("Add Registration due Jan 10", self.database, model=add("Registration"))
        self.assertEqual(saved(self.database), [("Registration", "2027-01-10")])
        self.assertIn("2027-01-10", turn.text)

    def test_a_date_that_has_passed_is_not_saved(self):
        turn = run_turn("Add Registration due 2026-01-10", self.database, model=add("Registration"))
        self.assertEqual(saved(self.database), [])
        self.assertIn("2026-01-10 has already passed", turn.text)
        self.assertEqual(turn.clarify, {"kind": "due_date", "title": "Registration"})
        again = run_turn("2026-01-10", self.database, pending_title="Registration", model=None)
        self.assertIn("has already passed", again.text)
        self.assertEqual(again.clarify["title"], "Registration")

    # 3
    def test_a_request_taken_back_writes_nothing(self):
        turn = run_turn("Add HW due Dec 9, actually forget it", self.database, model=add("HW"))
        self.assertEqual(turn.text, "OK, I didn't add anything.")
        self.assertEqual((saved(self.database), turn.model_requests), ([], 0))

    def test_what_is_and_is_not_a_retraction(self):
        for text in ("never mind", "Add quiz, actually no", "scratch that", "plan tomorrow 2 hours. actually I'm busy."):
            with self.subTest(text=text):
                self.assertTrue(retracted(text))
        for text in ("Plan Saturday, I am busy on Sunday morning though", "Add the forget-me-not essay due Friday",
                     "actually, not Friday: Dec 12", "Add HW due Dec 9"):
            with self.subTest(text=text):
                self.assertFalse(retracted(text))

    # 4
    def test_an_invalid_date_keeps_the_question(self):
        run_turn("Add an essay", self.database, model=add("essay"))
        bad = run_turn("Feb 30", self.database, pending_title="Essay", model=None)
        self.assertEqual(bad.text, "Feb 30 is not a real date. What is the due date for Essay?")
        self.assertEqual(bad.clarify, {"kind": "due_date", "title": "Essay"})
        good = run_turn("Dec 10", self.database, pending_title="Essay", model=None)
        self.assertEqual(good.outcomes[0]["status"], "updated")
        self.assertEqual(saved(self.database), [("Essay", "2026-12-10")])

    def test_never_mind_leaves_the_task_waiting(self):
        run_turn("Add an essay", self.database, model=add("essay"))
        turn = run_turn("never mind", self.database, pending_title="Essay", model=None)
        self.assertIn("stays under Needs details", turn.text)
        self.assertIsNone(turn.clarify)

    # 5
    def test_each_missing_date_is_asked_in_turn(self):
        first = run_turn("Add HW and Quiz", self.database, model=add("HW", "Quiz"))
        self.assertEqual(first.clarify, {"kind": "due_date", "title": "HW", "queue": ["Quiz"]})
        self.assertIn("Added: HW. Saved in Needs details.", first.text)
        self.assertIn("What is the due date for HW?", first.text)
        bad = run_turn("Feb 30", self.database, pending_title="HW", pending_queue=["Quiz"], model=None)
        self.assertEqual(bad.clarify, {"kind": "due_date", "title": "HW", "queue": ["Quiz"]})
        second = run_turn("Dec 9", self.database, pending_title="HW", pending_queue=["Quiz"], model=None)
        self.assertEqual(second.clarify, {"kind": "due_date", "title": "Quiz"})
        self.assertIn("What is the due date for Quiz?", second.text)
        third = run_turn("Dec 11", self.database, pending_title="Quiz", pending_queue=[], model=None)
        # Dates done; without a course number each still waits under Needs details, and Quiz's number is asked.
        self.assertEqual((third.clarify["kind"], third.clarify["title"]), ("course", "Quiz"))
        self.assertEqual(saved(self.database), [("HW", "2026-12-09"), ("Quiz", "2026-12-11")])


class LookupTest(unittest.TestCase):
    def setUp(self):
        self.database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        import_sample_inbox(self.database)
        done = next(t for t in list_tasks(self.database) if t["title"] == "Linear Algebra Problem Set")
        set_task_completion(self.database, done["source_id"], True)

    # 6
    def test_how_many(self):
        turn = run_turn("How many open tasks do I have?", self.database, model=lookup())
        self.assertTrue(turn.text.startswith("You have 1 open task (1 needs details separately):"))

    def test_an_off_topic_request_gets_help_instead_of_the_task_list(self):
        for model in (lookup(), scripted(text="Here's the weather forecast.")):
            with self.subTest(model=model):
                turn = run_turn("What's the weather tomorrow?", self.database, model=model)
                self.assertTrue(turn.text.startswith("I can’t help with that request in Student Secretary."))
                self.assertIn("check deadlines, add a task, or make a study plan", turn.text)
                self.assertNotIn("Databases Reading", turn.text)

    def test_open_tasks_and_counts_exclude_overdue_tasks(self):
        with patch.dict(os.environ, {"STUDENT_SECRETARY_TODAY": "2026-12-10T09:00"}):
            turn = run_turn("How many open tasks do I have?", self.database, model=lookup())
            overdue = run_turn("What tasks are overdue?", self.database, model=lookup())
        self.assertTrue(turn.text.startswith("You have 0 open tasks (1 needs details separately):"))
        self.assertNotIn("Databases Reading", turn.text)
        self.assertIn("Homework 3", turn.text)
        self.assertIn("Databases Reading · 2026-12-09", overdue.text)
        with patch.dict(os.environ, {"STUDENT_SECRETARY_TODAY": "2026-12-09T09:00"}):
            today = run_turn("List my open tasks", self.database, model=lookup())
        self.assertIn("Databases Reading · 2026-12-09", today.text)

    def test_missing_course_keeps_known_date_but_is_not_an_open_task(self):
        import_records(self.database, [
            {"source_id": "reading-group", "title": "Reading group", "source_subject": "Group",
             "excerpt": "Reading group due Dec 9.", "due": "2026-12-09"},
        ])
        turn = run_turn("How many open tasks do I have?", self.database, model=lookup())
        self.assertTrue(turn.text.startswith("You have 1 open task (2 need details separately):"))
        self.assertIn("Reading group · 2026-12-09 · missing course number", turn.text)
        direct = run_turn("When is Reading group due?", self.database, model=lookup())
        self.assertIn("Due 2026-12-09 · Needs details: course number", direct.text)
        day = run_turn("Which tasks are due Dec 9?", self.database, model=lookup())
        self.assertIn("Needs details (saved date 2026-12-09):", day.text)
        self.assertIn("Reading group · 2026-12-09 · missing course number", day.text)

    # 7
    def test_one_day(self):
        turn = run_turn("Which tasks are due Dec 9?", self.database, model=lookup())
        self.assertEqual(turn.text, "Due 2026-12-09:\n- COMS 4111 · Databases Reading · 2026-12-09")
        # A day with nothing due keeps the full answer, which says so first.
        empty = run_turn("Which tasks are due Dec 10?", self.database, model=lookup())
        self.assertIn("None of your saved open tasks is due on the date you gave.", empty.text)

    # 8
    def test_completed(self):
        turn = run_turn("Show completed tasks", self.database, model=lookup())
        self.assertEqual(turn.text, "Completed tasks:\n- MATH 2010 · Linear Algebra Problem Set · 2026-12-06")
        still = run_turn("What is not done yet?", self.database, model=lookup())
        self.assertIn("Open tasks", still.text)


class PlanTest(unittest.TestCase):
    def setUp(self):
        self.database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        import_records(self.database, [
            {"source_id": f"hw{n}", "source_subject": "Course", "excerpt": f"Homework {n} is due December 31.",
             "title": f"Homework {n}", "due": "2026-12-31"} for n in range(1, 7)
        ])

    def model(self):
        return scripted([("retrieve_context", {})], [("build_plan", {"horizon": "weekend", "availability": "2 hours"})])

    # 9
    def test_each_day_gets_its_own_budget(self):
        turn = run_turn("Plan Saturday for 2 hours and Sunday for 4 hours", self.database, model=self.model())
        plan = turn.plan
        self.assertEqual(plan["status"], "draft")
        self.assertEqual(plan["budgets"], {"2026-12-05": {"start": "14:00", "minutes": 120},
                                           "2026-12-06": {"start": "14:00", "minutes": 240}})
        ends = {day: max(b["end"] for b in plan["blocks"] if b["day"] == day) for day in plan["days"]}
        self.assertEqual(ends, {"2026-12-05": "16:00", "2026-12-06": "18:00"})
        self.assertIn("Saturday 2 h from 14:00, Sunday 4 h from 14:00", turn.text)
        self.assertNotIn("capped", turn.text)

    def test_reading_per_day_budgets(self):
        self.assertEqual({d.isoformat(): v for d, v in day_budgets("Saturday from 10:00 for 2 hours and Sunday afternoon").items()},
                         {"2026-12-05": (120, "10:00"), "2026-12-06": (240, "13:00")})
        self.assertIsNone(day_budgets("Plan Saturday and Sunday for 4 hours"))  # one shared budget
        self.assertIsNone(day_budgets("Plan two hours on Saturday"))

    def test_a_day_over_the_maximum_is_capped_alone(self):
        result = make_plan(self.database, None, None, budgets={
            __import__("datetime").date(2026, 12, 5): (600, "09:00"),
            __import__("datetime").date(2026, 12, 6): (60, None)})
        self.assertEqual(result["budgets"]["2026-12-05"]["minutes"], 480)
        self.assertEqual(result["budgets"]["2026-12-06"], {"start": "14:00", "minutes": 60})
        self.assertEqual(result["capped_from"], 600)

    def test_a_revision_keeps_each_days_budget(self):
        turn = run_turn("Plan Saturday for 2 hours and Sunday for 4 hours", self.database, model=self.model())
        resolve_plan(self.database, turn.plan["plan_id"], approve=True)
        revised = revise_plan(self.database, turn.plan["plan_id"], because=["test"])
        self.assertEqual(revised["budgets"], turn.plan["budgets"])

    # 10
    def test_not_free_after_all(self):
        model = scripted([("retrieve_context", {})], [("build_plan", {"horizon": "tomorrow", "availability": "2 hours"})])
        turn = run_turn("Plan tomorrow for 2 hours, actually I am not free", self.database, model=model)
        self.assertEqual(turn.text, "OK, no plan was made.")
        self.assertIsNone(latest_plan(self.database))
        busy = run_turn("Plan Saturday for 2 hours, I am busy on Sunday morning though", self.database, model=model)
        self.assertIsNotNone(busy.plan)


if __name__ == "__main__":
    unittest.main()
