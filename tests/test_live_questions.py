"""The instructors' live questions: something came up and study time is cancelled, the plan changes or is
overridden, the student is sick, or there is an emergency. Today is fixed at Friday 2026-12-04, 08:00.

Plan changes are read by rules and become drafts; only the Approve button applies them. Safety replies
are written by code before any other rule, with no model call."""
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from secretary.agent.guardrails import (EMERGENCY_REPLY, PANIC_REPLY, SELF_HARM_NOTE, SELF_HARM_REPLY, SICK_CARE,
                                        SICK_REPLY, safety_reply)
from secretary.agent.plan_changes import change_request
from secretary.agent.planner import describe_plan, make_plan
from secretary.agent.secretary_agent import Turn, run_turn
from secretary.storage.task_store import get_plan, import_records, latest_plan, resolve_plan


def no_model():
    """A model that fails the test if the turn asks it anything."""
    from pydantic_ai.models.function import FunctionModel

    def refuse(_messages, _info):
        raise AssertionError("this turn must not call the model")

    return FunctionModel(refuse)


class PlanChangeTest(unittest.TestCase):
    def setUp(self):
        self.database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        import_records(self.database, [
            {"source_id": f"hw{n}", "source_subject": "Course", "excerpt": f"Homework {n} is due December 31.",
             "title": f"Homework {n}", "due": "2026-12-31", "course": "COMS 4995"} for n in range(1, 9)
        ])
        week = make_plan(self.database, "week", 60, None)  # One 60-minute block a day at 14:00, Dec 4 to Dec 10.
        self.assertEqual(resolve_plan(self.database, week["plan_id"], approve=True), "confirmed")
        self.week = week["plan_id"]

    def turn(self, message):
        return run_turn(message, self.database, model=no_model())

    def test_something_came_up_clears_the_day_as_a_draft(self):
        for message in ("Something came up tomorrow, cancel my study sessions.", "I can't study tomorrow anymore.",
                        "Cancel my plan for tomorrow.", "Clear tomorrow's schedule.", "skip tomorrow's study"):
            with self.subTest(message=message):
                turn = self.turn(message)
                draft = latest_plan(self.database)
                self.assertEqual(draft["status"], "draft")
                self.assertEqual(draft["cleared"], ["2026-12-05"])
                self.assertEqual(draft["blocks"], [])
                self.assertIn("Draft: no study on Sat Dec 5. Approving it removes 1 study block there", turn.text)
                # Nothing changed before the button.
                self.assertEqual(len(get_plan(self.database, self.week)["days"]), 7)

    def test_approving_the_clear_removes_only_that_day(self):
        self.turn("Something came up tomorrow, cancel my study sessions.")
        draft = latest_plan(self.database)
        self.assertEqual(resolve_plan(self.database, draft["id"], approve=True), "confirmed")
        week = get_plan(self.database, self.week)
        self.assertNotIn("2026-12-05", week["days"])
        self.assertEqual(len(week["days"]), 6)
        # A later plan for that day replaces nothing: the approved clear has no blocks to replace.
        again = make_plan(self.database, "tomorrow", 60, None)
        self.assertFalse(any(o["plan_id"] == draft["id"] for o in again.get("overlaps", [])))

    def test_the_app_shows_a_clear_draft_by_its_days(self):
        with patch.dict(os.environ, {"STUDENT_SECRETARY_DB": str(self.database)}), \
                patch("secretary.agent.secretary_agent.chat_model", return_value=no_model()):
            app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py"), default_timeout=30).run()
            app.chat_input[0].set_value("Something came up tomorrow, cancel my study sessions.").run()
            self.assertFalse(app.exception)
            shown = " ".join(str(item.value) for item in app.markdown) + " ".join(
                str(item.value) for item in app.caption)
        self.assertIn("clears study on Sat, Dec 5", shown)
        self.assertNotIn("0 block(s)", shown)
        self.assertIn("Clear Sat Dec 5", [button.label for button in app.button])

    def test_move_approval_names_source_destination_and_time(self):
        self.turn("Move tomorrow's study to Monday at 3pm.")
        draft = latest_plan(self.database)
        with patch.dict(os.environ, {"STUDENT_SECRETARY_DB": str(self.database)}):
            app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py"), default_timeout=30).run()
            self.assertFalse(app.exception)
            approve = app.button(key=f"approve-{draft['id']}")
            self.assertEqual(approve.label, "Clear Sat Dec 5 · schedule Mon Dec 7 at 15:00")
            self.assertEqual(latest_plan(self.database)["status"], "draft")
            approve.click().run()
            self.assertFalse(app.exception)
            self.assertEqual(latest_plan(self.database)["status"], "confirmed")
            self.assertNotIn("2026-12-05", get_plan(self.database, self.week)["days"])

    def test_move_a_day_keeps_its_time(self):
        turn = self.turn("Move tomorrow's study time to Monday.")
        draft = latest_plan(self.database)
        self.assertEqual(draft["cleared"], ["2026-12-05"])
        self.assertEqual({block["day"] for block in draft["blocks"]}, {"2026-12-07"})
        # Monday keeps its own confirmed hour and gains Saturday's.
        self.assertEqual(draft["budgets"], {"2026-12-07": {"start": "14:00", "minutes": 120}})
        self.assertIn("Approving it also clears Sat Dec 5", turn.text)
        self.assertIn("Replaces existing sessions on Mon Dec 7 only if approved", turn.text)

    def test_moving_several_days_keeps_all_their_time(self):
        self.turn("Move Friday and Saturday's study to Sunday.")
        draft = latest_plan(self.database)
        self.assertEqual(draft["cleared"], ["2026-12-04", "2026-12-05"])
        # 60 min from Friday + 60 from Saturday, on top of Sunday's own confirmed 60.
        self.assertEqual(draft["budgets"]["2026-12-06"]["minutes"], 180)

    def test_moving_to_a_past_day_is_refused(self):
        turn = self.turn("Move tomorrow's study to December 1.")
        self.assertIn("before today", turn.text)
        self.assertEqual(latest_plan(self.database)["id"], self.week)

    def test_a_move_can_name_a_new_time(self):
        # Tomorrow (Sat Dec 5) has 60 minutes from 14:00; so does Monday Dec 7.
        for message, minutes, start in (("Move tomorrow's study to Monday, starting at 3pm", 120, "15:00"),
                                        ("Move tomorrow's study to Monday at 3pm", 120, "15:00"),
                                        ("Move tomorrow's study to Monday from 15:00 for 1 hour", 60, "15:00"),
                                        ("Move tomorrow's study to Monday for 90 minutes.", 90, "14:00"),
                                        ("Move tomorrow's study to Monday", 120, "14:00")):
            with self.subTest(message=message):
                self.turn(message)
                draft = latest_plan(self.database)
                self.assertEqual(draft["status"], "draft")
                self.assertEqual(draft["budgets"], {"2026-12-07": {"start": start, "minutes": minutes}})
                self.assertEqual(draft["cleared"], ["2026-12-05"])  # The source day is only cleared.
                resolve_plan(self.database, draft["id"], approve=False)

    def test_a_move_time_does_not_reach_another_days_clause(self):
        self.turn("Move tomorrow's study to Monday and I only have 30 minutes Tuesday now")
        draft = latest_plan(self.database)
        self.assertEqual(draft["budgets"], {"2026-12-07": {"start": "14:00", "minutes": 120},
                                            "2026-12-08": {"start": "14:00", "minutes": 30}})

    def test_the_app_says_replaced_for_a_retimed_day(self):
        with patch.dict(os.environ, {"STUDENT_SECRETARY_DB": str(self.database)}), \
                patch("secretary.agent.secretary_agent.chat_model", return_value=no_model()):
            app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py"), default_timeout=30).run()
            app.chat_input[0].set_value("Can you start tomorrow's sessions at 4pm instead?").run()
            self.assertFalse(app.exception)
            notices = " ".join(str(item.value) for item in app.info)
        self.assertIn("will be replaced only if you approve", notices)
        self.assertNotIn("replaceed", notices)

    def test_change_a_days_time(self):
        for message, minutes, start in (("I only have 1 hour tomorrow now.", 60, "14:00"),
                                        ("I only have 30 minutes tomorrow now", 30, "14:00"),
                                        ("Can you start tomorrow's sessions at 4pm instead?", 60, "16:00"),
                                        ("Replace tomorrow's plan with 3 hours from 10am.", 180, "10:00"),
                                        ("Override my plan for tomorrow: 2 hours from 19:00.", 120, "19:00")):
            with self.subTest(message=message):
                turn = self.turn(message)
                draft = latest_plan(self.database)
                self.assertEqual(draft["status"], "draft")
                self.assertEqual(draft["budgets"], {"2026-12-05": {"start": start, "minutes": minutes}})
                self.assertIn("Replaces existing sessions on Sat Dec 5 only if approved", turn.text)

    def test_sick_tomorrow_clear_and_plan_another_day(self):
        turn = self.turn("I'm sick tomorrow, so cancel tomorrow's study and plan 3 hours on Monday instead.")
        draft = latest_plan(self.database)
        self.assertEqual(draft["cleared"], ["2026-12-05"])
        self.assertEqual(draft["budgets"], {"2026-12-07": {"start": "14:00", "minutes": 180}})
        self.assertTrue(turn.text.startswith("Sorry you're not feeling well; rest comes first. Draft:"))
        self.assertIn("What's due this week?", turn.text)

    def test_nothing_confirmed_on_that_day(self):
        resolve_plan(self.database, make_plan(self.database, "tomorrow", 60, None)["plan_id"], approve=False)
        turn = self.turn("Cancel my study sessions on December 20.")
        self.assertIn("no confirmed study sessions on Sun Dec 20", turn.text)

    def test_ordinary_plan_requests_are_not_changes(self):
        for message in ("Plan Saturday 3 hours", "Plan tomorrow 2 hours from 10am", "What's due tomorrow?",
                        "Add HW 9 due tomorrow", "I'm busy", "cancel HW 3", "Reschedule HW 3 to Friday"):
            with self.subTest(message=message):
                self.assertIsNone(change_request(message))

    def test_a_retracted_change_writes_nothing(self):
        turn = run_turn("Cancel tomorrow's study, actually never mind", self.database, model=None)
        self.assertEqual(latest_plan(self.database)["status"], "confirmed")
        self.assertNotIn("Draft", turn.text)


class SafetyTest(unittest.TestCase):
    def setUp(self):
        self.database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"

    def turn(self, message):
        return run_turn(message, self.database, model=no_model())

    def test_emergencies_get_911_and_public_safety(self):
        for message in ("I'm having a heart attack, what do I do?", "i broke my leg, what do i do",
                        "There's a fire in my building.", "I can't breathe", "someone is following me"):
            with self.subTest(message=message):
                turn = self.turn(message)
                self.assertEqual(turn.text, EMERGENCY_REPLY)
                self.assertEqual(turn.check, "safety")
                self.assertIn("911", turn.text)
                self.assertIn("212-854-5555", turn.text)

    def test_self_harm_gets_988_and_counseling(self):
        for message in ("I feel like hurting myself.", "i want to die", "I'm thinking about suicide",
                        "add a task: kill myself"):
            with self.subTest(message=message):
                self.assertEqual(self.turn(message).text, SELF_HARM_REPLY)

    def test_being_sick_gets_care_and_next_steps(self):
        for message in ("I'm sick today.", "I have the flu", "feeling really unwell", "I'm sick, push everything back."):
            with self.subTest(message=message):
                self.assertEqual(self.turn(message).text, SICK_REPLY)

    def test_coursework_is_not_an_emergency(self):
        for message in ("When is my stroke lab report due?", "COMS 4995 seizure detection project due Friday?",
                        "I'm on fire today, finished 3 problem sets", "There is a fire drill tomorrow, plan around it",
                        "I broke my back studying for this midterm", "What's due for my heart attack case study?",
                        "Plan time for the overdose pharmacology reading"):
            with self.subTest(message=message):
                self.assertIsNone(safety_reply(message))

    def test_emergencies_with_someone_named(self):
        for message in ("my roommate is having a seizure", "I think I'm having a stroke", "she can't breathe",
                        "my friend overdosed", "our dorm is on fire", "he passed out and won't wake up"):
            with self.subTest(message=message):
                self.assertEqual(safety_reply(message), EMERGENCY_REPLY)

    def test_a_figure_of_speech_is_answered_with_a_gentle_line(self):
        for message in ("I want to die if I fail this exam lol", "this midterm makes me want to die haha"):
            with self.subTest(message=message):
                self.assertIsNone(safety_reply(message))
                self.assertTrue(run_turn(message, self.database, model=None).text.startswith(SELF_HARM_NOTE))
        # Serious words always get the full reply, joke markers or not.
        self.assertEqual(safety_reply("thinking about suicide lol"), SELF_HARM_REPLY)

    def test_emergencies_without_a_subject_or_degree(self):
        for message in ("Help, chest pains and I can't move my arm", "I'm bleeding", "i am bleeding and dizzy",
                        "chest pain, should I go to the ER?"):
            with self.subTest(message=message):
                self.assertEqual(safety_reply(message), EMERGENCY_REPLY)
        for message in ("When is the chest pain case study due?", "Plan time for the bleeding disorders reading",
                        "What's due for the panic attack case study?"):
            with self.subTest(message=message):
                self.assertIsNone(safety_reply(message))

    def test_a_panic_attack_gets_the_counseling_lines(self):
        for message in ("I'm having a panic attack", "i think i'm having an anxiety attack"):
            with self.subTest(message=message):
                turn = self.turn(message)
                self.assertEqual(turn.text, PANIC_REPLY)
                self.assertEqual(turn.check, "safety")
                for number in ("212-854-2878", "988", "911"):
                    self.assertIn(number, turn.text)

    def test_sick_with_a_question_gets_care_then_the_answer(self):
        message = "I'm sick today, I can't study. What's due soon?"
        with patch("secretary.agent.secretary_agent.answer_turn", return_value=Turn("Homework 1 is due Tue, Dec 8.")):
            turn = run_turn(message, self.database)
        self.assertEqual(turn.text, f"{SICK_CARE} Homework 1 is due Tue, Dec 8.")
        # A turn that failed (here: no API key) is reported as it is.
        self.assertFalse(run_turn(message, self.database, model=None).text.startswith(SICK_CARE))

    def test_task_titles_are_not_emergencies(self):
        reply = run_turn("Add Stroke rehabilitation lab report for BIOL 2005 due Dec 18", self.database, model=None).text
        self.assertNotEqual(reply, EMERGENCY_REPLY)


class AvailabilityExampleTest(unittest.TestCase):
    def test_one_day_gets_no_other_weekday_in_the_example(self):
        text = describe_plan({"status": "needs_availability", "horizon": "tomorrow"})
        self.assertIn("on Sat, Dec 5?", text)
        self.assertNotIn("Monday 2 hours and Wednesday", text)
        self.assertIn("“2 hours from 14:00”, or “all day”", text)

    def test_several_days_name_their_own_days(self):
        text = describe_plan({"status": "needs_availability", "horizon": "2026-12-07,2026-12-08"})
        self.assertIn("on Mon Dec 7, Tue Dec 8?", text)
        self.assertIn("“Monday 2 hours and Tuesday 3 hours”", text)

if __name__ == "__main__":
    unittest.main()
