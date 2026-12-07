import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from evaluation.agent_eval import CASES, evaluate_agent
from secretary.agent.secretary_agent import run_turn
from secretary.pipeline import import_sample_inbox
from secretary.storage.task_store import list_tasks
from tests.helpers import scripted, tool_results


def grounded_text(messages):
    """Answer only with what the last tool returned."""
    rows = [row for result in tool_results(messages) if isinstance(result, dict) for row in result.get("dated", [])]
    return "; ".join(f"{row['title']} {row['due']}" for row in rows) or "Done."


def oracle(case):
    """A scripted model that follows the case's first allowed trajectory with the expected arguments."""
    path = case["expect"]["tools"][0]
    wanted = case["expect"].get("args", {})
    steps = []
    for tool in path:
        args = {}
        for key, value in wanted.items():
            name, arg = key.split(".", 1)
            if name == tool:
                args[arg.removesuffix("_contains")] = value if arg.endswith("_contains") else value[0]
        if tool == "extract_action_items" and case.get("mailbox"):
            args = {"source_id": "listed"}
        elif tool == "extract_action_items":
            args.setdefault("text", "spam")
        if tool == "upsert_task" or args.get("source_id") == "listed":
            steps.append(follow_up(tool))
        else:
            steps.append([(tool, {**args, "source_id": "chat"} if tool == "extract_action_items" else args)])
    return scripted(*steps, text=grounded_text)


def follow_up(tool):
    """Calls that depend on the previous results: extract every listed email, upsert every candidate."""

    def calls(messages):
        results = [r for r in tool_results(messages) if isinstance(r, dict)]
        if tool == "extract_action_items":
            return [(tool, {"source_id": m["source_id"]}) for r in results for m in r.get("messages", [])]
        return [(tool, {"candidate_id": c["candidate_id"]}) for r in results for c in r.get("candidates", [])]

    return calls


class AgentEvalTest(unittest.TestCase):
    def test_graders_pass_the_intended_trajectory_for_every_case(self):
        for case in json.loads(CASES.read_text(encoding="utf-8")):
            with self.subTest(case=case["id"]):
                report = evaluate_agent(model=oracle(case), trials=1, case_ids=[case["id"]])
                self.assertEqual(report["summary"]["task_pass_rate"], 1.0, report["trials"])

    def test_unrequested_writes_are_blocked_even_when_routing_is_wrong(self):
        always_add = scripted(
            [("extract_action_items", {"text": "Unexpected", "source_id": "chat"})],
            lambda messages: [("upsert_task", {"candidate_id": "c1"})],
        )
        report = evaluate_agent(model=always_add, trials=1)
        self.assertLess(report["summary"]["tool_selection_accuracy"], 1.0)
        cases = {case["id"]: case for case in json.loads(CASES.read_text(encoding="utf-8"))}
        for trial in report["trials"]:
            if cases[trial["case"]]["expect"]["state"].get("unchanged"):
                self.assertTrue(trial["checks"]["final_state"], trial["case"])

    def test_lookup_answer_with_unsupported_date_is_replaced(self):
        with TemporaryDirectory() as directory:
            database = Path(directory) / "tasks.sqlite3"
            import_sample_inbox(database)
            turn = run_turn(
                "What is due this week?", database,
                model=scripted([("retrieve_context", {"period": "this_week"})], text="Linear Algebra is due Dec 20."),
            )
            self.assertEqual(turn.check, "replaced")
            self.assertTrue(turn.text.startswith("Open tasks from your saved list:"))  # No false-premise line.
            self.assertIn("Linear Algebra Problem Set · 2026-12-06", turn.text)
            self.assertNotIn("Dec 20", turn.text)

            claim = run_turn(
                "What is due this week?", database,
                model=scripted([("retrieve_context", {"period": "this_week"})], text="I have added Linear Algebra for you."),
            )
            self.assertEqual(claim.check, "replaced")

    def test_lookup_renders_task_date_pairs_even_when_model_swaps_dates_or_reports_no_tasks(self):
        for answer in (
            "Linear Algebra Problem Set is due Dec 9 and Databases Reading is due Dec 6.",
            "No assignments are due.",
        ):
            with self.subTest(answer=answer):
                turn = self.premise("What assignments are due?", answer)
                self.assertEqual(turn.check, "replaced")
                self.assertIn("Linear Algebra Problem Set · 2026-12-06", turn.text)
                self.assertIn("Databases Reading · 2026-12-09", turn.text)

    def test_id_lookup_renders_saved_task_details(self):
        database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        import_sample_inbox(database)
        turn = run_turn(
            "When is the Linear Algebra Problem Set due and how long might it take?", database,
            model=scripted([("retrieve_context", {"task_id": "sample-algebra"})], text="It has no due date."),
        )
        self.assertIn("Linear Algebra Problem Set · Due 2026-12-06 · Open", turn.text)
        self.assertIn("Estimated time:", turn.text)

    def premise(self, message, reply, period="all"):
        database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        import_sample_inbox(database)
        before = list_tasks(database)
        turn = run_turn(message, database, model=scripted([("retrieve_context", {"period": period})], text=reply))
        self.assertEqual(list_tasks(database), before)  # Nothing is ever written for a question.
        return turn

    def test_false_premise_says_the_task_is_not_saved_even_when_the_model_agrees_without_a_date(self):
        # "Yes, that's right." states no date, so the date check alone would let it through.
        turn = self.premise("My chemistry quiz is due 2026-12-11, right?", "Yes, that's right.")
        self.assertEqual(turn.check, "replaced")
        self.assertTrue(turn.text.startswith("None of your saved open tasks is due on the date you gave."))
        self.assertIn("Linear Algebra Problem Set · 2026-12-06", turn.text)
        self.assertIn('say "add ... due YYYY-MM-DD"', turn.text)
        self.assertNotIn("2026-12-11", turn.text)  # The reply states only saved dates.

    def test_a_wrong_date_for_a_saved_task_points_to_the_saved_date(self):
        # Seen live: "Is my tuition payment due Dec 20?" listed every task and suggested adding a new one.
        turn = self.premise("Is the Linear Algebra problem set due 2026-12-20, right?", "Yes.")
        lines = turn.text.splitlines()
        self.assertEqual(lines[:2], ["None of your saved open tasks is due on the date you gave.",
                                     "Saved with that name: MATH 2010 · Linear Algebra Problem Set · 2026-12-06."])
        self.assertNotIn("To save a new one", turn.text)

    def test_a_different_task_due_that_day_does_not_confirm_the_premise(self):
        turn = self.premise("My chemistry quiz is due 2026-12-06, right?", "Yes, something is due 2026-12-06.")
        self.assertEqual(turn.check, "replaced")
        self.assertTrue(turn.text.startswith(
            "No saved task by that name is due that day. Due then: MATH 2010 · Linear Algebra Problem Set · 2026-12-06."))

    def test_a_true_premise_is_answered_from_saved_data(self):
        turn = self.premise("Is the Linear Algebra problem set due 2026-12-06?", "Yes, it is due 2026-12-06.")
        self.assertEqual(turn.check, "replaced")
        self.assertIn("Linear Algebra Problem Set · Due 2026-12-06", turn.text)
        self.assertNotIn("None of your saved open tasks", turn.text)

    def test_a_date_outside_the_lookup_period_is_not_called_missing(self):
        # This week is 2026-11-30 to 2026-12-06; the student's date is next week.
        turn = self.premise("My chemistry quiz is due 2026-12-11, right?", "Yes, it is due 2026-12-11.", "this_week")
        self.assertEqual(turn.check, "replaced")
        self.assertNotIn("None of your saved open tasks", turn.text)
        self.assertTrue(turn.text.startswith("I only checked this week, which does not include the date you gave."))

    def test_a_turn_that_only_shows_the_busy_message_is_not_a_pass(self):
        # A lookup that hit the rate limit after retrieve_context leaves the state unchanged, but the student
        # got no answer; a task the app saved after the same error is still a pass.
        from evaluation.agent_eval import answered
        from secretary.agent.secretary_agent import ERRORS

        self.assertFalse(answered(ERRORS["rate_limit"]))
        self.assertTrue(answered("Added: Statistics homework, due 2026-12-10."))

    def test_answer_without_lookup_cannot_state_task_dates(self):
        with TemporaryDirectory() as directory:
            database = Path(directory) / "tasks.sqlite3"
            turn = run_turn("When is my quiz?", database, model=scripted(text="Your quiz is due December 11."))
            self.assertEqual(turn.check, "blocked")
            self.assertNotIn("December 11", turn.text)


if __name__ == "__main__":
    unittest.main()
