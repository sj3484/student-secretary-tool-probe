"""Replies answer only what was asked, review notes stay tidy, and long plan details stay collapsed."""
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from secretary.agent.guardrails import render_lookup
from secretary.agent.planner import describe_plan, make_plan, overlap_notice
from secretary.agent.secretary_agent import run_turn
from secretary.processing.dedupe import add_note, split_notes
from secretary.storage.task_store import (
    import_records, list_tasks, normalize_task_reviews, open_tasks, resolve_plan,
)
from tests.helpers import scripted


class ConciseDemoTest(unittest.TestCase):
    def setUp(self):
        self.database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"

    def seed(self):
        import_records(self.database, [
            {"source_id": "ai", "source_subject": "[AI] HW3", "course": "AI", "excerpt": "HW3 is due Dec 9.",
             "title": "HW3", "due": "2026-12-09"},
            {"source_id": "coms", "source_subject": "[COMS 4995] HW3", "course": "COMS 4995", "excerpt": "Homework 3 is due Dec 10.",
             "title": "Homework 3", "due": "2026-12-10"},
            {"source_id": "other", "source_subject": "Other", "excerpt": "Lab 6 is due Dec 11.",
             "title": "Lab 6", "due": "2026-12-11"},
        ])

    def ask(self, question):
        return run_turn(question, self.database,
                        model=scripted([("retrieve_context", {})], text="Here are all tasks."),
                        extract_model=None, screen_model=None)

    def test_broad_tool_call_still_answers_only_hw3_matches(self):
        self.seed()
        turn = self.ask("what's the deadline of hw3")
        self.assertIn("AI", turn.text)
        self.assertIn("COMS 4995", turn.text)
        self.assertIn("2026-12-09", turn.text)
        self.assertIn("2026-12-10", turn.text)
        self.assertNotIn("Lab 6", turn.text)
        self.assertNotIn("Open tasks from your saved list", turn.text)
        self.assertEqual(len(turn.workflow.lookup["dated"]), 2)

    def test_course_specific_deadline_is_one_line_without_related_tasks(self):
        self.seed()
        turn = self.ask("When is COMS4995 HW3 due?")
        self.assertEqual(turn.text, "COMS 4995 · Homework 3 · Due 2026-12-10")

    def test_missing_numbered_task_does_not_dump_the_task_list(self):
        self.seed()
        turn = self.ask("What's the deadline of HW99?")
        self.assertIn("No saved task matches", turn.text)
        self.assertNotIn("Lab 6", turn.text)

    def test_same_course_but_different_dates_are_not_arbitrarily_chosen(self):
        self.seed()
        import_records(self.database, [{"source_id": "coms2", "source_subject": "[COMS 4995] HW3", "course": "COMS 4995",
            "excerpt": "HW3 is due Dec 14.", "title": "HW3", "due": "2026-12-14"}])
        answer = self.ask("When is COMS 4995 HW3 due?").text
        self.assertIn("2026-12-10", answer)
        self.assertIn("2026-12-14", answer)
        self.assertNotIn("AI", answer)

    def test_full_list_is_still_returned_when_requested(self):
        self.seed()
        self.assertIn("Lab 6", self.ask("List all my tasks").text)

    def test_task_named_in_plan_does_not_replace_the_planning_context(self):
        self.seed()
        turn = run_turn("Plan two hours tomorrow for HW3", self.database, model=scripted(
            [("retrieve_context", {})], [("build_plan", {"horizon": "tomorrow"})]), extract_model=None)
        self.assertEqual(turn.plan["status"], "draft")
        self.assertTrue(turn.workflow.planning_context_read)

    def test_legacy_warning_fragments_are_cleaned_without_losing_valid_notes(self):
        self.seed()
        note = "Possible duplicate: AI HW3; confirm the course and task"
        review = ("confirm the course and task; " * 20 + "Relative date: check the source; " + note)
        with open_tasks(self.database) as connection:
            connection.execute("UPDATE tasks SET review = ? WHERE source_id = 'coms'", (review,))
        before = [(t["source_id"], t["due"], t["completed"]) for t in list_tasks(self.database)]
        self.assertEqual(normalize_task_reviews(self.database), 1)
        task = next(t for t in list_tasks(self.database) if t["source_id"] == "coms")
        self.assertEqual(task["review"].count("confirm the course and task"), 1)
        self.assertIn("Relative date: check the source", task["review"])
        self.assertEqual(normalize_task_reviews(self.database), 0)
        self.assertEqual(before, [(t["source_id"], t["due"], t["completed"]) for t in list_tasks(self.database)])

    def test_replacing_duplicate_warning_never_accumulates_suffixes(self):
        note = "Possible duplicate: AI HW3; confirm the course and task"
        task = {"review": note}
        for _ in range(20):
            kept = [n for n in split_notes(task["review"]) if not n.startswith("Possible duplicate")]
            task = add_note({"review": "; ".join(kept)}, note)
        self.assertEqual(task["review"], note)

    def test_draft_with_many_conflicts_has_a_short_reply_and_keeps_details(self):
        result = {"status": "draft", "day": "2026-12-08", "days": ["2026-12-08"], "start": "14:00",
                  "blocks": [{"title": "Quiz"}], "conflicts": [
                      {"title": f"Unscheduled {i}", "reason": "Insufficient time in this session"} for i in range(40)]}
        reply = describe_plan(result)
        self.assertLess(len(reply), 250)
        self.assertNotIn("Unscheduled 39", reply)
        self.assertEqual(len(result["conflicts"]), 40)

    def test_short_reply_keeps_replacement_warning_and_decision_boundary(self):
        self.seed()
        first = make_plan(self.database, "week", 60, "10:00")
        resolve_plan(self.database, first["plan_id"], approve=True)
        draft = make_plan(self.database, "tomorrow", 30, "10:00")
        self.assertIn("only if approved", describe_plan(draft))
        self.assertIn(f"Plan #{first['plan_id']}", overlap_notice(draft["overlaps"]))
        self.assertIn("nothing changes", overlap_notice(draft["overlaps"]))

    def test_plan_details_are_collapsed_and_preferences_remain_available(self):
        self.seed()
        first = make_plan(self.database, "tomorrow", 30, "10:00")
        resolve_plan(self.database, first["plan_id"], approve=True)
        make_plan(self.database, "tomorrow", 30, "11:00")
        with patch.dict(os.environ, {"STUDENT_SECRETARY_DB": str(self.database)}):
            app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py"), default_timeout=30).run()
            self.assertFalse(app.exception)
            details = next(e for e in app.expander if e.label.startswith("Not scheduled ("))
            self.assertFalse(details.proto.expanded)
            self.assertTrue(any(e.label == "Study preferences" for e in app.expander))
            self.assertIn("**Current schedule**", [m.value for m in app.markdown])

    def test_a_short_deadline_answer_keeps_a_review_indicator(self):
        self.seed()
        with open_tasks(self.database) as connection:
            connection.execute("UPDATE tasks SET review = 'Relative date: check the source' WHERE source_id = 'ai'")
        answer = self.ask("When is AI HW3 due?").text
        self.assertIn("2026-12-09", answer)
        self.assertIn("Check in Tasks", answer)
        self.assertEqual(len(answer.splitlines()), 1)
