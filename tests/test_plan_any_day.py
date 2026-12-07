"""Requested planning dates survive model defaults and availability follow-ups."""
import os
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from secretary.agent.planner import horizon_days, requested_horizon
from secretary.agent.secretary_agent import run_turn
from secretary.storage.task_store import import_records, latest_plan
from tests.helpers import scripted


class AnyDayPlanTest(unittest.TestCase):
    def setUp(self):
        self.database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        import_records(self.database, [{"source_id": "work", "source_subject": "Course", "excerpt": "Report is due December 31.",
                                       "title": "Report", "due": "2026-12-31"}])

    def model(self):
        # Reproduce a model incorrectly defaulting the tool argument to weekend.
        return scripted([("retrieve_context", {})], [("build_plan", {"horizon": "weekend"})])

    def test_requested_tomorrow_overrides_the_models_weekend(self):
        turn = run_turn("Plan two hours tomorrow", self.database, model=self.model())
        self.assertEqual(turn.plan["status"], "draft")
        self.assertEqual(turn.plan["days"], ["2026-12-05"])

    def test_model_stopping_after_lookup_preserves_the_requested_day(self):
        turn = run_turn("plan my study for tomorrow", self.database,
                        model=scripted([("retrieve_context", {})], text="Here are your tasks."))
        self.assertEqual(turn.plan["status"], "needs_availability")
        self.assertEqual(turn.clarify["horizon"], "2026-12-05")
        self.assertNotIn("weekend", turn.text)
        self.assertIn("Sat, Dec 5", turn.text)

    def test_every_weekday_can_be_planned(self):
        for weekday, expected in (("Monday", 7), ("Tuesday", 8), ("Wednesday", 9), ("Thursday", 10),
                                  ("Friday", 4), ("Saturday", 5), ("Sunday", 6)):
            with self.subTest(day=weekday):
                turn = run_turn(f"Plan two hours on {weekday}", self.database, model=self.model())
                self.assertEqual(turn.plan["status"], "draft")
                self.assertEqual(turn.plan["days"], [f"2026-12-{expected:02d}"])

    def test_today_tonight_and_specific_date_formats(self):
        for words, expected in (("today", "2026-12-04"), ("tonight", "2026-12-04"),
                                ("2026-12-09", "2026-12-09"), ("December 9", "2026-12-09"),
                                ("12/9", "2026-12-09"), ("12.9", "2026-12-09")):
            with self.subTest(words=words):
                turn = run_turn(f"Plan two hours for {words}", self.database, model=self.model())
                self.assertEqual(turn.plan["status"], "draft")
                self.assertEqual(turn.plan["days"], [expected])

    def test_availability_reply_keeps_the_previous_requested_day(self):
        asked = run_turn("Plan my study for Tuesday", self.database, model=self.model())
        self.assertIsNone(latest_plan(self.database))
        reply = run_turn("2 hours", self.database, pending_plan=True,
                         pending_horizon=asked.clarify["horizon"], model=None)
        self.assertEqual(reply.plan["days"], ["2026-12-08"])

    def test_reply_can_change_the_requested_day(self):
        turn = run_turn("2 hours on Wednesday", self.database, pending_plan=True,
                        pending_horizon="2026-12-08", model=None)
        self.assertEqual(turn.plan["days"], ["2026-12-09"])

    def test_a_bare_weekday_updates_a_pending_plan_before_the_time_budget(self):
        with patch.dict(os.environ, {"STUDENT_SECRETARY_TODAY": "2026-12-07T09:00"}):
            asked = run_turn("this Friday", self.database, pending_plan=True,
                             pending_horizon="2026-12-10", model=None)
            self.assertEqual(asked.clarify["horizon"], "2026-12-11")
            answer = run_turn("2 hours at 3 pm", self.database, pending_plan=True,
                              pending_horizon=asked.clarify["horizon"], model=None)
            self.assertEqual((answer.plan["days"], answer.plan["start"]), (["2026-12-11"], "15:00"))

    def test_followup_preserves_the_start_time_too(self):
        asked = run_turn("Plan tomorrow from 9am", self.database, model=self.model())
        reply = run_turn("2 hours", self.database, pending_plan=True,
                         pending_horizon=asked.clarify["horizon"], pending_start=asked.clarify["start_time"], model=None)
        self.assertEqual((reply.plan["days"], reply.plan["start"]), (["2026-12-05"], "09:00"))

    def test_invalid_and_past_dates_do_not_become_weekend_plans(self):
        for when in ("2026-12-03", "December 32", "yesterday"):
            with self.subTest(when=when):
                turn = run_turn(f"Plan two hours for {when}", self.database, model=self.model())
                self.assertEqual(turn.plan["status"], "invalid_availability")
        self.assertIsNone(latest_plan(self.database))

    def test_weekday_abbreviations_and_next_occurrence(self):
        self.assertEqual(horizon_days("next Friday"), [date(2026, 12, 11)])
        self.assertEqual(horizon_days("Mon"), [date(2026, 12, 7)])
        self.assertEqual(horizon_days("this Thursday"), [date(2026, 12, 3)])
        self.assertEqual(requested_horizon("Plan two hours on Wed"), "wednesday")
        self.assertIsNone(requested_horizon("two hours"))

    def test_email_clause_does_not_override_the_planning_date(self):
        self.assertEqual(requested_horizon("HW3 is due 2026-12-14; plan two hours on Wednesday"), "wednesday")

    def test_ui_remembers_the_day_across_the_availability_question(self):
        with patch.dict(os.environ, {"STUDENT_SECRETARY_DB": str(self.database)}), \
                patch("secretary.agent.secretary_agent.chat_model", return_value=self.model()):
            app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py"), default_timeout=30).run()
            app.chat_input[0].set_value("Plan my study for Tuesday").run()
            self.assertFalse(app.exception)
            self.assertEqual(app.session_state["pending_plan_horizon"], "2026-12-08")
            app.chat_input[0].set_value("2 hours").run()
            self.assertFalse(app.exception)
            self.assertFalse(app.session_state["pending_plan"])
        self.assertEqual(latest_plan(self.database)["days"], ["2026-12-08"])

    def test_date_without_year_uses_the_existing_project_clock(self):
        with patch("secretary.agent.planner.horizon_days", return_value=[date(2027, 1, 10)]):
            self.assertEqual(requested_horizon("Plan two hours on January 12"), "2027-01-12")

    def test_decimal_hours_are_not_mistaken_for_a_month_and_day(self):
        turn = run_turn("Plan 2.5 hours tomorrow", self.database, model=self.model())
        self.assertEqual((turn.plan["days"], turn.plan["minutes"]), (["2026-12-05"], 150))

    def test_requested_day_can_precede_the_plan_verb(self):
        turn = run_turn("I have two hours on Tuesday, can you plan my studying", self.database, model=self.model())
        self.assertEqual(turn.plan["days"], ["2026-12-08"])
