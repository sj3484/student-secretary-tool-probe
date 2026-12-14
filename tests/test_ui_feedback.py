"""Chat feedback should reflect a real turn, survive reruns, and stay local to the reply."""
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from streamlit.delta_generator import DeltaGenerator
from streamlit.runtime.scriptrunner_utils.exceptions import RerunException
from streamlit.runtime.scriptrunner_utils.script_requests import RerunData
from streamlit.testing.v1 import AppTest

from secretary.storage.task_store import recent_activity

from tests.helpers import scripted


class FeedbackTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {
            "STUDENT_SECRETARY_DB": str(root / "test.db"), "STUDENT_SECRETARY_TODAY": "2026-12-30",
        }))
        self.app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py"), default_timeout=30).run()

    def test_suggestion_rolls_over_year(self):
        question = "Add COMS 4995 quiz due 2027-01-02"
        suggestion = next(group for group in self.app.get("button_group") if group.key == "suggestion")
        self.assertIn("Add a task", suggestion.options)
        with patch("secretary.agent.secretary_agent.chat_model", return_value=None):
            suggestion.set_value(question).run()
        self.assertFalse(self.app.exception)
        self.assertEqual(self.app.session_state["messages"][0][1], question)

    def test_no_trace_for_a_reply_without_tools(self):
        with patch("secretary.agent.secretary_agent.chat_model", return_value=None):
            self.app.chat_input[0].set_value("List my tasks").run()
        self.assertFalse(self.app.exception)
        self.assertFalse(any("<details class='ss-trace'>" in el.proto.body for el in self.app.get("html")))

    def test_real_tool_trace_is_saved_once(self):
        model = scripted([("retrieve_context", {"period": "all"})])
        with patch("secretary.agent.secretary_agent.chat_model", return_value=model):
            self.app.chat_input[0].set_value("List my tasks").run()
            for _ in range(2):
                self.assertFalse(self.app.exception)
                traces = [el.proto.body for el in self.app.get("html") if "<details class='ss-trace'>" in el.proto.body]
                self.assertEqual(len(traces), 1)
                self.assertIn("retrieve_context", traces[0])
                self.assertIn("1 step", traces[0])
                self.app.run()

    def test_a_click_during_the_turn_keeps_the_reply(self):
        """Streamlit stops the script at a page write when another control is used mid-turn."""
        original, raised = DeltaGenerator.html, []

        def html(element, body, *args, **kwargs):
            if "Step 1" in str(body) and not raised:
                raised.append(True)
                raise RerunException(RerunData())
            return original(element, body, *args, **kwargs)

        model = scripted([("retrieve_context", {"period": "all"})])
        with patch("secretary.agent.secretary_agent.chat_model", return_value=model), patch.object(DeltaGenerator, "html", html):
            self.app.chat_input[0].set_value("List my tasks").run()
        self.assertTrue(raised)
        self.assertFalse(self.app.exception)
        roles = [role for role, _, _ in self.app.session_state["messages"]]
        self.assertEqual(roles, ["user", "assistant"])
        database = Path(os.environ["STUDENT_SECRETARY_DB"])
        self.assertTrue(any(entry["kind"] == "turn" for entry in recent_activity(database)))
