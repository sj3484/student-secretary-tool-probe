"""Proposal items added on 12/5: steps for large tasks, learned estimates, stored preferences,
protected hours, and reusing the student's corrections on later imports."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from secretary.agent.planner import build_plan, describe_plan, parse_steps, suggest_steps
from secretary.pipeline import save_merged
from secretary.processing.dedupe import apply_corrections
from secretary.processing.email_parser import message_records
from secretary.storage.task_store import (
    correct_task,
    latest_plan,
    list_steps,
    list_tasks,
    load_preferences,
    resolve_plan,
    save_preferences,
    save_steps,
    set_step_done,
    set_task_completion,
    set_task_minutes,
)

APP = str(Path(__file__).resolve().parents[1] / "app.py")


class Database(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.database = Path(folder) / "tasks.sqlite3"

    def receive(self, message_id, body, subject="Course"):
        save_merged(self.database, message_records(message_id, subject, body))

    def task(self, title):
        return next(task for task in list_tasks(self.database) if task["title"] == title)

    def blocks(self, plan):
        return [(b["start"], b["end"], b["title"], b.get("detail")) for b in plan["blocks"]]


class ProtectedHoursTest(Database):
    def test_lunch_is_kept_free_and_a_block_is_split_around_it(self):
        self.receive("m1", "Lab 6 is due December 9. Essay 2 is due December 11.")
        self.assertEqual(save_preferences(self.database, {"protected": [
            {"label": "Lunch", "start": "12:00", "end": "13:00", "days": "every day"}]}), [])
        plan = build_plan(self.database, 180, None, "11:30", None)  # Saturday 11:30–14:30
        self.assertEqual(self.blocks(plan), [
            ("11:30", "12:00", "Lab 6", "part 1"),
            ("13:00", "13:30", "Lab 6", "part 2"),
            ("13:30", "14:30", "Essay 2", None),
        ])
        self.assertEqual(plan["protected"], [{"label": "Lunch", "start": "12:00", "end": "13:00"}])
        self.assertIn("Kept your protected time free: Lunch 12:00–13:00.", describe_plan(plan, "plan"))

    def test_window_applies_only_on_its_days(self):
        self.receive("m1", "Lab 6 is due December 9.")
        save_preferences(self.database, {"protected": [
            {"label": "Work", "start": "14:00", "end": "18:00", "days": "weekdays"}]})
        saturday = build_plan(self.database, 60, None, "14:00", None)  # 2026-12-05 is a Saturday
        self.assertEqual(self.blocks(saturday), [("14:00", "15:00", "Lab 6", None)])
        monday = build_plan(self.database, 300, None, "14:00", "2026-12-07")
        self.assertEqual(self.blocks(monday), [("18:00", "19:00", "Lab 6", None)])

    def test_preferences_are_validated_and_used(self):
        problems = save_preferences(self.database, {"default_start": "2pm", "protected": [
            {"label": "Dinner", "start": "19:00", "end": "18:00"}]})
        self.assertIn("Default start time must be HH:MM.", problems)
        self.assertIn("Dinner: the end must be after the start, on the same day.", problems)
        self.assertEqual(load_preferences(self.database)["default_start"], "14:00")  # nothing saved
        self.receive("m1", "Lab 6 is due December 9.")
        save_preferences(self.database, {"default_start": "10:00", "max_daily_minutes": 120})
        plan = build_plan(self.database, 300, None, None, None)
        self.assertEqual((plan["start"], plan["minutes"], plan["capped_from"]), ("10:00", 120, 300))
        self.assertIn("capped at 2 hours a day", describe_plan(plan, "plan"))

    def test_changing_preferences_makes_a_draft_stale(self):
        self.receive("m1", "Lab 6 is due December 9.")
        draft = build_plan(self.database, 120, None, None, None)
        save_preferences(self.database, {"protected": [{"label": "Gym", "start": "14:00", "end": "15:00"}]})
        self.assertEqual(resolve_plan(self.database, draft["plan_id"], approve=True), "stale")
        self.assertEqual(latest_plan(self.database)["changed_tasks"], ["Study preferences"])


class StepsTest(Database):
    def test_steps_are_scheduled_in_order_and_finish_the_task(self):
        self.receive("m1", "Final Project is due December 14. Lab 6 is due December 9.")
        project = self.task("Final Project")
        save_steps(self.database, project["source_id"], [("Outline", 30), ("Build", 90), ("Write-up", 60)])
        plan = build_plan(self.database, 240, None, "09:00", None)
        self.assertEqual(self.blocks(plan), [
            ("09:00", "10:00", "Lab 6", None),
            ("10:00", "10:30", "Final Project", "Outline"),
            ("10:30", "12:00", "Final Project", "Build"),
            ("12:00", "13:00", "Final Project", "Write-up"),
        ])
        # Checking a step off changes what the draft was built from.
        steps = list_steps(self.database)[project["source_id"]]
        self.assertFalse(set_step_done(self.database, steps[0]["id"], True))
        self.assertEqual(resolve_plan(self.database, plan["plan_id"], approve=True), "stale")
        self.assertFalse(self.task("Final Project")["completed"])
        set_step_done(self.database, steps[1]["id"], True)
        self.assertTrue(set_step_done(self.database, steps[2]["id"], True))
        self.assertTrue(self.task("Final Project")["completed"])

    def test_a_step_that_does_not_fit_is_scheduled_in_part(self):
        self.receive("m1", "Final Project is due December 14.")
        project = self.task("Final Project")
        save_steps(self.database, project["source_id"], [("Outline", 30), ("Build", 120)])
        plan = build_plan(self.database, 90, None, "09:00", None)
        self.assertEqual(self.blocks(plan), [
            ("09:00", "09:30", "Final Project", "Outline"),
            ("09:30", "10:30", "Final Project", "Build · part 1"),
        ])
        self.assertIn({"title": "Final Project · Build", "reason": "Partly scheduled; 60 more minutes needed"},
                      plan["conflicts"])

    def test_resaving_keeps_finished_steps_and_rejects_bad_input(self):
        self.receive("m1", "Final Project is due December 14.")
        source_id = self.task("Final Project")["source_id"]
        save_steps(self.database, source_id, [("Outline", 30), ("Build", 90)])
        set_step_done(self.database, list_steps(self.database)[source_id][0]["id"], True)
        save_steps(self.database, source_id, [("Outline", 30), ("Build", 60), ("Demo video", 30)])
        self.assertEqual([s["done"] for s in list_steps(self.database)[source_id]], [1, 0, 0])
        with self.assertRaises(ValueError):
            save_steps(self.database, source_id, [("Outline", 0)])

    def test_suggested_and_typed_steps(self):
        self.assertEqual(
            [title for title, _ in suggest_steps("Final Project", 240)],
            ["Re-read the requirements", "Outline", "Draft or build", "Revise and test", "Final check and submit"],
        )
        self.assertEqual(sum(minutes for _, minutes in suggest_steps("HW 4", 60)), 60)
        # A project gets at least its typical total even when the learned estimate is small.
        self.assertEqual(sum(minutes for _, minutes in suggest_steps("Final Project", 105)), 360)
        self.assertEqual(
            parse_steps("Outline | 30\n- Draft - 90 min\nProofread", 60),
            [("Outline", 30), ("Draft", 90), ("Proofread", 20)],
        )


class LearnedEstimateTest(Database):
    def test_estimate_learns_from_finished_tasks_and_yields_to_the_students_own(self):
        self.receive("m1", "Lab 5 is due December 3. Lab 4 is due December 2. Lab 6 is due December 9.")
        plan = build_plan(self.database, 240, None, "09:00", None)
        self.assertEqual(plan["blocks"][0]["estimate"], "60 min · default")
        for title, minutes in (("Lab 4", 90), ("Lab 5", 120)):
            task = self.task(title)
            set_task_completion(self.database, task["source_id"], True)
            set_task_minutes(self.database, task["source_id"], estimate=None, actual=minutes)
        plan = build_plan(self.database, 240, None, "09:00", None)
        self.assertEqual(self.blocks(plan), [("09:00", "10:45", "Lab 6", None)])  # median 105 min
        self.assertEqual(plan["blocks"][0]["estimate"], "105 min · learned from 2 finished tasks")
        set_task_minutes(self.database, self.task("Lab 6")["source_id"], estimate=45, actual=None)
        plan = build_plan(self.database, 240, None, "09:00", None)
        self.assertEqual(plan["blocks"][0]["estimate"], "45 min · your estimate")


class CorrectionTest(Database):
    def test_renamed_task_absorbs_later_notices_of_the_same_task(self):
        self.receive("m1", "HW 4 is due December 10.")
        self.assertTrue(correct_task(self.database, self.task("HW 4"), title="Agents HW 4: Tool calling"))
        # A repeat of the notice is recognized under the corrected title, so no second task appears.
        self.receive("m2", "Reminder: HW 4 is due December 10.")
        # A later change of date updates the renamed task.
        self.receive("m3", "HW 4 was moved to December 12.")
        tasks = list_tasks(self.database)
        self.assertEqual([(t["title"], t["due"]) for t in tasks], [("Agents HW 4: Tool calling", "2026-12-12")])

    def test_category_fix_is_reused_for_a_new_notice(self):
        records = message_records("m1", "Course", "HW 4 is due December 10.")
        corrected = apply_corrections(records, {"homework 4": {"title": "Agents HW 4", "category": "deadline"}})
        self.assertEqual(
            (corrected[0]["title"], corrected[0]["category"], corrected[0]["source_title"]),
            ("Agents HW 4", "deadline", "HW 4"),
        )

    def test_a_stale_correction_is_refused(self):
        self.receive("m1", "HW 4 is due December 10.")
        task = self.task("HW 4")
        self.assertTrue(correct_task(self.database, task, category="deadline"))
        self.assertFalse(correct_task(self.database, task, title="Something else"))  # the screen was out of date
        with self.assertRaises(ValueError):
            correct_task(self.database, self.task("HW 4"), category="hobby")


class ScreenTest(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.database = Path(folder) / "tasks.sqlite3"
        self.enterContext(patch.dict(os.environ, {"STUDENT_SECRETARY_DB": str(self.database)}))
        save_merged(self.database, message_records("m1", "Course", "Final Project is due December 14."))
        self.source_id = list_tasks(self.database)[0]["source_id"]

    def test_steps_and_estimate_are_shown_and_saved_from_the_task_menu(self):
        at = AppTest.from_file(APP, default_timeout=30).run()
        self.assertFalse(at.exception)
        self.assertTrue(any("~60 min" in m.value for m in at.markdown))
        at.button(key=f"suggest-{self.source_id}").click().run()
        self.assertIn("Outline |", at.text_area(key=f"steps-text-{self.source_id}").value)
        at.text_area(key=f"steps-text-{self.source_id}").set_value("Outline | 30\nBuild | 90").run()
        at.button(key=f"save-steps-{self.source_id}").click().run()
        self.assertEqual([s["title"] for s in list_steps(self.database)[self.source_id]], ["Outline", "Build"])
        self.assertTrue(any("0/2 steps" in m.value for m in at.markdown))

    def test_preferences_form_saves_protected_time(self):
        at = AppTest.from_file(APP, default_timeout=30).run()
        self.assertTrue(any(e.label == "Study preferences" for e in at.expander))
        at.text_input[[w.label for w in at.text_input].index("Default start")].set_value("09:30")
        next(b for b in at.button if b.label == "Save preferences").click().run()
        self.assertFalse(at.exception)
        self.assertEqual(load_preferences(self.database)["default_start"], "09:30")


if __name__ == "__main__":
    unittest.main()
