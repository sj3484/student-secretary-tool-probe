"""A new plan that shares days with a confirmed plan says so before approval, and approving it changes the
confirmed plan on the shared days only. The tests fix today at Friday 2026-12-04, 08:00."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from secretary.agent.planner import describe_plan, make_plan, overlap_notice
from secretary.storage.task_store import get_plan, import_records, plan_overlaps, resolve_plan


class OverlapTest(unittest.TestCase):
    def setUp(self):
        self.database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        import_records(self.database, [
            {"source_id": f"hw{n}", "source_subject": "Course", "excerpt": f"Homework {n} is due December 31.",
             "title": f"Homework {n}", "due": "2026-12-31"} for n in range(1, 9)
        ])
        week = make_plan(self.database, "week", 60, None)  # One block a day, Dec 4 to Dec 10.
        self.assertEqual(resolve_plan(self.database, week["plan_id"], approve=True), "confirmed")
        self.week = week["plan_id"]

    def test_the_draft_names_the_conflict_before_approval(self):
        tomorrow = make_plan(self.database, "tomorrow", 120, None)
        self.assertEqual(tomorrow["overlaps"], [{
            "plan_id": self.week, "days": ["2026-12-05"], "blocks": 1,
            "keeps_days": ["2026-12-04", "2026-12-06", "2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10"],
            "repeated": ["Homework 1"],  # Plan 1 studies it on Dec 4 too.
        }])
        text = describe_plan(tomorrow)
        self.assertIn("Replaces existing sessions on Sat Dec 5 only if approved", text)
        notice = overlap_notice(tomorrow["overlaps"])
        self.assertIn(f"Plan #{self.week}", notice)
        self.assertIn("keep 6 other day(s)", notice)
        self.assertIn("also appear on other days", notice)
        self.assertIn("nothing changes before your decision", notice)
        # Nothing has changed yet.
        self.assertEqual(len(get_plan(self.database, self.week)["days"]), 7)

    def test_replacing_changes_only_the_shared_day(self):
        tomorrow = make_plan(self.database, "tomorrow", 120, None)
        self.assertEqual(resolve_plan(self.database, tomorrow["plan_id"], approve=True), "confirmed")
        week = get_plan(self.database, self.week)
        self.assertEqual(week["status"], "confirmed")
        self.assertNotIn("2026-12-05", week["days"])
        self.assertEqual(len(week["days"]), 6)
        self.assertFalse(any(block["day"] == "2026-12-05" for block in week["blocks"]))
        self.assertEqual(week["trimmed"], [{"days": ["2026-12-05"], "by_plan_id": tomorrow["plan_id"]}])
        self.assertEqual(get_plan(self.database, tomorrow["plan_id"])["replaced_days"],
                         [{"plan_id": self.week, "days": ["2026-12-05"], "kept": True}])

    def test_keeping_the_confirmed_plan_changes_nothing(self):
        tomorrow = make_plan(self.database, "tomorrow", 120, None)
        before = get_plan(self.database, self.week)
        self.assertEqual(resolve_plan(self.database, tomorrow["plan_id"], approve=False), "canceled")
        self.assertEqual(get_plan(self.database, self.week), before)

    def test_a_draft_covering_every_day_ends_the_old_plan(self):
        again = make_plan(self.database, "week", 120, None)
        self.assertFalse(again["overlaps"][0]["keeps_days"])
        self.assertIn("Replacing ends plan", overlap_notice(again["overlaps"]))
        resolve_plan(self.database, again["plan_id"], approve=True)
        self.assertEqual(get_plan(self.database, self.week)["status"], "superseded")

    def test_no_overlap_no_notice(self):
        later = make_plan(self.database, "2026-12-20", 60, None)
        self.assertNotIn("overlaps", later)
        self.assertNotIn("Conflict", describe_plan(later))
        self.assertEqual(plan_overlaps(self.database, later), [])


if __name__ == "__main__":
    unittest.main()
