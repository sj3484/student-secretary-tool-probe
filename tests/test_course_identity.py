"""A task is its course and its title: the same HW3 of two courses is two tasks, and an unknown course is
asked about, never guessed. Today is pinned to Friday 2026-12-04 by tests/__init__.py."""

import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from secretary.agent.guardrails import render_lookup
from secretary.agent.secretary_agent import course_answer, run_turn
from secretary.agent.tools import Workflow
from secretary.processing.courses import chat_course, display_title, identity, split_course, task_course
from secretary.storage.task_store import import_records, list_tasks, open_tasks, set_task_course
from tests.helpers import scripted


def add(*names):
    return scripted([("extract_action_items", {"text": n, "source_id": "chat"}) for n in names],
                    [("upsert_task", {"candidate_id": f"c{i + 1}"}) for i in range(len(names))])


class CourseIdentityTest(unittest.TestCase):
    def setUp(self):
        self.database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"

    def saved(self):
        return sorted((display_title(t), t["due"]) for t in list_tasks(self.database))

    def say(self, message, *names, **pending):
        return run_turn(message, self.database, model=add(*names) if names else None, **pending)

    def test_the_course_is_read_from_the_title_or_the_message(self):
        self.assertEqual(split_course("COMS 4995 HW3"), ("COMS 4995", "HW3"))
        self.assertEqual(split_course("Algebra HW3"), ("Algebra", "HW3"))
        for title in ("Linear Algebra Problem Set", "Final Project 2", "Tonight's reading", "HW3"):
            with self.subTest(title=title):
                self.assertIsNone(split_course(title)[0])
        self.assertEqual(chat_course("HW3", "Add HW3 for Algebra due Dec 11"), ("Algebra", "HW3"))
        self.assertEqual(chat_course("HW3", "add hw3 for coms4995"), ("COMS 4995", "HW3"))
        self.assertEqual(chat_course("HW3", "add hw3 for algebra", ("Algebra",)), ("Algebra", "HW3"))
        self.assertEqual(chat_course("review", "Add review for Monday"), (None, "review"))
        self.assertEqual(chat_course("reading", "Add reading for Chapter 5"), (None, "reading"))
        self.assertEqual(identity({"title": "COMS 4995 HW3"}), identity({"title": "Homework 3", "course": "coms-4995"}))

    def test_the_same_homework_of_two_courses_is_two_tasks(self):
        self.say("Add HW3 for Algebra due Dec 11 and HW3 for Physics due Dec 11", "HW3", "HW3")
        self.assertEqual(self.saved(), [("Algebra · HW3", "2026-12-11"), ("Physics · HW3", "2026-12-11")])
        self.say("Add Algebra HW3 due Dec 11", "Algebra HW3")  # the same task again
        self.assertEqual(len(list_tasks(self.database)), 2)

    def test_the_same_course_and_title_is_one_task_whatever_the_date(self):
        self.say("Add HW3 for Algebra due Dec 11", "HW3")
        turn = self.say("Add Algebra homework 3 due Dec 12", "Algebra homework 3")
        self.assertEqual(turn.outcomes[0]["status"], "exists_with_other_date")
        self.assertEqual(self.saved(), [("Algebra · HW3", "2026-12-11")])

    def test_an_unknown_course_is_asked_about(self):
        self.say("Add HW3 for Algebra due Dec 11 and HW3 for Physics due Dec 12", "HW3", "HW3")
        turn = self.say("Add HW3 due Dec 11", "HW3")
        self.assertEqual(turn.outcomes[0]["status"], "needs_course")
        self.assertTrue(turn.text.startswith("Which course is HW3 for? Saved: Algebra · HW3 (due 2026-12-11), "
                                             "Physics · HW3 (due 2026-12-12)."))
        self.assertEqual(turn.clarify["kind"], "course")
        self.assertEqual(len(list_tasks(self.database)), 2)  # nothing saved before the answer

        same = self.say("Algebra", pending_course=turn.clarify)
        self.assertEqual(same.outcomes[0]["status"], "already_exists")
        self.assertEqual(len(list_tasks(self.database)), 2)

        new = self.say("Chemistry", pending_course=turn.clarify)
        self.assertTrue(new.text.startswith("Added: Chemistry · HW3, due 2026-12-11."), new.text)
        self.assertIn(("Chemistry · HW3", "2026-12-11"), self.saved())

    def test_a_course_given_later_is_asked_about_and_then_saved_on_the_task(self):
        self.say("Add HW3 due Dec 11", "HW3")
        turn = self.say("Add HW3 for COMS 4995 due Dec 11", "HW3")
        self.assertEqual(turn.text, "Is HW3 for COMS 4995 the saved HW3 (due 2026-12-11), which has no course? "
                                    "Reply yes, or new if it is a different task.")
        answer = self.say("yes", pending_course=turn.clarify)
        self.assertEqual(answer.outcomes[0]["status"], "already_exists")
        self.assertEqual(self.saved(), [("COMS 4995 · HW3", "2026-12-11")])

    def test_an_unassigned_match_does_not_hide_a_course_match(self):
        import_records(self.database, [
            {"source_id": "gmail:general", "source_subject": "Homework 3 is posted",
             "excerpt": "Homework 3 is due Dec 10.", "title": "Homework 3", "due": "2026-12-10"},
            {"source_id": "gmail:algebra", "source_subject": "[Linear Algebra] HW 3",
             "excerpt": "HW 3 is due Dec 10.", "title": "Linear Algebra HW 3", "due": "2026-12-10"},
        ])
        turn = self.say("add a homework 3 on dec 10", "homework 3")
        self.assertEqual(turn.outcomes[0]["status"], "needs_course")
        self.assertIn("Which course is Homework 3 for?", turn.text)
        self.assertIn("Linear Algebra HW 3", turn.text)
        self.assertIn("no course", turn.text)
        self.assertEqual(len(self.saved()), 2)

        for reply, option in (("no course", "Homework 3"), ("Linear Algebra", "Linear Algebra HW 3")):
            with self.subTest(reply=reply):
                answer = self.say(reply, pending_course=turn.clarify)
                self.assertEqual(answer.text, f"Already saved: {option}, due 2026-12-10.")
                self.assertEqual(len(self.saved()), 2)

    def test_replies_name_the_course_and_a_date_answer_keeps_it(self):
        self.assertTrue(self.say("Add Algebra HW3 due Dec 11", "Algebra HW3").text.startswith("Added: Algebra HW3, due 2026-12-11."))
        self.say("Add HW3 for Physics due Dec 12", "HW3")  # a second HW3, so a lost course would be asked about
        asked = self.say("Add HW4 for Physics", "HW4")
        self.assertEqual(asked.clarify, {"kind": "due_date", "title": "HW4 for Physics"})
        answer = self.say("Dec 14", pending_title=asked.clarify["title"])
        self.assertTrue(answer.text.startswith("Updated: Physics · HW4, due 2026-12-14."), answer.text)
        self.assertEqual(self.saved(), [("Algebra HW3", "2026-12-11"), ("Physics · HW3", "2026-12-12"),
                                        ("Physics · HW4", "2026-12-14")])

    def test_answers_to_which_course(self):
        question = {"title": "HW3", "course": None, "due": None, "choices": [
            {"task_id": "a", "title": "Algebra · HW3", "course": "Algebra", "due": None},
            {"task_id": "p", "title": "Physics · HW3", "course": "Physics", "due": None}]}
        cases = {"algebra": ("a", "Algebra"), "for Physics": ("p", "Physics"), "new": ("new", None),
                 "no, it is Chemistry": ("new", "Chemistry"), "Chemistry class": ("new", "Chemistry"),
                 "yes": (None, None), "tomorrow": (None, None), "what?": (None, None)}
        for message, answer in cases.items():
            with self.subTest(message=message):
                self.assertEqual(course_answer(message, question), answer)

    def test_an_unclear_answer_asks_again_and_never_mind_adds_nothing(self):
        self.say("Add HW3 for Algebra due Dec 11", "HW3")
        turn = self.say("Add HW3 due Dec 11", "HW3")
        again = self.say("hmm what?", pending_course=turn.clarify)
        self.assertTrue(again.text.startswith("Which course is HW3 for?"))
        self.assertEqual(again.clarify, turn.clarify)
        self.assertEqual(self.say("never mind", pending_course=turn.clarify).text, "OK, I didn't add anything.")
        self.assertEqual(len(list_tasks(self.database)), 1)

    def test_a_title_without_a_number_repeats_on_other_dates(self):
        self.say("Add reading for Databases due Dec 9", "reading")
        self.say("Add reading for Databases due Dec 16", "reading")
        self.say("Add reading for Databases due Dec 16", "reading")
        self.assertEqual(self.saved(), [("Databases · Reading", "2026-12-09"), ("Databases · Reading", "2026-12-16")])

    def test_tasks_without_a_course_still_merge_as_before(self):
        for message, text in (("Add homework 3 due Dec 11", "homework 3"), ("Add HW3 due Dec 11", "HW3")):
            turn = self.say(message, text)
        self.assertEqual(turn.outcomes[0]["status"], "already_exists")
        self.assertEqual(len(list_tasks(self.database)), 1)

    def test_a_question_about_a_name_two_courses_share_lists_both(self):
        self.say("Add HW3 for Algebra due Dec 11 and HW3 for Physics due Dec 12", "HW3", "HW3")
        workflow = Workflow(self.database, "When is HW3 due?")
        result = workflow.retrieve_context(task_id="HW3")
        self.assertEqual(result["status"], "ambiguous_task")
        self.assertEqual(render_lookup(workflow.lookup, "When is HW3 due?"),
                         "Several saved tasks are named HW3:\n- Algebra · HW3 · 2026-12-11\n- Physics · HW3 · 2026-12-12\n\n"
                         "Which course do you mean? Ask again with the course, for example “When is Algebra HW3 due?”")
        one = Workflow(self.database, "When is Algebra HW3 due?").retrieve_context(task_id="Algebra HW3")
        self.assertEqual((one["task"]["title"], one["task"]["due"]), ("Algebra · HW3", "2026-12-11"))

    def test_an_email_task_takes_its_course_from_the_subject_until_the_student_sets_one(self):
        import_records(self.database, [{"source_id": "m1", "source_subject": "[Databases] Reading posted",
                                        "excerpt": "Reading 4 is due Dec 9.", "title": "Reading 4", "due": "2026-12-09"}])
        task = list_tasks(self.database)[0]
        self.assertEqual((task["course"], task_course(task), display_title(task)), (None, "Databases", "Databases · Reading 4"))
        self.assertTrue(set_task_course(self.database, task, "COMS 4111"))
        self.assertEqual(display_title(list_tasks(self.database)[0]), "COMS 4111 · Reading 4")
        self.assertTrue(set_task_course(self.database, list_tasks(self.database)[0], ""))  # cleared: no course
        self.assertIsNone(task_course(list_tasks(self.database)[0]))

    def test_an_older_database_gains_the_column_without_changes_to_its_rows(self):
        connection = sqlite3.connect(self.database)
        connection.execute("CREATE TABLE tasks (source_id TEXT PRIMARY KEY, source_subject TEXT NOT NULL, "
                           "excerpt TEXT NOT NULL, title TEXT NOT NULL, due TEXT)")
        connection.execute("INSERT INTO tasks VALUES ('manual:2026-12-11:algebra hw3', 'Manual entry', 'Added in chat.', "
                           "'Algebra HW3', '2026-12-11')")
        connection.commit()
        connection.close()
        open_tasks(self.database).close()
        task = list_tasks(self.database)[0]
        self.assertEqual((task["source_id"], task["title"], task["course"]),
                         ("manual:2026-12-11:algebra hw3", "Algebra HW3", None))
        self.assertEqual(task_course(task), "Algebra")  # read from the title, not written to the row


if __name__ == "__main__":
    unittest.main()
