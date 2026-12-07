"""gemini-3.5 is not always stable, so any temporary failure moves the request to the backup gemini-3.1;
a request the API rejects does not. When both fail, chat reports it instead of crashing."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from pydantic_ai import Agent
from pydantic_ai.exceptions import (
    FallbackExceptionGroup,
    ModelAuthenticationError,
    ModelHTTPError,
    ModelQuotaExceededError,
    ModelRateLimitError,
    ModelServerError,
    ModelTimeoutError,
    ModelUnavailableError,
)
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.fallback import FallbackModel
from pydantic_ai.models.function import FunctionModel

from secretary.agent.secretary_agent import ERRORS, error_kind, run_turn
from secretary.processing.llm_extractor import fallback_errors


def failing(category, status):
    def respond(messages, info):
        raise ModelHTTPError.for_category(category, status_code=status, model_name="gemini-3.5-flash-lite")
    return FunctionModel(respond)


def backup(messages, info):
    return ModelResponse(parts=[TextPart("from backup")])


def pair(main):
    return FallbackModel(main, FunctionModel(backup), fallback_on=fallback_errors())


class FallbackTest(unittest.TestCase):
    def test_temporary_failures_move_to_the_backup(self):
        for category, status in [(ModelUnavailableError, 503), (ModelServerError, 500), (ModelTimeoutError, 504),
                                 (ModelRateLimitError, 429), (ModelQuotaExceededError, 429)]:
            with self.subTest(category=category.__name__):
                result = Agent(pair(failing(category, status))).run_sync("hi")
                self.assertEqual(result.output, "from backup")

    def test_a_rejected_request_does_not_move(self):
        with self.assertRaises(ModelAuthenticationError):
            Agent(pair(failing(ModelAuthenticationError, 401))).run_sync("hi")

    def test_both_models_rate_limited_is_reported_as_busy(self):
        limited = ModelHTTPError.for_category(ModelRateLimitError, status_code=429, model_name="m")
        down = ModelHTTPError.for_category(ModelServerError, status_code=500, model_name="m")
        self.assertEqual(error_kind(FallbackExceptionGroup("all failed", [limited, limited])), "rate_limit")
        self.assertEqual(error_kind(FallbackExceptionGroup("all failed", [down, limited])), "unavailable")

    def test_chat_answers_when_both_models_fail(self):
        model = FallbackModel(failing(ModelRateLimitError, 429), failing(ModelRateLimitError, 429),
                              fallback_on=fallback_errors())
        with TemporaryDirectory() as folder:
            turn = run_turn("What is due this week?", Path(folder) / "tasks.sqlite3", model=model)
        self.assertEqual((turn.error, turn.text), ("rate_limit", ERRORS["rate_limit"]))


if __name__ == "__main__":
    unittest.main()
