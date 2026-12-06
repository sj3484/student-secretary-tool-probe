"""Which model runs the chat agent, the school-mail screen, and email extraction.

Gemini Flash-Lite on the free tier is the default and the model the evaluation reports. Setting
STUDENT_SECRETARY_MODEL=claude switches all three to Claude Haiku through the Anthropic API (paid, needs
ANTHROPIC_API_KEY). It is a testing switch: development runs then leave the Gemini free-tier quota for
the evaluation and the demo. Unset it to go back to Gemini.
"""

import os

from secretary.config import CLAUDE_MODEL, GEMINI_BACKUP_MODEL, GEMINI_MODEL, MODEL_ENV


def provider() -> str:
    """"claude" when the testing switch is on, otherwise "gemini"."""
    return "claude" if os.environ.get(MODEL_ENV, "").strip().lower() == "claude" else "gemini"


def model_label() -> str:
    """The configured model's name, for the activity log and evaluation reports."""
    return CLAUDE_MODEL if provider() == "claude" else GEMINI_MODEL


def fallback_errors() -> tuple:
    """Errors on which the backup model takes the request. The main model (gemini-3.5) is not always
    stable, so any temporary failure moves to the backup: outage or overload (503), server error (500),
    timeout or dropped connection, and rate or quota limits (the free tier counts each model separately).
    A request the API rejects (bad key, unknown model, too long) would fail on the backup too."""
    from pydantic_ai.exceptions import (
        ModelConnectionError,
        ModelQuotaExceededError,
        ModelRateLimitError,
        ModelRequestTimeout,
        ModelServerError,
        ModelUnavailableError,
    )

    return (ModelUnavailableError, ModelServerError, ModelConnectionError, ModelRequestTimeout,
            ModelRateLimitError, ModelQuotaExceededError)


def configured_model():
    """The model for chat and extraction, or None when the chosen provider has no API key."""
    if provider() == "claude":
        key = os.getenv("ANTHROPIC_API_KEY")
        if not key:
            return None
        from pydantic_ai.models.anthropic import AnthropicModel
        from pydantic_ai.providers.anthropic import AnthropicProvider

        return AnthropicModel(CLAUDE_MODEL, provider=AnthropicProvider(api_key=key))
    key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    if not key:
        return None
    from pydantic_ai.models.fallback import FallbackModel
    from pydantic_ai.models.google import GoogleModel
    from pydantic_ai.providers.google import GoogleProvider

    google = GoogleProvider(api_key=key)
    return FallbackModel(
        GoogleModel(GEMINI_MODEL, provider=google),
        GoogleModel(GEMINI_BACKUP_MODEL, provider=google),
        fallback_on=fallback_errors(),
    )


def sampling_settings(model) -> dict | None:
    """Temperature 0 for extraction. Claude Haiku 5.5 rejects sampling settings, so it gets none."""
    return None if getattr(model, "system", "") == "anthropic" else {"temperature": 0}
