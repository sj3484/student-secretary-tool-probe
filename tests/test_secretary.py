import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from secretary.agent.guardrails import email_sync_requested
from secretary.agent.secretary_agent import run_turn, sync_mailbox
from secretary.agent.tools import Mailbox
from secretary.pipeline import import_sample_inbox
from secretary.storage.task_store import list_tasks, recent_activity
from tests.helpers import scripted, sync_steps

SAMPLE_IDS = ["sample-algebra", "sample-homework", "sample-reading"]


class SecretaryTest(unittest.TestCase):
    def setUp(self):
        self.database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"

    def test_chat_accepts_up_to_1000_characters(self):
        too_long = "Plan my week. " + "x" * 987  # 1001 characters
        self.assertEqual(len(too_long), 1001)
        refused = run_turn(too_long, self.database, model=scripted(text="unused"))
        self.assertEqual(refused.text, "Enter a message of 1–1000 characters.")
        longest = "What is due this week? " + "x" * 977  # 1000 characters
        self.assertEqual(len(longest), 1000)
        model = scripted([("retrieve_context", {"period": "this_week"})], text="Nothing is due this week.")
        answered = run_turn(longest, self.database, model=model)
        self.assertNotIn("1–1000 characters", answered.text)
        self.assertTrue(answered.events)  # The agent ran and called a tool.

    def test_a_question_does_not_start_an_email_sync(self):
        # The model lists mail while answering a question; the app must not import anything.
        model = scripted(
            [("retrieve_context", {"period": "this_week"})],
            [("list_gmail_messages", {"query": "", "limit": 10})],
            text="Nothing is due this week.",
        )
        turn = run_turn("What is due this week?", self.database, mailbox=Mailbox("sample"), model=model,
                        extract_model=None)
        self.assertEqual(list_tasks(self.database), [])
        self.assertIsNone(turn.report)
        self.assertNotIn("tasks added", turn.text)
        refused = [e for e in turn.events if e["tool"] == "list_gmail_messages"]
        self.assertEqual(refused[0]["result"], "refused · the student did not ask to check email")

    def test_false_premise_question_does_not_read_mail(self):
        import_sample_inbox(self.database)
        before = list_tasks(self.database)
        model = scripted(
            [("retrieve_context", {"period": "all"})],
            [("list_gmail_messages", {"query": "chemistry quiz", "limit": 10})],
            text="No connected mailbox was found to verify the chemistry quiz date.",
        )
        turn = run_turn("My chemistry quiz is due 2026-12-11, right?", self.database, mailbox=Mailbox("sample"),
                        model=model, extract_model=None)
        self.assertEqual(list_tasks(self.database), before)
        self.assertTrue(turn.text.startswith("None of your saved open tasks is due on the date you gave"))

    def test_asking_to_check_email_in_chat_still_syncs(self):
        for message in (
            "Check my email for new deadlines.",
            "Sync my inbox",
            "Any new emails?",
            "Can you read my Gmail and save the deadlines?",
            "Would you mind checking my email?",
            "I'd like you to scan my inbox for assignments.",
        ):
            with self.subTest(message=message):
                database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
                turn = run_turn(message, database, mailbox=Mailbox("sample"),
                                model=scripted(*sync_steps(SAMPLE_IDS)), extract_model=None)
                self.assertEqual(len(list_tasks(database)), 3)
                self.assertIsNotNone(turn.report)

    def test_email_sync_intent_rejects_negations_how_to_questions_and_statements(self):
        refused = (
            "Don't check my email.",
            "Do not sync my inbox.",
            "No need to check my email.",
            "How do I check my email?",
            "Can you tell me how to sync Gmail?",
            "What happens if I import email?",
            "The app can read my Gmail.",
            "I checked my email already.",
            "I saw new emails this morning.",
            "There are no new emails.",
        )
        for message in refused:
            with self.subTest(message=message):
                self.assertFalse(email_sync_requested(message))

    def test_refused_email_intent_cannot_sync_even_if_the_model_calls_the_tool(self):
        for message in ("Don't check my email.", "How do I check my email?", "No need to check my email."):
            with self.subTest(message=message):
                database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
                turn = run_turn(
                    message,
                    database,
                    mailbox=Mailbox("sample"),
                    model=scripted([("list_gmail_messages", {"query": "", "limit": 10})]),
                    extract_model=None,
                )
                self.assertEqual(list_tasks(database), [])
                refused = [event for event in turn.events if event["tool"] == "list_gmail_messages"]
                self.assertEqual(refused[0]["result"], "refused · the student did not ask to check email")

    def test_import_is_repeatable_and_preserves_uncertain_dates(self):
        self.assertEqual(import_sample_inbox(self.database), 3)
        self.assertEqual(import_sample_inbox(self.database), 0)
        tasks = list_tasks(self.database)
        self.assertEqual(len(tasks), 3)
        homework = next(task for task in tasks if task["source_id"] == "sample-homework")
        self.assertIsNone(homework["due"])
        self.assertEqual(homework["excerpt"], "Homework 3 is due next week.")

    def test_sync_runs_the_proposal_workflow_in_order(self):
        turn = sync_mailbox(self.database, Mailbox("sample"), model=scripted(*sync_steps(SAMPLE_IDS)), extract_model=None)
        self.assertEqual(
            [event["tool"] for event in turn.events],
            ["list_gmail_messages"] + ["extract_action_items"] * 3 + ["upsert_task"] * 3,
        )
        self.assertTrue(all(event["by"] == "agent" for event in turn.events))
        self.assertEqual(turn.report["added"], 3)
        self.assertEqual(turn.text, "3 emails · 3 tasks added.")

    def test_sync_finishes_what_the_model_skipped(self):
        # The model lists the mail and extracts one message, then stops: the app finishes the rest.
        lazy = scripted(
            [("list_gmail_messages", {})],
            [("extract_action_items", {"source_id": "sample-algebra"})],
        )
        turn = sync_mailbox(self.database, Mailbox("sample"), model=lazy, extract_model=None)
        self.assertEqual(len(list_tasks(self.database)), 3)
        by_app = [event["tool"] for event in turn.events if event["by"] == "app"]
        self.assertEqual(by_app, ["extract_action_items", "extract_action_items", "upsert_task", "upsert_task", "upsert_task"])

    def test_sync_without_a_model_uses_the_same_tools(self):
        turn = sync_mailbox(self.database, Mailbox("sample"), model=None, extract_model=None)
        self.assertEqual(turn.error, "no_key")
        self.assertEqual(turn.events[0]["tool"], "list_gmail_messages")
        self.assertEqual(len(list_tasks(self.database)), 3)

    def test_lookup_reads_the_database_and_excludes_other_weeks(self):
        import_sample_inbox(self.database)

        turn = run_turn("What is due this week?", self.database,
                        model=scripted([("retrieve_context", {"period": "this_week"})], text="Linear Algebra Problem Set"))
        self.assertEqual(turn.trace, [("retrieve_context", "agent")])
        self.assertEqual(turn.check, "replaced")
        self.assertIn("Linear Algebra Problem Set · 2026-12-06", turn.text)
        self.assertNotIn("Databases Reading", turn.text)
        self.assertEqual(turn.lookup["dated"][0]["due"], "2026-12-06")
        self.assertEqual(turn.lookup["needs_review"][0]["title"], "Homework 3")

    def test_asking_how_or_declining_to_add_does_not_write(self):
        for message in (
            "How do I add a chemistry quiz due December 11?",
            "Please explain how to add a chemistry quiz due December 11.",
            "Don't put a chemistry quiz on my list for December 11.",
            "No need to remind me about a chemistry quiz due December 11.",
            "I already added a chemistry quiz due December 11.",
        ):
            with self.subTest(message=message):
                add = scripted(
                    [("extract_action_items", {"text": "chemistry quiz", "source_id": "chat"})],
                    [("upsert_task", {"candidate_id": "c1"})],
                )
                turn = run_turn(message, self.database, model=add)
                self.assertEqual(turn.events[0]["result"], "refused · the student did not ask to add a task")
                self.assertEqual(turn.events[1]["result"], "unknown candidate")
                self.assertEqual(list_tasks(self.database), [])
                self.assertIn('say "Add ... due YYYY-MM-DD"', turn.text)

    def test_a_polite_question_can_request_a_task_write(self):
        for index, message in enumerate((
            "Could you please add a chemistry quiz due December 11?",
            "Would you mind adding a chemistry quiz due December 11?",
        )):
            with self.subTest(message=message):
                database = self.database.with_name(f"polite-{index}.sqlite3")
                add = scripted(
                    [("extract_action_items", {"text": "chemistry quiz", "source_id": "chat"})],
                    [("upsert_task", {"candidate_id": "c1"})],
                )
                turn = run_turn(message, database, model=add)
                self.assertEqual(turn.outcomes[0]["status"], "created")
                self.assertEqual([(task["title"], task["due"]) for task in list_tasks(database)],
                                 [("Chemistry quiz", "2026-12-11")])

    def test_creation_waits_for_one_clear_date_and_can_be_retried(self):
        add = scripted(
            [("extract_action_items", {"text": "databases homework", "source_id": "chat"})],
            [("upsert_task", {"candidate_id": "c1"})],
        )
        first = run_turn("Add a databases homework, due sometime next week", self.database, model=add)
        self.assertEqual(first.outcomes[0]["status"], "needs_date")
        self.assertEqual(first.clarify, {"kind": "due_date", "title": "Databases homework"})
        self.assertEqual(list_tasks(self.database), [])

        second = run_turn("Dec 11", self.database, pending_title="Databases homework", model=None)
        self.assertEqual(second.outcomes[0]["status"], "created")
        self.assertEqual(second.trace, [("extract_action_items", "app"), ("upsert_task", "app")])
        self.assertEqual(list_tasks(self.database, "next_week")[0]["due"], "2026-12-11")
        self.assertEqual(list_tasks(self.database)[0]["source_subject"], "Manual entry")

        retry = run_turn("Add a databases homework due 12/11", self.database, model=add)
        self.assertEqual(retry.outcomes[0]["status"], "already_exists")
        self.assertEqual(len(list_tasks(self.database)), 1)

    def test_chat_task_in_other_words_with_the_same_date_is_not_saved_twice(self):
        # Team test of 2026-12-06: "homework 3", "HW3" and "HW 3" on one date became three tasks.
        for message, text in (("Add homework 3 due Dec 11", "homework 3"), ("Add HW3 due Dec 11", "HW3"),
                              ("Add HW 3 due 12/11", "HW 3")):
            add = scripted([("extract_action_items", {"text": text, "source_id": "chat"})],
                           [("upsert_task", {"candidate_id": "c1"})])
            turn = run_turn(message, self.database, model=add)
        self.assertEqual(turn.outcomes[0]["status"], "already_exists")
        self.assertEqual(turn.text, "Already saved: Homework 3, due 2026-12-11.")
        self.assertEqual([(t["title"], t["due"]) for t in list_tasks(self.database)],
                         [("Homework 3", "2026-12-11")])

    def test_chat_task_needs_a_date_from_today_to_a_year_ahead(self):
        for message, reason in (("Add quiz 9 due 2020-01-01", "is before today (2026-12-04)"),
                                ("Add quiz 9 due 2099-12-31", "is more than a year away")):
            with self.subTest(message=message):
                add = scripted([("extract_action_items", {"text": "quiz 9", "source_id": "chat"})],
                               [("upsert_task", {"candidate_id": "c1"})])
                turn = run_turn(message, self.database, model=add)
                self.assertEqual(turn.outcomes[0]["status"], "invalid_date")
                self.assertIn(reason, turn.text)
                self.assertEqual(turn.clarify, {"kind": "due_date", "title": "Quiz 9"})
                self.assertEqual(list_tasks(self.database), [])
        # The student answers the question with a valid date, through the same two tools.
        answer = run_turn("Dec 11", self.database, pending_title="Quiz 9", model=None)
        self.assertEqual(answer.outcomes[0]["status"], "created")

    def test_chat_title_drops_the_add_verb_and_the_date(self):
        # Gemini passed the whole sentence as the title in a live run; code keeps only the task's name.
        whole = scripted(
            [("extract_action_items", {"text": "Add a statistics homework due Dec 10", "source_id": "chat"})],
            [("upsert_task", {"candidate_id": "c1"})],
        )
        turn = run_turn("Add a statistics homework due Dec 10", self.database, model=whole)
        self.assertEqual(turn.outcomes[0]["status"], "created")
        self.assertEqual([(t["title"], t["due"]) for t in list_tasks(self.database)],
                         [("Statistics homework", "2026-12-10")])

    def test_tool_calls_are_kept_when_a_later_request_fails(self):
        from pydantic_ai.exceptions import ModelHTTPError

        def quota(_messages):
            raise ModelHTTPError(429, "gemini", "quota")

        model = scripted(
            [("extract_action_items", {"text": "databases assignment", "source_id": "chat"})],
            [("upsert_task", {"candidate_id": "c1"})],
            text=quota,
        )
        turn = run_turn("Add a databases assignment due 2026-12-11.", self.database, model=model)
        self.assertEqual(turn.error, "rate_limit")
        self.assertEqual([name for name, _ in turn.workflow.calls], ["extract_action_items", "upsert_task"])
        self.assertIn("Databases assignment", turn.text)

    def test_app_saves_the_requested_task_when_the_model_stops_after_extracting(self):
        from pydantic_ai.exceptions import ModelHTTPError

        def quota(_messages):
            raise ModelHTTPError(429, "gemini", "quota")

        model = scripted([("extract_action_items", {"text": "statistics homework", "source_id": "chat"})], quota)
        turn = run_turn("Remind me to submit the statistics homework on Dec 10.", self.database, model=model)
        self.assertEqual(turn.error, "rate_limit")
        self.assertEqual(turn.trace, [("extract_action_items", "agent"), ("upsert_task", "app")])
        self.assertEqual([(t["title"], t["due"]) for t in list_tasks(self.database)], [("Statistics homework", "2026-12-10")])

    def test_no_mailbox_is_reported_even_when_the_model_stops_after_listing(self):
        # Live run: the model listed mail, got "no mailbox", then hit the rate limit; the student saw "busy".
        from pydantic_ai.exceptions import ModelHTTPError

        def quota(_messages):
            raise ModelHTTPError(429, "gemini", "quota")

        model = scripted([("list_gmail_messages", {})], quota)
        turn = run_turn("Check my email for new deadlines.", self.database, model=model)
        self.assertEqual(turn.error, "rate_limit")
        self.assertTrue(turn.text.startswith("No mailbox is connected."))

    def test_a_lookup_is_answered_from_data_when_the_model_stops_after_reading(self):
        from pydantic_ai.exceptions import ModelHTTPError

        def quota(_messages):
            raise ModelHTTPError(429, "gemini", "quota")

        import_sample_inbox(self.database)
        model = scripted([("retrieve_context", {"period": "all"})], quota)
        turn = run_turn("My chemistry quiz is due 2026-12-11, right?", self.database, model=model)
        self.assertEqual((turn.error, turn.check), ("rate_limit", "replaced"))
        lines = turn.text.splitlines()
        self.assertTrue(lines[0].startswith("The model stopped before finishing, so nothing was planned or changed."))
        self.assertEqual(lines[1], "None of your saved open tasks is due on the date you gave.")
        self.assertIn("- Linear Algebra Problem Set · 2026-12-06", lines)

    def test_upsert_takes_only_candidates_from_this_turn(self):
        forged = scripted([("upsert_task", {"candidate_id": "c1"})])
        turn = run_turn("Add HW 9 due 2026-12-12", self.database, model=forged)
        self.assertEqual(turn.events[0]["result"], "unknown candidate")
        self.assertEqual(list_tasks(self.database), [])

    def test_activity_panel_records_each_tool_call(self):
        from secretary.agent.secretary_agent import record

        turn = sync_mailbox(self.database, Mailbox("sample"), model=None, extract_model=None)
        record(self.database, turn, "Sync · sample inbox")
        texts = [entry["text"] for entry in recent_activity(self.database)]
        self.assertIn("Sync · sample inbox", texts)
        self.assertTrue(any(text.startswith("upsert_task(c1) → created") for text in texts))


if __name__ == "__main__":
    unittest.main()
