"""Every task needs a course number (COMS 4995) and a due date. Without either it waits under Needs details
until the student fills it in, from chat or from the Needs details page. The tests fix today at Friday 2026-12-04."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from secretary.agent.secretary_agent import run_turn
from secretary.processing.courses import course_number, email_course, missing_details, task_course
from secretary.storage.task_store import list_tasks
from tests.helpers import scripted


def add(*names):
    return scripted([("extract_action_items", {"text": n, "source_id": "chat"}) for n in names],
                    [("upsert_task", {"candidate_id": f"c{i + 1}"}) for i in range(len(names))])


class CourseNumberTest(unittest.TestCase):
    def test_only_a_department_code_and_number_count(self):
        self.assertEqual(course_number("COMS 4995"), "COMS 4995")
        self.assertEqual(course_number("coms4995"), "COMS 4995")
        self.assertEqual(course_number("STAT 4001"), "STAT 4001")
        for value in ("Algebra", "Databases", "Due 2026", "Dec 2026", "Fall 2026", "", None):
            with self.subTest(value=value):
                self.assertIsNone(course_number(value))

    def test_missing_details_name_what_is_left(self):
        self.assertEqual(missing_details({"title": "HW3", "course": "COMS 4995", "due": "2026-12-10"}), [])
        self.assertEqual(missing_details({"title": "HW3", "course": "Algebra", "due": "2026-12-10"}),
                         ["course number"])
        self.assertEqual(missing_details({"title": "HW3", "course": None, "due": None}),
                         ["course number", "due date"])

    def test_an_email_takes_the_subject_number_else_the_only_one_in_the_text(self):
        self.assertEqual(email_course("[COMS 4111] HW2 released", "Due Dec 10."), "COMS 4111")
        self.assertEqual(email_course("[Databases] Reading", "For COMS 4111, read chapter 3 by Dec 9."), "COMS 4111")
        self.assertIsNone(email_course("[Databases] Reading", "Read chapter 3, due 2026-12-09."))
        self.assertIsNone(email_course("Two classes", "COMS 4111 and STAT 4001 both have quizzes."))
        self.assertEqual(email_course("Two classes", "COMS 4111 and STAT 4001 both have quizzes.",
                                      "STAT 4001 quiz on Friday"), "STAT 4001")


class EmailTest(unittest.TestCase):
    def test_the_same_title_in_two_courses_is_not_a_possible_duplicate(self):
        from secretary.pipeline import save_merged
        from secretary.processing.email_parser import message_records
        database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        save_merged(database, message_records("m1", "[COMS 4995] HW3 released", "HW3 is due December 11."))
        save_merged(database, message_records("m2", "[PHYS 1401] HW3", "HW3 is due December 15."))
        tasks = list_tasks(database)
        self.assertEqual(sorted((task_course(t), t["due"]) for t in tasks),
                         [("COMS 4995", "2026-12-11"), ("PHYS 1401", "2026-12-15")])
        self.assertFalse(any("Possible duplicate" in (t["review"] or "") for t in tasks))


class ChatTest(unittest.TestCase):
    def setUp(self):
        self.database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"

    def tasks(self):
        return [(t["title"], t["course"], t["due"]) for t in list_tasks(self.database)]

    def test_a_task_with_a_course_number_and_date_is_complete(self):
        turn = run_turn("Add COMS 4995 HW3 due Dec 10", self.database, model=add("COMS 4995 HW3"))
        self.assertTrue(turn.text.startswith("Added: COMS 4995 HW3, due 2026-12-10."), turn.text)
        self.assertNotIn("Needs details", turn.text)
        self.assertIsNone(turn.clarify)

    def test_without_a_course_number_it_waits_and_the_number_is_asked(self):
        turn = run_turn("Add HW3 due Dec 10", self.database, model=add("HW3"))
        self.assertIn("Added: HW3, due 2026-12-10. It waits under Needs details until it has a course number.",
                      turn.text)
        self.assertIn("What is the course number for HW3?", turn.text)
        self.assertEqual(turn.clarify["kind"], "course")

        answer = run_turn("COMS 4995", self.database, pending_course=turn.clarify, model=None)
        self.assertEqual(answer.text, "Saved: COMS 4995 · HW3, due 2026-12-10.")
        self.assertIsNone(answer.clarify)
        self.assertEqual(self.tasks(), [("HW3", "COMS 4995", "2026-12-10")])
        self.assertEqual(missing_details(list_tasks(self.database)[0]), [])

    def test_a_subject_name_is_not_a_course_number(self):
        turn = run_turn("Add HW3 due Dec 10", self.database, model=add("HW3"))
        again = run_turn("Algebra", self.database, pending_course=turn.clarify, model=None)
        self.assertIn("A course number looks like COMS 4995.", again.text)
        self.assertEqual(again.clarify, turn.clarify)
        self.assertEqual(self.tasks(), [("HW3", None, "2026-12-10")])

    def test_later_leaves_it_under_needs_details(self):
        turn = run_turn("Add HW3 due Dec 10", self.database, model=add("HW3"))
        for reply in ("later", "never mind"):
            with self.subTest(reply=reply):
                answer = run_turn(reply, self.database, pending_course=turn.clarify, model=None)
                self.assertIn("stays under Needs details", answer.text)
                self.assertIsNone(answer.clarify)
        self.assertEqual(len(self.tasks()), 1)

    def test_after_the_date_the_course_number_is_asked(self):
        first = run_turn("Add an essay", self.database, model=add("essay"))
        self.assertEqual(first.clarify, {"kind": "due_date", "title": "Essay"})
        dated = run_turn("Dec 11", self.database, pending_title="Essay", model=None)
        self.assertTrue(dated.text.startswith("Updated: Essay, due 2026-12-11."), dated.text)
        self.assertIn("What is the course number for Essay?", dated.text)
        done = run_turn("ENGL 1010", self.database, pending_course=dated.clarify, model=None)
        self.assertEqual(done.text, "Saved: ENGL 1010 · Essay, due 2026-12-11.")

    def test_a_number_matching_a_saved_task_does_not_make_a_duplicate(self):
        run_turn("Add COMS 4995 HW3 due Dec 10", self.database, model=add("COMS 4995 HW3"))
        turn = run_turn("Add HW3 due Dec 12", self.database, model=add("HW3"))
        if turn.clarify and turn.clarify.get("task_id"):
            answer = run_turn("COMS 4995", self.database, pending_course=turn.clarify, model=None)
            self.assertIn("is already saved", answer.text)
        self.assertLessEqual(len([t for t in self.tasks() if t[1] == "COMS 4995"]), 1)


if __name__ == "__main__":
    unittest.main()
