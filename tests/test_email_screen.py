"""The inbox mixes teachers' and the school's mail with personal mail under any subject: the screen picks
out school mail, and personal mail is neither extracted nor shown to the planning agent.

The screening model is scripted here, so these tests check how its verdicts are used, not Gemini itself."""

import tempfile
import unittest
from pathlib import Path

from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from secretary.agent.secretary_agent import sync_gmail_session
from secretary.processing.email_screen import rule_screen, screen
from secretary.sources.gmail import QUERY
from secretary.storage.task_store import list_tasks, seen_message_ids
from tests.test_gmail_check import NOW, FakeGmail


def screener(verdicts: dict[str, bool], prompts: list | None = None):
    """A screening model that answers with fixed verdicts by message id."""

    def respond(messages, info):
        if prompts is not None:
            prompts.append(messages[-1].parts[-1].content)
        return ModelResponse(parts=[ToolCallPart(
            info.output_tools[0].name,
            {"verdicts": [{"message_id": i, "school": s} for i, s in verdicts.items()]},
        )])

    return FunctionModel(respond)


def failing(messages, info):
    raise OSError("network down")


MIXED = {
    "t": ("Quick note", "Hi all, the problem set is due Dec 9 at noon.", "Prof. Lee <lee@cs.columbia.edu>"),
    "m": ("Thanksgiving", "Are you coming home this weekend? Grandma is asking.", "Mom <mom@example.com>"),
    "s": ("Your order shipped", "Your headphones are on the way.", "Shop <orders@shop.example>"),
}


class QueryTest(unittest.TestCase):
    def test_default_search_does_not_depend_on_the_subject(self):
        self.assertNotIn("subject:", QUERY)
        self.assertIn("in:inbox", QUERY)


class RuleScreenTest(unittest.TestCase):
    def test_sender_or_course_words_make_school_mail(self):
        self.assertTrue(rule_screen("TA <ta@columbia.edu>", "hello", "see you"))
        self.assertTrue(rule_screen("Ed <noreply@edstem.org>", "New thread", ""))
        self.assertTrue(rule_screen("friend@example.com", "Re: stuff", "Homework 4 is due Friday."))
        self.assertTrue(rule_screen("", "Fwd", "期中考试在下周三"))
        self.assertFalse(rule_screen("Mom <mom@example.com>", "Thanksgiving", "Are you coming home?"))
        self.assertFalse(rule_screen("orders@shop.example", "Your order shipped", "On the way."))


class ScreenTest(unittest.TestCase):
    messages = [("a", "Quick note", "Lab 3 tomorrow"), ("b", "Dinner?", "Free tonight?")]

    def test_model_decides_and_sees_only_the_opening_lines(self):
        prompts = []
        long = ("x", "Hi", "Hello " + "word " * 500 + "SECRET-TAIL")
        verdicts, who = screen(self.messages + [long], {"a": "ta@columbia.edu"},
                               screener({"a": True, "b": False, "x": False}, prompts))
        self.assertEqual((verdicts, who), ({"a": True, "b": False, "x": False}, "model"))
        self.assertIn("ta@columbia.edu", prompts[0])
        self.assertNotIn("SECRET-TAIL", prompts[0])

    def test_an_email_the_model_leaves_out_is_sorted_by_the_rules(self):
        verdicts, _ = screen(self.messages, {}, screener({"b": False}))
        self.assertEqual(verdicts, {"a": True, "b": False})

    def test_a_model_failure_falls_back_to_the_rules(self):
        verdicts, who = screen(self.messages, {}, FunctionModel(failing))
        self.assertEqual(verdicts, {"a": True, "b": False})
        self.assertEqual(who, "rules (model failed: OSError)")


class SyncTest(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.database = Path(folder) / "tasks.sqlite3"
        self.account = "4995student@gmail.com"

    def sync(self, gmail, model, now=NOW):
        return sync_gmail_session(gmail.session, self.database, self.account, after=NOW - 14 * 86400, now=now,
                                  model=None, extract_model=None, screen_model=model)

    def test_personal_mail_is_set_aside_recorded_and_not_read_again(self):
        gmail = FakeGmail(MIXED)
        turn = self.sync(gmail, screener({"t": True, "m": False, "s": False}))
        report = turn.report
        self.assertEqual([(m["id"], m["result"]) for m in report["messages"]],
                         [("t", "added"), ("m", "personal"), ("s", "personal")])
        self.assertEqual((report["personal"], report["screener"]), (2, "model"))
        self.assertIn("2 not school mail", turn.text)
        self.assertEqual([t["title"] for t in list_tasks(self.database)], ["Problem set"])
        # The listing the planning agent sees names only school mail.
        listing = next(e for e in turn.workflow.events if e["tool"] == "list_gmail_messages")
        self.assertIn("1 message(s)", listing["result"])
        self.assertEqual(seen_message_ids(self.database, self.account), {"t", "m", "s"})

        gmail.downloaded.clear()
        again = self.sync(gmail, screener({}), now=NOW + 60)
        self.assertEqual(again.report["messages"], [])
        self.assertEqual(gmail.downloaded, [])

    def test_without_a_model_the_rules_screen_the_same_inbox(self):
        report = self.sync(FakeGmail(MIXED), None).report
        self.assertEqual({m["id"]: m["result"] for m in report["messages"]},
                         {"t": "added", "m": "personal", "s": "personal"})
        self.assertEqual(report["screener"], "rules")

    def test_a_model_outage_is_reported_with_a_warning(self):
        turn = self.sync(FakeGmail(MIXED), FunctionModel(failing))
        self.assertEqual(turn.report["screener"], "rules (model failed: OSError)")
        self.assertEqual({m["id"]: m["result"] for m in turn.report["messages"]},
                         {"t": "added", "m": "personal", "s": "personal"})
        self.assertIn("The model was unavailable", turn.text)
        self.assertIn("may have missed", turn.text)

    def test_no_warning_when_the_model_screened(self):
        turn = self.sync(FakeGmail(MIXED), screener({"t": True, "m": False, "s": False}))
        self.assertNotIn("Warning", turn.text)


if __name__ == "__main__":
    unittest.main()
