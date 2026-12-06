import unittest
import unittest.mock
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from secretary.agent.planner import parse_availability, replan_stale
from secretary.agent.secretary_agent import run_turn, sync_mailbox
from secretary.agent.tools import Mailbox
from secretary.pipeline import import_sample_inbox
from secretary.sources import sample_inbox
from secretary.storage.task_store import get_plan, latest_plan, list_tasks, resolve_plan, update_task_due
from tests.helpers import scripted


def planner(horizon="weekend", availability=""):
    """The model's side of a planning turn: retrieve_context, then build_plan."""
    return scripted([("retrieve_context", {})], [("build_plan", {"horizon": horizon, "availability": availability})])


class PlanningTest(unittest.TestCase):
    def setUp(self):
        storage = self.enterContext(TemporaryDirectory())
        self.database = Path(storage) / "tasks.sqlite3"
        import_sample_inbox(self.database)

    def change_due(self, title, due):
        task = next(task for task in list_tasks(self.database) if task["title"] == title)
        self.assertTrue(update_task_due(self.database, task, due))

    def plan(self, message, horizon="weekend", availability=""):
        return run_turn(message, self.database, model=planner(horizon, availability))

    def test_missing_time_budget_asks_instead_of_drafting(self):
        turn = self.plan("Help me plan this weekend.")
        self.assertEqual(turn.plan["status"], "needs_availability")
        self.assertEqual(turn.clarify, {"kind": "availability"})
        self.assertIn("all day Sunday", turn.text)
        self.assertIsNone(latest_plan(self.database))

    def test_a_budget_the_student_did_not_give_is_ignored(self):
        # The model passes "3 hours", but the student never said it.
        turn = self.plan("Help me plan this weekend.", availability="3 hours")
        self.assertEqual(turn.plan["status"], "needs_availability")

    def test_build_plan_waits_for_retrieve_context(self):
        skip_context = scripted([("build_plan", {"horizon": "saturday", "availability": "2 hours"})])
        turn = run_turn("Plan 2 hours on Saturday", self.database, model=skip_context)
        self.assertEqual(turn.events[0]["result"], "refused · retrieve_context not called yet")
        self.assertIsNone(latest_plan(self.database))

    def test_undated_task_is_planned_around_then_picked_up_by_replan(self):
        turn = self.plan("I have 2 hours on Saturday", "saturday", "2 hours")
        self.assertEqual(turn.trace, [("retrieve_context", "agent"), ("build_plan", "agent")])
        draft = turn.plan
        self.assertEqual(draft["status"], "draft")
        self.assertEqual(
            [block["title"] for block in draft["blocks"]], ["Linear Algebra Problem Set", "Databases Reading"]
        )
        self.assertIn({"title": "Homework 3", "reason": "No due date yet; set it in Tasks"}, draft["conflicts"])
        self.assertIn("Not scheduled until they have a due date: Homework 3.", turn.text)
        # Setting the date makes the draft stale on approval; Replan then schedules Homework 3 by its deadline.
        self.change_due("Homework 3", date(2026, 12, 8))
        self.assertEqual(resolve_plan(self.database, draft["plan_id"], approve=True), "stale")
        revised = replan_stale(self.database, draft["plan_id"])
        self.assertEqual(
            [block["title"] for block in revised["blocks"]], ["Linear Algebra Problem Set", "Homework 3"]
        )

    def test_long_session_is_capped_at_eight_hours(self):
        turn = self.plan("I have 10 hours on Saturday from 09:00", "saturday")
        self.assertEqual(turn.plan["status"], "draft")
        self.assertEqual((turn.plan["minutes"], turn.plan["capped_from"]), (480, 600))
        self.assertIn("capped at 8 hours a day", turn.text)

    def test_invalid_time_budget_says_which_check_failed(self):
        cases = [
            ("I have 10 minutes", "saturday", "10 minutes is shorter than the 30-minute minimum."),
            ("I have 1 hour on Dec 6", "Dec 6", "'Dec 6' is not a plan horizon"),
            ("I have 1 hour", "2026-12-01", "2026-12-01 is before today (2026-12-04)"),
            ("I have 2 hours from 23:00", "saturday", "23:00 plus 120 minutes runs past midnight"),
        ]
        for message, horizon, reason in cases:
            with self.subTest(message=message):
                turn = self.plan(message, horizon)
                self.assertEqual(turn.plan["status"], "invalid_availability")
                self.assertIn(reason, turn.text)
                self.assertIn(reason, turn.plan["reason"])
        self.assertIsNone(latest_plan(self.database))

    def test_replies_are_in_english(self):
        turn = self.plan("can you plan something, I only have 10 minutes", "saturday")
        self.assertIn("10 minutes is shorter than the 30-minute minimum", turn.text)
        self.assertFalse(any(ord(ch) > 0x2E7F for ch in turn.text))

    def test_spoken_time_budgets_are_parsed(self):
        cases = {
            "all day": (480, None, "09:00"),
            "the whole day": (480, None, "09:00"),
            "all day Sunday": (480, "sunday", "09:00"),
            "2 hours": (120, None, None),
            "two hours": (120, None, None),
            "an hour and a half": (90, None, None),
            "1.5 hrs on Saturday from 15:00": (90, "saturday", "15:00"),
            "90 minutes": (90, None, None),
            "the whole afternoon": (240, None, "13:00"),
            "all day on sunday": (480, "sunday", "09:00"),
            "a couple of hours saturday afternoon": (120, "saturday", "13:00"),
            "half an hour": (30, None, None),
        }
        for text, (minutes, day, start) in cases.items():
            with self.subTest(text=text):
                self.assertEqual(
                    parse_availability(text), {"available_minutes": minutes, "day": day, "start_time": start}
                )
        for text in ("not sure", "whenever", "What is due this week?", "I have a meeting"):
            with self.subTest(text=text):
                self.assertIsNone(parse_availability(text))

    def test_all_day_reply_makes_a_draft_without_the_model(self):
        self.change_due("Homework 3", date(2026, 12, 8))
        turn = run_turn("all day", self.database, pending_plan=True, model=None)
        self.assertEqual(turn.plan["status"], "draft")
        self.assertEqual(turn.plan["days"], ["2026-12-05", "2026-12-06"])
        self.assertEqual(turn.plan["start"], "09:00")
        self.assertEqual(turn.trace, [("retrieve_context", "app"), ("build_plan", "app")])
        self.assertEqual(latest_plan(self.database)["status"], "draft")

    def test_draft_has_ordered_blocks_and_reports_capacity_conflict(self):
        self.change_due("Homework 3", date(2026, 12, 8))
        draft = self.plan("I have 2 hours on Saturday", "saturday").plan
        self.assertEqual(draft["status"], "draft")
        self.assertEqual(draft["day"], "2026-12-05")
        self.assertEqual(
            [(block["title"], block["start"], block["end"]) for block in draft["blocks"]],
            [("Linear Algebra Problem Set", "14:00", "15:00"), ("Homework 3", "15:00", "16:00")],
        )
        self.assertEqual(draft["conflicts"][0]["title"], "Databases Reading")
        self.assertEqual(resolve_plan(self.database, draft["plan_id"], approve=True), "confirmed")
        self.assertEqual(resolve_plan(self.database, draft["plan_id"], approve=True), "confirmed")

    def test_week_plan_spreads_work_over_days_before_each_deadline(self):
        self.change_due("Homework 3", date(2026, 12, 8))
        draft = self.plan("I have 1 hour every evening from 19:00 this week", "week").plan
        self.assertEqual(draft["status"], "draft")
        self.assertEqual(len(draft["days"]), 7)
        placed = [(block["day"], block["title"]) for block in draft["blocks"]]
        self.assertEqual(placed, [
            ("2026-12-04", "Linear Algebra Problem Set"),
            ("2026-12-05", "Homework 3"),
            ("2026-12-06", "Databases Reading"),
        ])
        self.assertTrue(all(block["day"] <= block["due"] for block in draft["blocks"]))
        self.assertIn("over 3 days", self.plan("I have 1 hour every evening from 19:00 this week", "week").text)

    def test_changed_deadline_invalidates_draft_and_new_draft_can_be_confirmed(self):
        self.change_due("Homework 3", date(2026, 12, 8))
        draft = self.plan("2 hours on Sunday from 15:30", "sunday").plan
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

    def test_rejected_draft_cannot_be_confirmed(self):
        self.change_due("Homework 3", date(2026, 12, 8))
        draft = self.plan("2 hours on Sunday from 15:30", "sunday").plan
        self.assertEqual((draft["day"], draft["start"]), ("2026-12-06", "15:30"))
        self.assertEqual(resolve_plan(self.database, draft["plan_id"], approve=False), "canceled")
        self.assertEqual(resolve_plan(self.database, draft["plan_id"], approve=True), "canceled")


class ConflictTest(unittest.TestCase):
    """Proposal section 4: a new deadline that conflicts with planned work is explained, and a
    revised plan waits for approval; the confirmed plan is never moved silently."""

    def setUp(self):
        storage = self.enterContext(TemporaryDirectory())
        self.database = Path(storage) / "tasks.sqlite3"
        import_sample_inbox(self.database)
        homework = next(task for task in list_tasks(self.database) if task["title"] == "Homework 3")
        update_task_due(self.database, homework, date(2026, 12, 8))
        turn = run_turn("I have 3 hours on Sunday", self.database, model=planner("sunday"))
        self.confirmed = turn.plan["plan_id"]
        self.assertEqual(resolve_plan(self.database, self.confirmed, approve=True), "confirmed")

    def sync(self, *messages):
        inbox = sample_inbox.SAMPLE_INBOX + messages
        self.enterContext(unittest.mock.patch("secretary.agent.tools.SAMPLE_INBOX", inbox))
        return sync_mailbox(self.database, Mailbox("sample"), model=None, extract_model=None)

    def test_moved_deadline_before_a_block_proposes_a_revision_and_keeps_the_plan(self):
        turn = self.sync(("sample-move", "Linear Algebra update", "Linear Algebra Problem Set was moved to 2026-12-05."))
        self.assertEqual(turn.report["updated"], 1)
        revision = turn.plan
        self.assertEqual(revision["status"], "draft")
        self.assertEqual(revision["replaces_plan_id"], self.confirmed)
        self.assertEqual(revision["because"], [
            "Linear Algebra Problem Set is now due 2026-12-05, before its study block on 2026-12-06"
        ])
        self.assertIn("I suggest revising your confirmed plan because Linear Algebra Problem Set is now due", turn.text)
        self.assertIn("stays in place until you approve", turn.text)
        tools = [event["tool"] for event in turn.events]
        self.assertEqual(tools[-2:], ["retrieve_context", "build_plan"])
        # Nothing moved yet: the confirmed plan is still in force.
        self.assertEqual(resolve_plan(self.database, self.confirmed, approve=True), "confirmed")
        # Approving the revision replaces it.
        self.assertEqual(resolve_plan(self.database, revision["plan_id"], approve=True), "confirmed")
        self.assertEqual(get_plan(self.database, self.confirmed)["status"], "superseded")

    def test_rejecting_the_revision_keeps_the_confirmed_plan(self):
        turn = self.sync(("sample-move", "Linear Algebra update", "Linear Algebra Problem Set was moved to 2026-12-05."))
        self.assertEqual(resolve_plan(self.database, turn.plan["plan_id"], approve=False), "canceled")
        self.assertEqual(get_plan(self.database, self.confirmed)["status"], "confirmed")

    def test_new_deadline_inside_the_plan_is_explained(self):
        turn = self.sync(("sample-new", "Quiz notice", "Statistics Quiz Prep is due 2026-12-06."))
        self.assertEqual(turn.plan["because"], [
            "New deadline: Statistics Quiz Prep is due 2026-12-06, inside this plan but not scheduled"
        ])
        approved = resolve_plan(self.database, turn.plan["plan_id"], approve=True)
        self.assertEqual(approved, "confirmed")
        self.assertEqual(latest_plan(self.database)["status"], "confirmed")

    def test_a_date_edited_in_the_task_menu_is_found_when_the_student_asks(self):
        algebra = next(task for task in list_tasks(self.database) if task["title"] == "Linear Algebra Problem Set")
        update_task_due(self.database, algebra, date(2026, 12, 5))
        turn = run_turn("Check whether my plan still works.", self.database, model=planner())
        self.assertEqual(turn.plan["status"], "draft")
        self.assertEqual(turn.plan["replaces_plan_id"], self.confirmed)
        self.assertIn("I suggest revising your confirmed plan", turn.text)
        self.assertEqual(get_plan(self.database, self.confirmed)["status"], "confirmed")

    def test_later_deadline_is_not_a_conflict(self):
        turn = self.sync(("sample-later", "Databases update", "Databases Reading was moved to 2026-12-11."))
        self.assertEqual(turn.report["updated"], 1)
        self.assertIsNone(turn.plan)


if __name__ == "__main__":
    unittest.main()
