"""Corner cases found by probing the 2026-12-07 fixes (P0 and P1). The tests fix today at Friday
2026-12-04, 08:00."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from secretary.agent.guardrails import final_request, retracted, unsupported_change
from secretary.agent.planner import day_budgets, horizon_days, make_plan, parse_availability, requested_horizon
from secretary.agent.secretary_agent import run_turn
from secretary.processing.email_parser import extract_tasks
from secretary.storage.task_store import import_records, list_tasks, set_task_completion
from tests.helpers import scripted


def add(*names):
    return scripted([("extract_action_items", {"text": n, "source_id": "chat"}) for n in names],
                    [("upsert_task", {"candidate_id": f"c{i + 1}"}) for i in range(len(names))])


def days(message):
    return [day.isoformat() for day in horizon_days(requested_horizon(message)) or []]


def titles(body):
    return [(task["title"], task["due"]) for task in extract_tasks("m", "Course", body)]


class ChatAddTest(unittest.TestCase):
    def setUp(self):
        self.database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"

    def saved(self):
        return [(task["title"], task["due"]) for task in list_tasks(self.database)]

    def test_a_corrected_date_is_the_one_saved(self):
        for message in ("Add HW due Dec 9, no wait, Dec 10", "Add HW due Dec 9 actually make it Dec 10",
                        "Add HW due Dec 9, sorry, I mean Dec 10", "Add HW due Dec 9, change it to the 10th"):
            with self.subTest(message=message):
                database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
                turn = run_turn(message, database, model=add("HW"))
                self.assertTrue(turn.text.startswith("Added: HW, due 2026-12-10."), turn.text)

    def test_corrections_read_only_a_trailing_correction(self):
        self.assertEqual(final_request("Add HW due Dec 9 and Quiz due Dec 11"), "Add HW due Dec 9 and Quiz due Dec 11")
        self.assertEqual(final_request("Add HW due Dec 9 and Quiz due Dec 11, wait, Dec 12"),
                         "Add HW due Dec 9 and Quiz due Dec 12")
        self.assertEqual(final_request("Plan tomorrow 2 hours, never mind, make it 3 hours"), "Plan tomorrow 3 hours")
        self.assertEqual(final_request("Add HW, due Dec 9"), "Add HW, due Dec 9")

    def test_a_new_request_after_never_mind_is_the_only_one(self):
        turn = run_turn("Add HW due Dec 9... never mind, add Quiz due Dec 10", self.database, model=add("HW", "Quiz"))
        self.assertEqual(self.saved(), [("Quiz", "2026-12-10")])
        self.assertTrue(turn.text.startswith("Added: Quiz, due 2026-12-10."), turn.text)
        self.assertNotIn("HW", turn.text)

    def test_short_take_backs_at_the_end(self):
        for message in ("Add HW due Dec 9. Wait, no.", "Add HW due Dec 9. Cancel.", "Add HW due Dec 9, no"):
            with self.subTest(message=message):
                self.assertTrue(retracted(message))
        self.assertFalse(retracted("Add the cancel culture essay due Dec 9"))

    def test_one_task_named_twice_with_two_dates_is_asked(self):
        turn = run_turn("Add HW due Dec 9 and HW due Dec 10", self.database, model=add("HW", "HW"))
        self.assertEqual(self.saved(), [("HW", None)])
        self.assertEqual(turn.clarify, {"kind": "due_date", "title": "HW"})

    def test_a_date_answer_may_carry_a_time(self):
        for answer, due in (("Dec 10 at 5pm", "2026-12-10"), ("the 10th", "2026-12-10"),
                            ("tomorrow by 11:59pm", "2026-12-05"), ("10 Dec", "2026-12-10")):
            with self.subTest(answer=answer):
                database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
                run_turn("Add an essay", database, model=add("essay"))
                turn = run_turn(answer, database, pending_title="Essay", model=None)
                self.assertEqual(turn.outcomes[0]["status"], "updated")
                self.assertEqual(list_tasks(database)[0]["due"], due)


class CancellationTest(unittest.TestCase):
    def test_not_cancelled_and_moved_are_not_cancellations(self):
        self.assertEqual(titles("The midterm is not cancelled. The midterm is on Dec 12."), [("Midterm", "2026-12-12")])
        self.assertEqual(titles("Quiz 2 was cancelled on Dec 10 and moved to Dec 12."), [("Quiz 2", "2026-12-12")])

    def test_a_cancelled_task_does_not_hide_the_one_still_due(self):
        self.assertEqual(titles("HW 4 has been canceled. HW 5 is still due Dec 10."), [("HW 5", "2026-12-10")])
        self.assertEqual(titles("Quiz 2 is cancelled, but HW 5 is still due Dec 10."), [("HW 5", "2026-12-10")])
        self.assertEqual(titles("Homework 5 is due Dec 12 but is now cancelled."), [])

    def test_more_ways_to_say_cancelled(self):
        from secretary.processing.email_parser import says_cancelled
        for sentence in ("Quiz 2 will not take place this week.", "You no longer need to submit HW 8.",
                         "HW 7 is no longer required."):
            with self.subTest(sentence=sentence):
                self.assertTrue(says_cancelled(sentence))
        self.assertFalse(says_cancelled("The midterm is not cancelled."))
        self.assertEqual(titles("You do not need to submit a cover page. HW 6 is due Dec 10."), [("HW 6", "2026-12-10")])

    def test_the_model_path_keeps_a_task_that_is_not_cancelled(self):
        from secretary.processing.email_parser import cancel_sentences, is_cancelled
        body = "The midterm is not cancelled; it is due Dec 12."
        self.assertFalse(is_cancelled("Midterm", body, cancel_sentences("Exam", body)))


class PlanTest(unittest.TestCase):
    def test_busy_days_are_left_out(self):
        self.assertEqual(days("Plan Wednesday 2 hours. I'm busy Thursday"), ["2026-12-09"])
        self.assertEqual(days("Plan this week, except Thursday"),
                         ["2026-12-04", "2026-12-05", "2026-12-06", "2026-12-07", "2026-12-08", "2026-12-09"])
        self.assertEqual(days("Plan Saturday, I am busy on Sunday morning though"), ["2026-12-05"])

    def test_several_dates_and_the_day_after(self):
        self.assertEqual(days("Plan Dec 25 and Dec 26 for 2 hours"), ["2026-12-25", "2026-12-26"])
        self.assertEqual(days("Plan the day after tomorrow"), ["2026-12-06"])
        self.assertEqual({d.isoformat(): v for d, v in day_budgets("Plan tomorrow 2 hours and the day after 3 hours").items()},
                         {"2026-12-05": (120, None), "2026-12-06": (180, None)})
        self.assertEqual(days("plan from 10.30 for 2 hours tomorrow"), ["2026-12-05"])  # 10.30 is a time

    def test_negative_time_is_refused(self):
        self.assertEqual(parse_availability("Plan -2 hours tomorrow")["available_minutes"], -120)
        database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        import_records(database, [{"source_id": "a", "source_subject": "C", "excerpt": "HW is due December 31.",
                                   "title": "HW", "due": "2026-12-31"}])
        result = make_plan(database, "tomorrow", -120, None)
        self.assertEqual(result["status"], "invalid_availability")
        self.assertIn("not an amount of study time", result["reason"])


class LookupAndRefusalTest(unittest.TestCase):
    def setUp(self):
        self.database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        import_records(self.database, [
            {"source_id": "a", "source_subject": "COMS 4995 C", "excerpt": "HW A is due December 9.", "title": "HW A", "due": "2026-12-09"},
            {"source_id": "c", "source_subject": "COMS 4995 C", "excerpt": "HW C is due December 20.", "title": "HW C", "due": "2026-12-20"},
        ])
        set_task_completion(self.database, "c", True)

    def ask(self, message):
        return run_turn(message, self.database, model=scripted([("retrieve_context", {"period": "all"})], text="ok")).text

    def test_nothing_due_tomorrow_is_said(self):
        self.assertTrue(self.ask("what's due tomorrow?").startswith("Nothing in your saved open tasks is due 2026-12-05."))

    def test_completed_counts_and_both_lists(self):
        self.assertTrue(self.ask("How many tasks have I completed?").startswith("You have completed 1 task:"))
        both = self.ask("list everything including completed")
        self.assertIn("HW A · 2026-12-09", both)
        self.assertIn("Completed:\n- COMS 4995 · HW C · 2026-12-20", both)

    def test_cancel_my_plan_is_not_sent_to_the_draft_buttons(self):
        reply = run_turn("cancel my plan", self.database, model=None).text
        self.assertTrue(reply.startswith("Which days should change?"))
        self.assertEqual(run_turn("reject the plan", self.database, model=None).text,
                         "Use the Approve or Reject button under the draft.")

    def test_more_changes_chat_cannot_make(self):
        for message, says in (("I finished HW 3", "mark tasks done"), ("HW 3 is done", "mark tasks done"),
                              ("cancel HW 3", "delete tasks"), ("drop HW 3", "delete tasks"),
                              ("set HW 3 due Dec 12", "change due dates"), ("Reschedule HW 3 to Friday", "change due dates"),
                              ("clear my tasks", "delete tasks"), ("I don't need to do HW 3 anymore", "delete tasks"),
                              ("cancel my plan", "Which days should change?"), ("Delete my study plan", "Which days should change?")):
            with self.subTest(message=message):
                self.assertIn(says, unsupported_change(message) or "")
        for message in ("cancel that", "what is done?", "Is HW 3 done?", "Show completed tasks",
                        "Reschedule my study block to Friday", "I have done nothing today", "Plan tomorrow 2 hours"):
            with self.subTest(message=message):
                self.assertIsNone(unsupported_change(message))


if __name__ == "__main__":
    unittest.main()
