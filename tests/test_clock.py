"""The student's clock: real America/New_York time by default, a fixed demo day on request,
and plans that never use time that has already passed."""
import os
import unittest
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from secretary.agent.guardrails import explicit_due_date
from secretary.agent.planner import describe_plan, horizon_days, make_plan, requested_horizon
from secretary.agent.secretary_agent import instructions, run_turn
from secretary.config import TIMEZONE, TODAY_ENV, current_date, current_time
from secretary.storage.task_store import import_records, period_range


def at(value: str):
    """Run with STUDENT_SECRETARY_TODAY set to `value`."""
    return patch.dict(os.environ, {TODAY_ENV: value})


class ClockTest(unittest.TestCase):
    def test_unset_means_the_real_new_york_date(self):
        with patch.dict(os.environ):
            os.environ.pop(TODAY_ENV, None)
            self.assertEqual(current_date(), datetime.now(TIMEZONE).date())

    def test_a_fixed_date_keeps_the_real_time_of_day(self):
        with at("2026-12-04"):
            self.assertEqual(current_date(), date(2026, 12, 4))
            self.assertEqual(current_time().hour, datetime.now(TIMEZONE).hour)

    def test_a_fixed_date_and_time(self):
        with at("2026-12-07T15:10"):
            self.assertEqual(current_time(), datetime(2026, 12, 7, 15, 10))

    def test_an_invalid_value_is_reported(self):
        with at("Dec 4"), self.assertRaises(ValueError):
            current_date()

    def test_relative_words_follow_the_clock(self):
        with at("2026-12-07T09:00"):  # Monday
            self.assertEqual(explicit_due_date("add essay due Friday"), date(2026, 12, 11))
            self.assertEqual(period_range("this_week"), (date(2026, 12, 7), date(2026, 12, 14)))
            self.assertIn("2026-12-07", instructions())
            self.assertIn("09:00", instructions())
        with at("2026-12-04T09:00"):  # Friday
            self.assertEqual(explicit_due_date("add essay due Friday"), date(2026, 12, 4))
            self.assertIn("2026-12-04", instructions())

    def test_this_and_next_friday_use_the_same_week_in_deadlines_and_plans(self):
        for when, phrase, expected in (("2026-12-07", "this Friday", 11),
                                       ("2026-12-07", "next Friday", 18),
                                       ("2026-12-12", "this Friday", 11),
                                       ("2026-12-12", "Friday", 18)):
            with self.subTest(when=when, phrase=phrase), at(when):
                friday = date(2026, 12, expected)
                self.assertEqual(explicit_due_date(f"add essay due {phrase}"), friday)
                self.assertEqual(horizon_days(requested_horizon(f"plan two hours on {phrase}")), [friday])

    def test_a_weekday_deadline_lookup_uses_only_the_requested_day_without_a_model(self):
        database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        import_records(database, [
            {"source_id": "this", "source_subject": "Course", "excerpt": "Report is due Friday.",
             "title": "Report", "due": "2026-12-11"},
            {"source_id": "next", "source_subject": "Course", "excerpt": "Quiz is due next Friday.",
             "title": "Quiz", "due": "2026-12-18"},
        ])
        with at("2026-12-07T09:00"):
            turn = run_turn("What's due this Friday?", database, model=None)
        self.assertEqual(turn.text, "Due 2026-12-11:\n- Report · 2026-12-11")
        self.assertEqual(turn.trace, [("retrieve_context", "app")])


class PastTimeTest(unittest.TestCase):
    def setUp(self):
        self.database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        import_records(self.database, [{"source_id": "work", "source_subject": "Course", "excerpt": "Report is due December 31.",
                                       "title": "Report", "due": "2026-12-31"}])

    def test_a_start_time_that_has_passed_today_is_refused(self):
        with at("2026-12-07T08:30"):
            result = make_plan(self.database, "today", 60, "07:00")
        self.assertEqual(result["status"], "invalid_availability")
        self.assertIn("already passed", result["reason"])
        self.assertIn("08:30", result["reason"])

    def test_a_later_start_today_is_kept(self):
        with at("2026-12-07T08:30"):
            result = make_plan(self.database, "today", 60, "09:00")
        self.assertEqual(result["status"], "draft")
        self.assertEqual((result["blocks"][0]["day"], result["blocks"][0]["start"]), ("2026-12-07", "09:00"))

    def test_the_default_start_moves_to_the_next_half_hour(self):
        with at("2026-12-07T15:10"):
            result = make_plan(self.database, "today", 60)
        self.assertEqual(result["status"], "draft")
        self.assertEqual(result["start"], "15:30")
        self.assertEqual(result["moved_from"], "14:00")
        self.assertIn("14:00 has already passed today, so it starts at 15:30", describe_plan(result))

    def test_too_late_today(self):
        with at("2026-12-07T23:45"):
            result = make_plan(self.database, "today", 60)
        self.assertEqual(result["status"], "invalid_availability")
        self.assertIn("too late", result["reason"])

    def test_a_multi_day_plan_skips_today_once_its_window_has_passed(self):
        with at("2026-12-07T15:10"):
            result = make_plan(self.database, "week", 60, "14:00")
        self.assertEqual(result["status"], "draft")
        self.assertEqual(result["days"][0], "2026-12-08")
        self.assertEqual(len(result["days"]), 6)
        self.assertIn("starts 2026-12-08", describe_plan(result))

    def test_another_day_is_not_affected_by_the_time_of_day(self):
        with at("2026-12-07T22:00"):
            result = make_plan(self.database, "tomorrow", 60, "07:00")
        self.assertEqual(result["status"], "draft")
        self.assertEqual(result["blocks"][0]["start"], "07:00")


if __name__ == "__main__":
    unittest.main()
