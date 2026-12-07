import unittest
import unittest.mock
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from secretary.agent.planner import parse_availability, place, replan_stale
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
        return run_turn("Make a study plan. " + message, self.database, model=planner(horizon, availability))

    def test_next_week_plans_monday_to_sunday_whatever_horizon_the_model_passes(self):
        # Team test of 2026-12-06: "next week" was not a horizon, so the plan covered only the weekend.
        for horizon in ("weekend", "next week", "next_week"):
            with self.subTest(horizon=horizon):
                turn = self.plan("Plan next week for me, 2 hours a day.", horizon=horizon)
                self.assertEqual(turn.plan["status"], "draft")
                self.assertEqual(turn.plan["days"], [f"2026-12-{day:02d}" for day in range(7, 14)])
                self.assertTrue(all("2026-12-07" <= block["day"] <= "2026-12-09" for block in turn.plan["blocks"]))
                resolve_plan(self.database, turn.plan["plan_id"], approve=False)

    def test_saturday_on_a_sunday_is_the_coming_saturday(self):
        from secretary.agent import planner as planning

        with unittest.mock.patch.object(planning, "DEMO_DATE", date(2026, 12, 6)):
            self.assertEqual(planning.horizon_days("saturday"), [date(2026, 12, 12)])
            self.assertEqual(planning.horizon_days("weekend"), [date(2026, 12, 6)])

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

    def test_plan_request_the_model_stops_short_of_still_asks_for_time(self):
        # Gemini sometimes reads the tasks and stops; the app finishes with build_plan.
        stops = scripted([("retrieve_context", {})], text="Here are your tasks.")
        turn = run_turn("make me a study plan", self.database, model=stops)
        self.assertEqual(turn.trace, [("retrieve_context", "agent"), ("build_plan", "app")])
        self.assertEqual(turn.clarify, {"kind": "availability"})
        self.assertIn("all day Sunday", turn.text)

        drafted = run_turn("Make a study plan, I have 2 hours on Saturday", self.database, model=stops)
        self.assertEqual(drafted.plan["status"], "draft")

        asked = run_turn("What is my study plan?", self.database, model=stops)
        self.assertIsNone(asked.plan)

    def test_build_plan_waits_for_retrieve_context(self):
        skip_context = scripted([("build_plan", {"horizon": "saturday", "availability": "2 hours"})])
        turn = run_turn("Plan 2 hours on Saturday", self.database, model=skip_context)
        self.assertEqual(turn.events[0]["result"], "refused · planning context not retrieved")
        self.assertIsNone(latest_plan(self.database))

    def test_a_failed_lookup_or_one_task_lookup_cannot_unlock_planning(self):
        draft = [("build_plan", {"horizon": "saturday", "availability": "2 hours"})]
        request = "Plan 2 hours on Saturday"
        for task_id in ("missing-task", "sample-algebra"):
            with self.subTest(task_id=task_id):
                model = scripted([("retrieve_context", {"task_id": task_id})], draft)
                turn = run_turn(request, self.database, model=model)
                self.assertEqual(turn.events[-1]["result"], "refused · planning context not retrieved")
                self.assertIsNone(latest_plan(self.database))

        recovered = scripted([("retrieve_context", {"task_id": "missing-task"})], [("retrieve_context", {})], draft)
        turn = run_turn(request, self.database, model=recovered)
        self.assertEqual(turn.plan["status"], "draft")
        self.assertEqual(latest_plan(self.database)["status"], "draft")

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
            ("I have 1 hour on Dec 32", "Dec 32", "'2026-12-32' is not a plan horizon"),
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
            "2 hours on Saturday from 9am": (120, "saturday", "09:00"),
            "2 hours on Saturday from 9:00 pm": (120, "saturday", "21:00"),
            "two hours from 10 a.m.": (120, None, "10:00"),
            "2 hours at noon": (120, None, "12:00"),
            "two hours tonight": (120, None, "18:00"),
            "2 hours and 30 minutes on Sunday": (150, "sunday", None),
            "2 hrs 15 mins": (135, None, None),
            "1h30 on Saturday": (90, "saturday", None),
            "Saturday from 10:00 to 12:00": (120, "saturday", "10:00"),
            "Sunday 2-4pm": (120, "sunday", "14:00"),
            "Saturday 11 to 1pm": (120, "saturday", "11:00"),
            "2 hours on Saturday and Sunday": (120, "weekend", None),
            # A time to finish by is the end of the session, not its start.
            "I have 2 hours on Saturday, done before 5pm": (120, "saturday", "15:00"),
            "2 hours on Saturday, I must leave by 6pm": (120, "saturday", "16:00"),
            "2 hours on Saturday, finish by 11:59pm": (120, "saturday", "21:59"),
            "90 minutes, no later than 21:00": (90, None, "19:30"),
            "two hours, done by noon": (120, None, "10:00"),
            "Saturday afternoon, done by 4pm": (180, "saturday", "13:00"),
            "from 1pm, done by 5pm": (240, None, "13:00"),
            "2 hours from 9am, I leave by 6pm": (120, None, "09:00"),
            "Sunday between 1 and 3pm": (120, "sunday", "13:00"),
            "two hours this weekend, not before 10 a.m.": (120, None, "10:00"),
            "2 hours and 30 minutes, done by 6pm": (150, None, "15:30"),
            "I studied last night; plan 2 hours on Saturday": (120, "saturday", None),
            "2 hours at night": (120, None, "18:00"),
        }
        for text, (minutes, day, start) in cases.items():
            with self.subTest(text=text):
                self.assertEqual(
                    parse_availability(text), {"available_minutes": minutes, "day": day, "start_time": start}
                )
        for text in ("not sure", "whenever", "What is due this week?", "I have a meeting", "read pages 12-14",
                     "Is Homework 3 due 2026-12-11?", "done before 5pm"):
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

    def test_saturday_and_sunday_plans_both_days_whichever_horizon_the_model_passes(self):
        self.change_due("Homework 3", date(2026, 12, 8))
        for horizon in ("weekend", "saturday", "sunday"):
            with self.subTest(horizon=horizon):
                draft = self.plan("I have 2 hours on Saturday and Sunday from 10:00", horizon).plan
                self.assertEqual(draft["days"], ["2026-12-05", "2026-12-06"])

    def test_am_pm_start_time_is_used(self):
        self.change_due("Homework 3", date(2026, 12, 8))
        for message, start in (("Two hours on Saturday from 9am", "09:00"), ("Two hours on Saturday from 7:30 pm", "19:30")):
            with self.subTest(message=message):
                draft = self.plan(message, "saturday").plan
                self.assertEqual(draft["blocks"][0]["start"], start)

    def test_reply_says_when_the_default_start_time_was_used(self):
        self.change_due("Homework 3", date(2026, 12, 8))
        assumed = self.plan("I have 2 hours on Saturday", "saturday")
        self.assertIn("starts at 14:00", assumed.text)
        given = self.plan("I have 2 hours on Saturday from 10:00", "saturday")
        self.assertNotIn("didn't give a start time", given.text)

    def test_a_unit_is_never_split_into_a_piece_shorter_than_thirty_minutes(self):
        start = datetime(2026, 12, 5, 10, 0)
        gaps = lambda *spans: [[start + timedelta(minutes=a), start + timedelta(minutes=b)] for a, b in spans]
        as_minutes = lambda pieces: [int((high - low).total_seconds() // 60) for low, high in pieces]
        # 40 minutes with a 35-minute gap first: the whole unit goes into the later hour, not 35 + 5.
        pieces, left = place(gaps((0, 35), (60, 120)), 40)
        self.assertEqual((as_minutes(pieces), left), ([40], 0))
        # 90 minutes over 70 + 60: split 60 + 30, never 70 + 20.
        pieces, left = place(gaps((0, 70), (90, 150)), 90)
        self.assertEqual((as_minutes(pieces), left), ([60, 30], 0))
        # Only 35 minutes anywhere: schedule 35 and report 5 still needed, without a 5-minute piece.
        pieces, left = place(gaps((0, 35)), 40)
        self.assertEqual((as_minutes(pieces), left), ([35], 5))
        # A unit shorter than 30 minutes still fits whole.
        pieces, left = place(gaps((0, 20)), 15)
        self.assertEqual((as_minutes(pieces), left), ([15], 0))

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
        turn = run_turn("Plan 3 hours on Sunday", self.database, model=planner("sunday"))
        self.confirmed = turn.plan["plan_id"]
        self.assertEqual(resolve_plan(self.database, self.confirmed, approve=True), "confirmed")

    def sync(self, *messages):
        inbox = sample_inbox.SAMPLE_INBOX + messages
        self.enterContext(unittest.mock.patch("secretary.agent.tools.SAMPLE_INBOX", inbox))
        return sync_mailbox(self.database, Mailbox("sample"), model=None, extract_model=None)

    def test_moved_deadline_is_reported_and_only_a_request_produces_a_revision(self):
        turn = self.sync(("sample-move", "Linear Algebra update", "Linear Algebra Problem Set was moved to 2026-12-05."))
        self.assertEqual(turn.report["updated"], 1)
        self.assertIsNone(turn.plan)
        self.assertEqual(latest_plan(self.database)["id"], self.confirmed)
        self.assertIn("Plan conflict:", turn.text)
        self.assertNotIn("build_plan", [e["tool"] for e in turn.events])
        turn = run_turn("Please revise my plan.", self.database, model=planner())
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
        self.sync(("sample-move", "Linear Algebra update", "Linear Algebra Problem Set was moved to 2026-12-05."))
        turn = run_turn("Please revise my plan.", self.database, model=planner())
        self.assertEqual(resolve_plan(self.database, turn.plan["plan_id"], approve=False), "canceled")
        self.assertEqual(get_plan(self.database, self.confirmed)["status"], "confirmed")

    def test_new_deadline_inside_the_plan_is_explained(self):
        synced = self.sync(("sample-new", "Quiz notice", "Statistics Quiz Prep is due 2026-12-06."))
        self.assertIsNone(synced.plan)
        self.assertIn("New deadline:", synced.text)
        turn = run_turn("Please revise my plan.", self.database, model=planner())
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
        self.assertIsNone(turn.plan)
        self.assertIn("Plan conflict:", turn.text)
        self.assertEqual(latest_plan(self.database)["id"], self.confirmed)
        turn = run_turn("Please revise my plan.", self.database, model=planner())
        self.assertEqual(turn.plan["status"], "draft")
        self.assertEqual(turn.plan["replaces_plan_id"], self.confirmed)
        self.assertIn("I suggest revising your confirmed plan", turn.text)
        self.assertEqual(get_plan(self.database, self.confirmed)["status"], "confirmed")

    def test_later_deadline_is_not_a_conflict(self):
        turn = self.sync(("sample-later", "Databases update", "Databases Reading was moved to 2026-12-11."))
        self.assertEqual(turn.report["updated"], 1)
        self.assertIsNone(turn.plan)


class RequestedPlanningTest(unittest.TestCase):
    def setUp(self):
        self.database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"

    def test_combined_sync_and_plan_saves_new_tasks_before_retrieval_and_planning(self):
        for steps in (
            [[("list_gmail_messages", {})], [("retrieve_context", {})], [("build_plan", {"horizon": "saturday"})]],
            [[("list_gmail_messages", {})], [("build_plan", {"horizon": "saturday"})]],
            [[("retrieve_context", {})], [("build_plan", {"horizon": "saturday"})]],
            [[("list_gmail_messages", {})]],
        ):
            with self.subTest(steps=steps):
                database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
                turn = run_turn("Check my email, then plan 2 hours on Saturday.", database,
                                mailbox=Mailbox("sample"), model=scripted(*steps), extract_model=None)
                self.assertEqual(len(list_tasks(database)), 3)
                self.assertEqual(turn.plan["status"], "draft")
                self.assertEqual({b["title"] for b in turn.plan["blocks"]},
                                 {"Linear Algebra Problem Set", "Databases Reading"})
                tools = [e["tool"] for e in turn.events]
                last_save = max(i for i, tool in enumerate(tools) if tool == "upsert_task")
                first_lookup = tools.index("retrieve_context")
                self.assertLess(last_save, first_lookup)
                self.assertNotIn("Import or add a task first", turn.text)

    def test_sync_alone_cannot_plan_even_if_model_calls_the_planner(self):
        model = scripted([("list_gmail_messages", {})], [("retrieve_context", {})],
                         [("build_plan", {"horizon": "saturday", "availability": "2 hours"})])
        for button in (False, True):
            with self.subTest(button=button):
                database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
                if button:
                    turn = sync_mailbox(database, Mailbox("sample"), model=model, extract_model=None)
                else:
                    turn = run_turn("Check my email. I have 2 hours on Saturday.", database,
                                    mailbox=Mailbox("sample"), model=model, extract_model=None)
                self.assertEqual(len(list_tasks(database)), 3)
                self.assertIsNone(turn.plan)
                self.assertIsNone(turn.clarify)
                self.assertIsNone(latest_plan(database))
                self.assertIn("student did not ask for a plan", turn.events[-1]["result"])

    def test_availability_questions_and_negations_do_not_authorize_a_plan(self):
        import_sample_inbox(self.database)
        for message in (
            "I have 2 hours on Saturday.", "What is my study plan?", "How do I make a study plan?",
            "Don't plan 2 hours on Saturday.", "I don't need a study plan.",
            "Check my email, but don't make a study plan.",
        ):
            with self.subTest(message=message):
                turn = run_turn(message, self.database, model=planner("saturday", "2 hours"))
                self.assertIsNone(turn.plan)
                self.assertIsNone(latest_plan(self.database))

    def test_declines_and_questions_are_not_availability_replies_for_a_pending_plan(self):
        import_sample_inbox(self.database)
        for message in ("Don't plan my 2 hours on Saturday.", "What does 2 hours mean?", "Is 2 hours enough?"):
            with self.subTest(message=message):
                turn = run_turn(message, self.database, pending_plan=True, model=planner("saturday"))
                self.assertIsNone(turn.plan)
                self.assertIsNone(latest_plan(self.database))

    def test_explicit_requests_in_common_phrasings_are_accepted(self):
        import_sample_inbox(self.database)
        for request in ("Can you make me a study plan?", "I'd like a study plan.",
                        "Would you mind planning my weekend?", "can u plan my studying"):
            with self.subTest(request=request):
                turn = run_turn(request + " I have 2 hours on Saturday.", self.database, model=planner("saturday"))
                self.assertEqual(turn.plan["status"], "draft")

    def test_a_model_failure_after_listing_still_saves_before_requested_planning(self):
        def unavailable(_messages):
            raise OSError("model unavailable after listing")

        turn = run_turn("Check my email, then plan 2 hours on Saturday.", self.database,
                        mailbox=Mailbox("sample"), model=scripted([("list_gmail_messages", {})], unavailable),
                        extract_model=None)
        self.assertEqual(turn.error, "unavailable")
        self.assertEqual(len(list_tasks(self.database)), 3)
        self.assertEqual(turn.plan["status"], "draft")


if __name__ == "__main__":
    unittest.main()
