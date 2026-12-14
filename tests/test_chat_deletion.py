"""Chat deletion uses exact previews, supports ambiguity and cancellation, and keeps views consistent."""
import os
import json
from contextlib import closing
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from secretary.agent.secretary_agent import run_turn
from secretary.agent.planner import make_plan
from secretary.storage.task_store import (confirmed_plans, deletion_plans, get_plan, import_records, list_tasks,
                                           open_tasks, resolve_plan, set_task_completion)
from tests.test_live_questions import no_model


class ChatDeletionTest(unittest.TestCase):
    def setUp(self):
        self.database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        import_records(self.database, [
            {"source_id": "a", "source_subject": "COMS 4995", "excerpt": "HW3 due December 31.",
             "title": "HW3", "course": "COMS 4995", "due": "2026-12-31"},
            {"source_id": "b", "source_subject": "PHYS 1401", "excerpt": "HW3 due December 30.",
             "title": "HW3", "course": "PHYS 1401", "due": "2026-12-30"},
            {"source_id": "c", "source_subject": "Manual entry", "excerpt": "Read chapter 1.",
             "title": "Reading", "due": None},
        ])

    def turn(self, text, pending=None):
        return run_turn(text, self.database, pending_deletion=pending, model=no_model())

    def confirm(self, turn):
        return self.turn("confirm", turn.deletion)

    def plan(self):
        draft = make_plan(self.database, "tomorrow", 120, "14:00")
        self.assertEqual(resolve_plan(self.database, draft["plan_id"], approve=True), "confirmed")
        return get_plan(self.database, draft["plan_id"])

    def test_task_delete_waits_for_confirmation_and_removes_only_selected_course(self):
        before = list_tasks(self.database)
        turn = self.turn("Delete COMS 4995 HW3")
        self.assertEqual(turn.deletion["status"], "confirm")
        self.assertEqual(list_tasks(self.database), before)
        self.assertEqual(self.confirm(turn).deletion["status"], "deleted")
        self.assertEqual({t["source_id"] for t in list_tasks(self.database)}, {"b", "c"})

    def test_ambiguous_task_needs_selection_then_confirmation(self):
        turn = self.turn("delete HW3")
        self.assertEqual(turn.deletion["status"], "choose")
        self.assertEqual(len(turn.deletion["items"]), 2)
        self.assertEqual(self.confirm(turn).deletion["status"], "choose")
        chosen = self.turn("COMS 4995 HW3", turn.deletion)
        self.assertEqual(chosen.deletion["status"], "confirm")
        self.confirm(chosen)
        self.assertNotIn("a", {t["source_id"] for t in list_tasks(self.database)})

    def test_cancel_and_changed_snapshot_write_nothing(self):
        turn = self.turn("delete COMS4995 HW3")
        self.assertEqual(self.turn("cancel", turn.deletion).deletion["status"], "canceled")
        set_task_completion(self.database, "a", True)
        self.assertEqual(self.confirm(turn).deletion["status"], "stale")
        self.assertEqual(len(list_tasks(self.database)), 3)

    def test_needs_details_bulk_does_not_delete_complete_tasks(self):
        turn = self.turn("delete all tasks in Needs details")
        self.assertEqual([i["id"] for i in turn.deletion["items"]], ["c"])
        self.confirm(turn)
        self.assertEqual({t["source_id"] for t in list_tasks(self.database)}, {"a", "b"})

    def test_needs_details_scope_keeps_completed_tasks_missing_details(self):
        set_task_completion(self.database, "c", True)
        turn = self.turn("delete all tasks in Needs details")
        self.assertEqual(turn.deletion["status"], "missing")
        self.assertEqual(len(list_tasks(self.database)), 3)

    def test_bulk_confirmation_does_not_expand_to_new_tasks(self):
        turn = self.turn("delete all tasks")
        import_records(self.database, [{"source_id": "new", "source_subject": "Manual entry", "excerpt": "Note",
                                       "title": "New note", "due": None}])
        self.confirm(turn)
        self.assertEqual([t["source_id"] for t in list_tasks(self.database)], ["new"])

    def test_bulk_is_atomic_when_one_item_changed(self):
        turn = self.turn("delete all tasks")
        set_task_completion(self.database, "a", True)
        self.assertEqual(self.confirm(turn).deletion["status"], "stale")
        self.assertEqual(len(list_tasks(self.database)), 3)

    def test_plan_deletion_keeps_tasks(self):
        plan = self.plan()
        turn = self.turn(f"delete plan #{plan['id']}")
        self.assertEqual(len(confirmed_plans(self.database)), 1)
        self.confirm(turn)
        self.assertFalse(confirmed_plans(self.database))
        self.assertEqual(len(list_tasks(self.database)), 3)

    def test_session_delete_keeps_other_block_and_tasks(self):
        plan = self.plan()
        turn = self.turn("delete tomorrow's study session at 2pm")
        self.assertEqual(turn.deletion["status"], "confirm")
        self.confirm(turn)
        saved = get_plan(self.database, plan["id"])
        self.assertEqual(len(saved["blocks"]), 1)
        self.assertEqual(saved["blocks"][0]["start"], "15:00")
        self.assertEqual(saved["budgets"]["2026-12-05"]["minutes"], 60)
        self.assertEqual(len(list_tasks(self.database)), 3)

    def test_deleting_task_removes_only_its_linked_calendar_blocks(self):
        plan = self.plan()
        self.confirm(self.turn("delete COMS 4995 HW3"))
        blocks = get_plan(self.database, plan["id"])["blocks"]
        self.assertEqual([b["task_id"] for b in blocks], ["b"])

    def legacy_plan_with_same_name_courses(self):
        with closing(open_tasks(self.database)) as connection, connection:
            connection.execute("UPDATE tasks SET due = '2026-12-31' WHERE source_id = 'b'")
        plan = self.plan()
        for block in plan["blocks"]:
            block.pop("task_id")
        proposal = {key: value for key, value in plan.items() if key not in ("id", "status")}
        with closing(open_tasks(self.database)) as connection, connection:
            connection.execute("UPDATE plans SET proposal = ? WHERE id = ?", (json.dumps(proposal), plan["id"]))
        return plan

    def test_ambiguous_legacy_blocks_are_kept_and_disclosed(self):
        plan = self.legacy_plan_with_same_name_courses()
        turn = self.turn("delete COMS 4995 HW3")
        self.assertIn("older study blocks", turn.text)
        self.confirm(turn)
        self.assertEqual(len(get_plan(self.database, plan["id"])["blocks"]), 2)
        self.assertIn("b", {t["source_id"] for t in list_tasks(self.database)})

    def test_bulk_task_delete_removes_legacy_blocks_when_every_possible_match_is_deleted(self):
        self.legacy_plan_with_same_name_courses()
        turn = self.turn("delete all tasks")
        self.assertNotIn("older study blocks", turn.text)
        self.confirm(turn)
        self.assertFalse(list_tasks(self.database))
        self.assertFalse(confirmed_plans(self.database))

    def test_calendar_due_entry_and_study_entry_are_distinct_choices(self):
        self.plan()
        turn = self.turn("delete COMS 4995 HW3 from calendar")
        self.assertEqual({i["kind"] for i in turn.deletion["items"]}, {"task", "session"})
        self.assertEqual(turn.deletion["status"], "choose")

    def test_named_calendar_selection_does_not_rematch_a_legacy_block_to_another_course(self):
        set_task_completion(self.database, "b", True)
        plan = self.plan()
        for block in plan["blocks"]:
            block.pop("task_id")
        proposal = {key: value for key, value in plan.items() if key not in ("id", "status")}
        with closing(open_tasks(self.database)) as connection, connection:
            connection.execute("UPDATE plans SET proposal = ? WHERE id = ?", (json.dumps(proposal), plan["id"]))
            connection.execute("UPDATE tasks SET due = '2026-12-30' WHERE source_id = 'a'")
            connection.execute("UPDATE tasks SET due = '2026-12-31', completed = 0 WHERE source_id = 'b'")
        turn = self.turn("Delete PHYS 1401 HW3 from calendar")
        self.assertEqual([(item["kind"], item["id"]) for item in turn.deletion["items"]], [("task", "b")])
        self.assertFalse(turn.deletion["task_effects"]["sessions"])

    def test_changed_plan_does_not_apply_old_confirmation(self):
        plan = self.plan()
        turn = self.turn(f"delete plan #{plan['id']}")
        self.confirm(self.turn("delete tomorrow's study session at 2pm"))
        self.assertEqual(self.confirm(turn).deletion["status"], "stale")
        self.assertEqual(len(confirmed_plans(self.database)), 1)

    def test_calendar_task_and_session_scopes_do_not_mix(self):
        import_records(self.database, [
            {"source_id": "tomorrow", "source_subject": "MATH 1010", "excerpt": "Quiz 1 due December 5.",
             "title": "Quiz 1", "course": "MATH 1010", "due": "2026-12-05"},
        ])
        no_session = self.turn("Delete tomorrow's study session at 2pm from calendar")
        self.assertEqual(no_session.deletion["status"], "missing")
        self.plan()
        deadlines = self.turn("Delete all calendar deadlines tomorrow")
        self.assertEqual([(item["kind"], item["id"]) for item in deadlines.deletion["items"]],
                         [("task", "tomorrow")])

    def test_plan_number_and_state_narrow_selection(self):
        confirmed = self.plan()
        draft = make_plan(self.database, "tomorrow", 60, "16:00")
        session = self.turn(f"Delete the 2pm study session in plan #{confirmed['id']}")
        self.assertEqual([item["kind"] for item in session.deletion["items"]], ["session"])
        wrong_kind = self.turn(f"Delete the tasks in plan #{confirmed['id']}")
        self.assertEqual(wrong_kind.deletion["status"], "missing")
        matching = self.turn("Delete all confirmed plans")
        self.assertEqual([item["id"] for item in matching.deletion["items"]], [confirmed["id"]])
        self.assertNotEqual(draft["plan_id"], confirmed["id"])

    def test_unrecognized_course_and_nonexact_quoted_title_do_not_select_a_task(self):
        for message in ("Delete Algebra HW3", 'Delete Algebra "HW3"', 'Delete "HW3 makeup"'):
            with self.subTest(message=message):
                self.assertEqual(self.turn(message).deletion["status"], "missing")

    def test_question_does_not_select_a_task_from_pending_deletion(self):
        turn = self.turn("Delete HW3")
        answer = run_turn("Is PHYS 1401 HW3 due tomorrow?", self.database,
                          pending_deletion=turn.deletion, model=None)
        self.assertIsNone(answer.deletion)
        self.assertEqual(len(list_tasks(self.database)), 3)

    def test_delete_it_confirms_only_an_already_selected_task(self):
        ambiguous = self.turn("Delete HW3")
        self.assertEqual(self.turn("Delete it", ambiguous.deletion).deletion["status"], "choose")
        selected = self.turn("Delete COMS 4995 HW3")
        self.assertEqual(self.turn("Delete it", selected.deletion).deletion["status"], "deleted")
        self.assertEqual({task["source_id"] for task in list_tasks(self.database)}, {"b", "c"})

    def test_unknown_qualifiers_and_names_never_become_bulk_delete(self):
        self.plan()
        for text in ("delete all important tasks", "delete all unknown plans", "delete unknown event tomorrow",
                     "delete all tasks for MATH 9999", "delete nonexistent study tomorrow",
                     "delete all study tomorrow at 25:00", "delete all tasks on 2026-99-99"):
            with self.subTest(text=text):
                turn = self.turn(text)
                self.assertEqual(turn.deletion["status"], "missing")
        self.assertEqual(len(list_tasks(self.database)), 3)

    def test_task_question_drops_pending_deletion(self):
        turn = self.turn("delete HW3")
        later = run_turn("When is COMS 4995 HW3 due?", self.database, pending_deletion=turn.deletion, model=None)
        self.assertIsNone(later.deletion)
        self.assertEqual(len(list_tasks(self.database)), 3)

    def test_mail_is_never_deleted_and_retracted_request_does_not_write(self):
        self.assertEqual(self.turn("Delete all emails").deletion["status"], "unsupported")
        turn = run_turn("delete COMS4995 HW3, actually never mind", self.database, model=None)
        self.assertIsNone(turn.deletion)
        self.assertEqual(len(list_tasks(self.database)), 3)

    def test_frontend_confirmation_and_needs_details_are_refreshed(self):
        with patch.dict(os.environ, {"STUDENT_SECRETARY_DB": str(self.database)}), \
                patch("secretary.agent.secretary_agent.chat_model", return_value=no_model()):
            app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py"), default_timeout=30).run()
            app.chat_input[0].set_value("delete all tasks in Needs details").run()
            self.assertFalse(app.exception)
            app.button(key="chat-delete-yes").click().run()
            self.assertFalse(app.exception)
            self.assertNotIn("c", {t["source_id"] for t in list_tasks(self.database)})
            self.assertIn("Needs details (0)", [tab.label for tab in app.tabs])

    def test_switching_to_estimate_edit_clears_the_pending_deletion(self):
        with patch.dict(os.environ, {"STUDENT_SECRETARY_DB": str(self.database)}):
            app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py"), default_timeout=30).run()
            app.chat_input[0].set_value("Delete COMS 4995 HW3").run()
            self.assertIsNotNone(app.session_state["pending_deletion"])
            app.chat_input[0].set_value("Add 30 minutes to HW3").run()
            self.assertFalse(app.exception)
            self.assertIsNone(app.session_state["pending_deletion"])
            self.assertIsNotNone(app.session_state["pending_duration"])
            app.chat_input[0].set_value("COMS 4995").run()
            self.assertFalse(app.exception)
            rows = {task["source_id"]: task for task in list_tasks(self.database)}
            self.assertEqual(rows["a"]["estimate_minutes"], 90)
            self.assertIsNone(rows["b"]["estimate_minutes"])

    def test_frontend_text_confirmation_clears_calendar_without_extra_submit(self):
        self.plan()
        with patch.dict(os.environ, {"STUDENT_SECRETARY_DB": str(self.database)}):
            app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py"), default_timeout=30).run()
            app.chat_input[0].set_value("delete all plans").run()
            app.chat_input[0].set_value("confirm").run()
            self.assertFalse(app.exception)
            self.assertFalse(confirmed_plans(self.database))
            self.assertNotIn("chat-delete-yes", [b.key for b in app.button])


if __name__ == "__main__":
    unittest.main()
