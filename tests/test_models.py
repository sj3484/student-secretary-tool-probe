"""The model switch: Gemini by default, Claude Haiku when STUDENT_SECRETARY_MODEL=claude. No network calls."""

import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from pydantic_ai.models.anthropic import AnthropicModel
from pydantic_ai.models.fallback import FallbackModel

from secretary.agent.secretary_agent import record, run_turn
from secretary.models import configured_model, model_label, provider, sampling_settings
from secretary.storage.task_store import recent_activity
from tests.helpers import scripted

NO_KEYS = {"GEMINI_API_KEY": "", "GOOGLE_API_KEY": "", "ANTHROPIC_API_KEY": "", "STUDENT_SECRETARY_MODEL": ""}


class ModelSwitchTest(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.database = Path(self.directory.name) / "tasks.sqlite3"

    def tearDown(self):
        self.directory.cleanup()

    def test_gemini_is_the_default_and_needs_its_own_key(self):
        with patch.dict(os.environ, NO_KEYS):
            self.assertEqual(provider(), "gemini")
            self.assertEqual(model_label(), "gemini-3.5-flash-lite")
            self.assertIsNone(configured_model())
        with patch.dict(os.environ, {**NO_KEYS, "GEMINI_API_KEY": "test-key"}):
            self.assertIsInstance(configured_model(), FallbackModel)

    def test_the_switch_runs_claude_haiku_without_sampling_settings(self):
        with patch.dict(os.environ, {**NO_KEYS, "STUDENT_SECRETARY_MODEL": "Claude", "ANTHROPIC_API_KEY": "test-key"}):
            model = configured_model()
            self.assertIsInstance(model, AnthropicModel)
            self.assertEqual(model.model_name, "claude-haiku-5-5")
            self.assertEqual(model_label(), "claude-haiku-5-5")
            # Haiku 5.5 rejects temperature, so extraction sends no sampling settings to it.
            self.assertIsNone(sampling_settings(model))
        self.assertEqual(sampling_settings(scripted()), {"temperature": 0})

    def test_the_switch_without_an_anthropic_key_does_not_quietly_use_gemini(self):
        with patch.dict(os.environ, {**NO_KEYS, "STUDENT_SECRETARY_MODEL": "claude", "GEMINI_API_KEY": "test-key"}):
            self.assertIsNone(configured_model())
            turn = run_turn("What is due this week?", self.database, extract_model=None)
        self.assertEqual(turn.error, "no_key")
        self.assertIn("ANTHROPIC_API_KEY", turn.text)

    def test_the_activity_log_names_the_model_that_answered(self):
        turn = run_turn("What is due this week?", self.database, model=scripted([("retrieve_context", {})]),
                        extract_model=None)
        self.assertTrue(turn.model.startswith("function"))
        record(self.database, turn, "Chat · test")
        texts = [entry["text"] for entry in recent_activity(self.database)]
        self.assertTrue(any(text.startswith(f"Model {turn.model} · 2 requests") for text in texts), texts)

    def test_claude_eval_runs_never_overwrite_the_gemini_results(self):
        from evaluation import agent_eval

        gemini_file = Path(self.directory.name) / "agent_results.json"
        claude_file = Path(self.directory.name) / "agent_results_claude.json"
        case = json.loads(agent_eval.CASES.read_text(encoding="utf-8"))[0]["id"]
        with patch.dict(os.environ, {**NO_KEYS, "STUDENT_SECRETARY_MODEL": "claude"}), \
                patch.object(agent_eval, "RESULTS", gemini_file), patch.object(agent_eval, "CLAUDE_RESULTS", claude_file):
            report = agent_eval.evaluate_agent(trials=1, case_ids=[case], save=True)
        self.assertEqual(report["model"], "claude-haiku-5-5")
        self.assertTrue(claude_file.exists())
        self.assertFalse(gemini_file.exists())


    def test_claude_llm_eval_runs_never_overwrite_the_gemini_results(self):
        from evaluation import llm_eval

        gemini_file = Path(self.directory.name) / "llm_results.json"
        claude_file = Path(self.directory.name) / "llm_results_claude.json"
        rate = {"accuracy": 1.0, "school_kept": "0/0", "personal_set_aside": "0/0", "omitted_by_model": 0}
        with patch.dict(os.environ, {**NO_KEYS, "STUDENT_SECRETARY_MODEL": "claude"}), \
                patch.object(llm_eval, "RESULTS", gemini_file), patch.object(llm_eval, "CLAUDE_RESULTS", claude_file), \
                patch.object(llm_eval, "default_model", return_value=scripted()), \
                patch.object(llm_eval, "run_extraction", return_value=({}, [], [], ["ok"])), \
                patch.object(llm_eval, "run_screen", return_value=({"gemini": rate, "rules": rate}, [], ["ok"])):
            report = llm_eval.evaluate_llm(delay=0)
        self.assertEqual(report["model"], "claude-haiku-5-5")
        self.assertTrue(claude_file.exists())
        self.assertFalse(gemini_file.exists())

if __name__ == "__main__":
    unittest.main()
