"""Chat feedback should reflect a real turn, survive reruns, and stay local to the reply."""
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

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
        with patch("secretary.agent.secretary_agent.chat_model", return_value=model):
            self.app.chat_input[0].set_value("List my tasks").run()
            for _ in range(2):
                self.assertFalse(self.app.exception)
                traces = [el.proto.body for el in self.app.get("html") if "<details class='ss-trace'>" in el.proto.body]
                self.assertEqual(len(traces), 1)
                self.assertIn("retrieve_context", traces[0])
                self.assertIn("1 step", traces[0])
                self.app.run()
