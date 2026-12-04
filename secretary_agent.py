"""Route student questions to a read-only task lookup tool."""

import os
from dataclasses import dataclass
from pathlib import Path

from pydantic_ai import Agent, RunContext
from pydantic_ai.messages import ToolReturnPart
from pydantic_ai.models.google import GoogleModel
from pydantic_ai.providers.google import GoogleProvider
from pydantic_ai.usage import UsageLimits

from tasks import DEMO_DATE, Period, list_tasks

MODEL = "gemini-3.5-flash-lite"


def find_tasks(ctx: RunContext[Path], period: Period) -> dict:
    """Find tasks due this week, next week, or in the entire sample inbox."""
    rows = list_tasks(ctx.deps, period)
    return {
        "period": period,
        "dated": [
            {"title": row["title"], "due": row["due"], "source": row["source_subject"]}
            for row in rows
            if row["due"]
        ],
        "needs_review": [
            {"title": row["title"], "source": row["source_subject"]}
            for row in rows
            if not row["due"]
        ],
    }


@dataclass
class Reply:
    text: str
    lookup: dict | None


def answer_question(question: str, db_path: Path, *, model=None) -> Reply:
    if model is None:
        key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
        if not key:
            raise ValueError("A Gemini free-tier API key is required to use chat.")
        model = GoogleModel(MODEL, provider=GoogleProvider(api_key=key))

    agent = Agent(
        model,
        deps_type=Path,
        tools=[find_tasks],
        instructions=(
            f"The sample inbox uses the date {DEMO_DATE} in America/New_York. "
            "Use find_tasks for every question about saved tasks or due dates. "
            "Choose the period the student asked for. Report only facts returned by the tool. "
            "Keep confirmed dates in ISO format, and list relevant undated tasks separately "
            "as needing confirmation. You can look up tasks in this demo. "
            "Reply in the student's language and preserve task titles."
        ),
        retries=0,
    )
    result = agent.run_sync(
        question,
        deps=db_path,
        usage_limits=UsageLimits(request_limit=2, tool_calls_limit=1),
        timeout=25,
    )
    lookup = next(
        (
            part.content
            for message in result.all_messages()
            for part in message.parts
            if isinstance(part, ToolReturnPart)
            and part.tool_name == "find_tasks"
            and part.outcome == "success"
        ),
        None,
    )
    return Reply(result.output, lookup)
