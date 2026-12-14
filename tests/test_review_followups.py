"""Follow-ups from the #36/#37 review: the approve button names every day it changes, and chat answers keep
tasks that wait under Needs details apart, as the Tasks panel does."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from secretary.agent.planner import approve_label
from secretary.agent.secretary_agent import run_turn
from secretary.storage.task_store import import_records, latest_plan, plan_overlaps, resolve_plan
from tests.helpers import scripted


def blocks(*days):
    return [{"day": day, "title": f"Task {i}", "start": "10:00", "end": "11:00"} for i, day in enumerate(days)]


class ApproveLabelTest(unittest.TestCase):
    def test_a_move_names_the_cleared_day_and_the_new_day(self):
        plan = {"blocks": blocks("2026-12-14", "2026-12-14"), "cleared": ["2026-12-13"]}
        self.assertEqual(approve_label(plan, ["2026-12-13"]), "Clear Sun Dec 13, add Mon Dec 14")

    def test_replanning_the_same_day_still_says_replace(self):
        plan = {"blocks": blocks("2026-12-13")}
        self.assertEqual(approve_label(plan, ["2026-12-13"]), "Replace Sun Dec 13")

    def test_clearing_a_day_says_clear(self):
        self.assertEqual(approve_label({"blocks": [], "cleared": ["2026-12-13"]}, ["2026-12-13"]), "Clear Sun Dec 13")

    def test_many_days_are_counted(self):
        plan = {"blocks": blocks("2026-12-13", "2026-12-14", "2026-12-15", "2026-12-16")}
        self.assertEqual(approve_label(plan, ["2026-12-13"]), "Replace Sun Dec 13, add 3 days")


class MoveDraftButtonTest(unittest.TestCase):
    """End to end: a confirmed Saturday session moved to Monday gets a button that names both days."""

    def test_move_draft_button(self):
        database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        import_records(database, [
            {"source_id": "a", "source_subject": "COMS 4995 HW 1", "excerpt": "HW 1 is due December 9.",
             "title": "HW 1", "due": "2026-12-09"},
        ])
        run_turn("Plan tomorrow for me, 1 hour from 10am", database, model=scripted(
            [("retrieve_context", {"period": "all"})],
            [("build_plan", {"horizon": "tomorrow", "availability": "1 hour from 10am"})], text="Draft ready."))
        resolve_plan(database, latest_plan(database)["id"], approve=True)
        reply = run_turn("Move tomorrow's study to Monday at 3pm", database, model=None).text
        self.assertIn("starts at 15:00", reply)
        draft = latest_plan(database)
        shared = sorted({day for overlap in plan_overlaps(database, draft) for day in overlap["days"]})
        label = approve_label(draft, shared)
        self.assertTrue(label.startswith("Clear Sat Dec 5"), label)
        self.assertIn("add Mon Dec 7", label)


class NeedsDetailsInChatTest(unittest.TestCase):
    def setUp(self):
        self.database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        import_records(self.database, [
            {"source_id": "a", "source_subject": "[PHYS 1401] HW3", "excerpt": "HW3 is due December 15.",
             "title": "HW3", "due": "2026-12-15"},
            {"source_id": "b", "source_subject": "[Algebra] Problem Set 4", "excerpt": "Problem Set 4 is due December 14.",
             "title": "Problem Set 4", "due": "2026-12-14"},
            {"source_id": "c", "source_subject": "[STAT 4001] Project proposal",
             "excerpt": "Please submit your project proposal soon.", "title": "Project proposal", "due": None},
        ])

    def ask(self, message):
        return run_turn(message, self.database, model=scripted([("retrieve_context", {"period": "all"})], text="ok"))

    def test_a_task_without_a_course_number_is_listed_under_needs_details(self):
        turn = self.ask("What's due?")
        listed, _, waiting = turn.text.partition("Needs details:")
        self.assertIn("HW3 · 2026-12-15", listed)
        self.assertNotIn("Problem Set 4", listed)
        self.assertIn("Problem Set 4 (course number)", waiting)
        self.assertIn("Project proposal (due date)", waiting)

    def test_the_tool_result_says_what_is_missing(self):
        lookup = self.ask("What's due?").workflow.lookup
        needs = {row["title"]: row["needs"] for row in [*lookup["dated"], *lookup["needs_review"]]}
        self.assertEqual(needs["PHYS 1401 · HW3"], [])
        self.assertEqual(needs["Algebra · Problem Set 4"], ["course number"])
        self.assertEqual(needs["STAT 4001 · Project proposal"], ["due date"])

    def test_how_many_counts_the_waiting_tasks(self):
        self.assertTrue(self.ask("How many tasks do I have?").text.startswith(
            "You have 3 open tasks (2 waiting under Needs details):"))


if __name__ == "__main__":
    unittest.main()
