"""A submitted message must survive changing the chat input hint after a question."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from secretary.agent.secretary_agent import Turn
from secretary.agent.tools import Workflow

APP = str(Path(__file__).resolve().parents[1] / "app.py")


class ChatSubmissionTest(unittest.TestCase):
    def setUp(self):
        self.database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        self.enterContext(patch.dict(os.environ, {"STUDENT_SECRETARY_DB": str(self.database)}))

    def test_reply_to_a_date_question_is_processed_on_first_submit(self):
        with patch("secretary.agent.secretary_agent.run_turn", side_effect=[
            Turn("What is the due date?", Workflow(self.database, clarify={"kind": "due_date", "title": "Lab report"})),
            Turn("Saved Lab report."), Turn("Here are your tasks."),
        ]) as run:
            app = AppTest.from_file(APP, default_timeout=30).run()
            app.chat_input[0].set_value("Add Lab report").run()
            self.assertFalse(app.exception)
            self.assertEqual(run.call_count, 1)
            app.chat_input[0].set_value("2026-12-10").run()
            self.assertFalse(app.exception)
            self.assertEqual(run.call_count, 2)
            self.assertEqual(run.call_args.args[0], "2026-12-10")
            self.assertIn("Saved Lab report.", [m.value for m in app.markdown])
            app.chat_input[0].set_value("List my tasks").run()
            self.assertFalse(app.exception)
            self.assertEqual(run.call_count, 3)
            self.assertEqual(run.call_args.args[0], "List my tasks")
            # Widget reruns must not resend the previous message.
            app.run()
            self.assertEqual(run.call_count, 3)

    def test_first_message_is_processed_once(self):
        with patch("secretary.agent.secretary_agent.run_turn", return_value=Turn("Here are your tasks.")) as run:
            app = AppTest.from_file(APP, default_timeout=30).run()
            app.chat_input[0].set_value("List my tasks").run()
            self.assertFalse(app.exception)
            self.assertEqual(run.call_count, 1)
            self.assertEqual(run.call_args.args[0], "List my tasks")
            self.assertIn("Here are your tasks.", [m.value for m in app.markdown])
            app.run()
            self.assertEqual(run.call_count, 1)
