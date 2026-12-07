"""Course-aware identity, migration, and safe cleanup of old task rows."""

import os
import sqlite3
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from secretary.agent.secretary_agent import run_turn
from secretary.pipeline import save_merged
from secretary.processing.courses import display_title, task_course
from secretary.processing.email_parser import message_records
from secretary.storage.task_store import (
    import_records, list_tasks, list_steps, merge_duplicate_task, open_tasks, reconcile_task_duplicates,
    resolve_duplicate, save_manual_task, save_steps, set_task_completion, set_task_course, update_task_due,
)
from tests.helpers import scripted


class CourseDuplicateTest(unittest.TestCase):
    def setUp(self):
        self.database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"

    def email(self, ident, course, due="2026-12-09"):
        return message_records(ident, f"[{course}] HW 3", f"HW 3 is due {due}.")

    def test_different_courses_same_title_and_date_stay_separate(self):
        save_merged(self.database, self.email("one", "COMS 4995"))
        save_merged(self.database, self.email("two", "COMS 4705"))
        result = reconcile_task_duplicates(self.database)
        self.assertEqual(result["merged"], 0)
        self.assertEqual({t["course"] for t in list_tasks(self.database)}, {"COMS 4995", "COMS 4705"})
        self.assertTrue(all(not t["duplicate_of"] for t in list_tasks(self.database)))

    def test_same_course_alias_repeated_notice_is_one_task(self):
        save_merged(self.database, self.email("one", "COMS 4995"))
        other = self.email("two", "COMS4995")[0]
        other["title"] = "Homework 3"
        save_merged(self.database, [other])
        self.assertEqual(len(list_tasks(self.database)), 1)

    def test_chat_course_names_are_preserved_and_unknown_names_are_not_guessed(self):
        for course in ("AI", "COMS 4995"):
            title = f"{course}'s HW3"
            message = f"Add {title} due 2026-12-09"
            run_turn(message, self.database, model=scripted(
                [("extract_action_items", {"source_id": "chat", "text": title})],
                [("upsert_task", {"candidate_id": "c1"})],
            ), extract_model=None)
        self.assertEqual({t["course"] for t in list_tasks(self.database)}, {"AI", "COMS 4995"})
        self.assertIsNone(task_course({"title": "HW3", "source_subject": "Reminder"}))

    def test_old_known_duplicates_merge_and_preserve_completed_state_and_steps(self):
        first, second = self.email("one", "COMS 4995")[0], self.email("two", "COMS 4995")[0]
        import_records(self.database, [first, second])
        set_task_completion(self.database, second["source_id"], True)
        save_steps(self.database, second["source_id"], [("Solve", 30)])
        result = reconcile_task_duplicates(self.database)
        self.assertEqual(result["merged"], 1)
        [task] = list_tasks(self.database)
        self.assertTrue(task["completed"])
        self.assertEqual(list_steps(self.database)[task["source_id"]][0]["title"], "Solve")
        import_records(self.database, [second])
        self.assertEqual(len(list_tasks(self.database)), 1)

    def test_unknown_course_gets_confirmation_and_can_be_merged_explicitly(self):
        import_records(self.database, self.email("one", "COMS 4995"))
        save_manual_task(self.database, "HW3", date(2026, 12, 9))
        result = reconcile_task_duplicates(self.database)
        self.assertEqual(result["merged"], 0)
        tasks = list_tasks(self.database)
        self.assertEqual(len(tasks), 2)
        self.assertTrue(all(t["duplicate_of"] for t in tasks))
        source = next(t for t in tasks if not t["course"])
        target = next(t for t in tasks if t["course"])
        self.assertEqual(merge_duplicate_task(self.database, source["source_id"], target["source_id"])["status"], "merged")
        self.assertEqual(len(list_tasks(self.database)), 1)

    def test_unknown_email_and_chat_are_flagged_instead_of_silently_dropped(self):
        import_records(self.database, message_records("one", "Reminder", "HW3 is due 2026-12-09."))
        save_manual_task(self.database, "Homework 3", date(2026, 12, 9))
        reconcile_task_duplicates(self.database)
        tasks = list_tasks(self.database)
        self.assertEqual(len(tasks), 2)
        self.assertTrue(all(t["duplicate_of"] for t in tasks))

    def test_legacy_database_gets_course_column_without_losing_tasks(self):
        with sqlite3.connect(self.database) as connection:
            connection.execute("CREATE TABLE tasks (source_id TEXT PRIMARY KEY, source_subject TEXT NOT NULL, excerpt TEXT NOT NULL, title TEXT NOT NULL, due TEXT)")
            connection.execute("INSERT INTO tasks VALUES ('old', 'COMS 4995 HW3', 'Old source', 'HW3', '2026-12-09')")
        reconcile_task_duplicates(self.database)
        [task] = list_tasks(self.database)
        self.assertEqual((task["source_id"], task["course"]), ("old", "COMS 4995"))

    def test_different_course_cannot_be_explicitly_merged(self):
        import_records(self.database, self.email("one", "AI") + self.email("two", "COMS 4995"))
        one, two = list_tasks(self.database)
        self.assertEqual(merge_duplicate_task(self.database, one["source_id"], two["source_id"])["status"], "different_courses")
        self.assertEqual(len(list_tasks(self.database)), 2)

    def test_different_task_answer_is_remembered_for_manual_rows_too(self):
        save_manual_task(self.database, "HW3", date(2026, 12, 9))
        save_manual_task(self.database, "Homework 3", date(2026, 12, 10))
        reconcile_task_duplicates(self.database)
        task = list_tasks(self.database)[0]
        resolve_duplicate(self.database, task, same=False)
        reconcile_task_duplicates(self.database)
        self.assertTrue(all(not t["duplicate_of"] for t in list_tasks(self.database)))

    def test_setting_course_resolves_ambiguity_and_date_edit_keeps_the_task_identity(self):
        save_manual_task(self.database, "HW3", date(2026, 12, 9))
        [task] = list_tasks(self.database)
        save_steps(self.database, task["source_id"], [("Read", 30)])
        self.assertTrue(set_task_course(self.database, task, "COMS4995"))
        task = list_tasks(self.database)[0]
        self.assertEqual(task["course"], "COMS 4995")
        self.assertTrue(update_task_due(self.database, task, date(2026, 12, 10)))
        [updated] = list_tasks(self.database)
        self.assertEqual(updated["source_id"], task["source_id"])
        self.assertIn(updated["source_id"], list_steps(self.database))

    def test_dot_date_does_not_become_part_of_the_homework_title(self):
        run_turn("Add a Homework 3 due on 12.9", self.database, model=scripted(
            [("extract_action_items", {"source_id": "chat", "text": "Homework 3 due on 12.9"})],
            [("upsert_task", {"candidate_id": "c1"})],
        ), extract_model=None)
        [task] = list_tasks(self.database)
        self.assertEqual((task["title"], task["due"]), ("Homework 3", "2026-12-09"))

    def test_course_labels_and_merge_controls_are_visible(self):
        import_records(self.database, self.email("one", "COMS 4995"))
        save_manual_task(self.database, "HW3", date(2026, 12, 9))
        with patch.dict(os.environ, {"STUDENT_SECRETARY_DB": str(self.database)}):
            app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py"), default_timeout=30).run()
            self.assertFalse(app.exception)
            self.assertTrue(any("COMS 4995" in m.value for m in app.markdown))
            self.assertTrue(any(b.label == "Merge and remove duplicate" for b in app.button))
            self.assertTrue(any(t.label == "Course" for t in app.text_input))

    def test_unknown_course_does_not_change_another_homeworks_date(self):
        import_records(self.database, message_records("one", "Reminder", "HW3 is due 2026-12-09."))
        run_turn("Add Homework 3 due 2026-12-14", self.database, model=scripted(
            [("extract_action_items", {"source_id": "chat", "text": "Homework 3"})],
            [("upsert_task", {"candidate_id": "c1"})],
        ), extract_model=None)
        self.assertEqual({t["due"] for t in list_tasks(self.database)}, {"2026-12-09", "2026-12-14"})

    def test_lookup_asks_for_course_and_planning_keeps_course_labels(self):
        from secretary.agent.tools import Workflow
        from secretary.storage.task_store import planning_inputs
        import_records(self.database, self.email("one", "AI") + self.email("two", "COMS 4995"))
        workflow = Workflow(self.database)
        self.assertEqual(workflow.retrieve_context(task_id="HW3")["status"], "ambiguous_task")
        task = workflow.retrieve_context(task_id="COMS 4995 HW3")["task"]
        self.assertIn("COMS 4995", task["title"])
        self.assertEqual({t["title"] for t in planning_inputs(self.database)["tasks"]},
                         {"AI · HW 3", "COMS 4995 · HW 3"})

    def test_clearing_a_wrong_course_is_persistent(self):
        import_records(self.database, self.email("one", "COMS 4995"))
        self.assertTrue(set_task_course(self.database, list_tasks(self.database)[0], ""))
        reconcile_task_duplicates(self.database)
        self.assertIsNone(task_course(list_tasks(self.database)[0]))
        self.assertIsNone(task_course({"title": "Online Exam"}))
        self.assertIsNone(task_course({"title": "Chapter 5 Reading"}))

    def test_course_must_be_copied_as_words_from_email(self):
        from secretary.processing.llm_extractor import ProposedTask, verify
        for proposed in ("AI", "COMS 4995"):
            result, _ = verify(ProposedTask(message_id="x", title="HW3", due=date(2026, 12, 9),
                category="assignment", course=proposed, evidence="HW3 is due 2026-12-09."),
                ("x", "Reminder", "Email: HW3 is due 2026-12-09."), 0)
            self.assertIsNone(result["course"])
        result, _ = verify(ProposedTask(message_id="x", title="HW3", due=date(2026, 12, 9),
            category="assignment", course="Artificial Intelligence", evidence="HW3 is due 2026-12-09."),
            ("x", "Artificial Intelligence", "HW3 is due 2026-12-09."), 0)
        self.assertEqual(result["course"], "Artificial Intelligence")

    def test_confirmed_different_rows_are_not_auto_merged_after_setting_same_course(self):
        save_manual_task(self.database, "HW3", date(2026, 12, 9))
        save_manual_task(self.database, "Homework 3", date(2026, 12, 9))
        reconcile_task_duplicates(self.database)
        resolve_duplicate(self.database, list_tasks(self.database)[0], same=False)
        for task in list_tasks(self.database):
            set_task_course(self.database, task, "COMS 4995")
        self.assertEqual(reconcile_task_duplicates(self.database)["merged"], 0)
        self.assertEqual(len(list_tasks(self.database)), 2)

    def test_ui_merge_removes_only_the_chosen_duplicate(self):
        import_records(self.database, self.email("one", "COMS 4995") + self.email("two", "AI"))
        save_manual_task(self.database, "HW3", date(2026, 12, 9))
        tasks = list_tasks(self.database)
        source = next(t["source_id"] for t in tasks if not t["course"])
        target = next(t["source_id"] for t in tasks if t["course"] == "COMS 4995")
        with patch.dict(os.environ, {"STUDENT_SECRETARY_DB": str(self.database)}):
            app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py"), default_timeout=30).run()
            app.selectbox(key=f"merge-target-{source}").set_value(target).run()
            app.button(key=f"merge-{source}").click().run()
            self.assertFalse(app.exception)
        self.assertEqual({t["course"] for t in list_tasks(self.database)}, {"AI", "COMS 4995"})
        # A retry of the merged manual source must not resurrect its duplicate marker.
        save_manual_task(self.database, "HW3", date(2026, 12, 9))
        self.assertEqual(len(list_tasks(self.database)), 2)

    def test_ui_course_edit_merges_a_confirmed_course_match(self):
        import_records(self.database, self.email("one", "COMS 4995"))
        save_manual_task(self.database, "Homework 3", date(2026, 12, 9))
        source = next(t["source_id"] for t in list_tasks(self.database) if not t["course"])
        with patch.dict(os.environ, {"STUDENT_SECRETARY_DB": str(self.database)}):
            app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py"), default_timeout=30).run()
            app.text_input(key=f"course-{source}").set_value("COMS 4995").run()
            app.button(key=f"save-course-{source}").click().run()
            self.assertFalse(app.exception)
        self.assertEqual(len(list_tasks(self.database)), 1)
