"""Chat feedback should reflect a real turn, survive reruns, and stay local to the reply."""
import asyncio
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from streamlit import config
from streamlit.delta_generator import DeltaGenerator
from streamlit.runtime.scriptrunner_utils.exceptions import RerunException
from streamlit.runtime.scriptrunner_utils.script_requests import RerunData
from streamlit.runtime.state.session_state_proxy import SessionStateProxy
from streamlit.testing.v1 import AppTest

from secretary.agent.secretary_agent import run_turn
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
        self.assertIn("Add COMS 4995 quiz due 2027-01-02", self.app.get("button_group")[0].options)

    def test_no_trace_for_a_reply_without_tools(self):
        with patch("secretary.agent.secretary_agent.chat_model", return_value=None):
            self.app.chat_input[0].set_value("List my tasks").run()
        self.assertFalse(self.app.exception)
        self.assertFalse(any("<details class='ss-trace'>" in el.proto.body for el in self.app.get("html")))

    def test_real_tool_trace_is_saved_once(self):
        model = scripted([("retrieve_context", {"period": "all"})])
        loops = []

        def capture_loop(*args, **kwargs):
            loops.append(asyncio.get_event_loop())
            return run_turn(*args, **kwargs)

        with patch("secretary.agent.secretary_agent.chat_model", return_value=model), patch(
            "secretary.agent.secretary_agent.run_turn", side_effect=capture_loop
        ):
            self.app.chat_input[0].set_value("List my tasks").run()
            for _ in range(2):
                self.assertFalse(self.app.exception)
                traces = [el.proto.body for el in self.app.get("html") if "<details class='ss-trace'>" in el.proto.body]
                self.assertEqual(len(traces), 1)
                self.assertIn("retrieve_context", traces[0])
                self.assertIn("1 step", traces[0])
                self.app.run()
        self.assertEqual(len(loops), 1)
        self.assertTrue(loops[0].is_closed())

    def test_a_click_during_the_turn_keeps_the_reply(self):
        """Streamlit stops the script at a page write when another control is used mid-turn."""
        # Fast reruns stop the old runner permanently, so it cannot save the reply.
        self.assertFalse(config.get_option("runner.fastReruns"))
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

    def test_a_click_while_saving_the_reply_keeps_one_activity_entry(self):
        original, raised = SessionStateProxy.__setitem__, []

        def set_item(session, key, value):
            if key == "pending_course" and not raised:
                raised.append(True)
                raise RerunException(RerunData())
            return original(session, key, value)

        model = scripted([("retrieve_context", {"period": "all"})])
        with patch("secretary.agent.secretary_agent.chat_model", return_value=model), patch.object(
            SessionStateProxy, "__setitem__", set_item
        ):
            self.app.chat_input[0].set_value("List my tasks").run()
        self.assertTrue(raised)
        self.assertFalse(self.app.exception)
        self.assertEqual([role for role, _, _ in self.app.session_state["messages"]], ["user", "assistant"])
        database = Path(os.environ["STUDENT_SECRETARY_DB"])
        self.assertEqual(sum(entry["kind"] == "turn" for entry in recent_activity(database)), 1)
