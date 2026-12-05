"""Check the model -> tool -> model path with synthetic student tasks."""
import argparse
import json
import os
from typing import Literal

from pydantic_ai import Agent
from pydantic_ai.exceptions import AgentRunError, ModelHTTPError
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.models.google import GoogleModel
from pydantic_ai.providers.google import GoogleProvider
from pydantic_ai.usage import UsageLimits

MODEL = "gemini-3.5-flash-lite"
QUESTION = "What do I have due this week?"
TASKS = {
    "this_week": [{"title": "Linear Algebra Problem Set", "due": "2026-12-06"}],
    "next_week": [{"title": "Databases Reading", "due": "2026-12-09"}],
}


def find_tasks(period: Literal["this_week", "next_week"]) -> list[dict[str, str]]:
    """Look up synthetic tasks due in the requested week."""
    return TASKS[period]


def simulate_model(messages, info):
    """Drive the same agent loop locally without a provider request."""
    tool_result = next(
        (part for part in messages[-1].parts if isinstance(part, ToolReturnPart)),
        None,
    )
    if tool_result is None:
        return ModelResponse(
            parts=[ToolCallPart(info.function_tools[0].name, {"period": "this_week"})]
        )
    task = tool_result.content[0]
    return ModelResponse(parts=[TextPart(f"{task['title']} is due {task['due']}.")])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Call Gemini Developer API.")
    args = parser.parse_args()

    if args.live:
        key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
        if not key:
            parser.exit(2, "Set GEMINI_API_KEY for a Gemini API free-tier project.\n")
        model = GoogleModel(MODEL, provider=GoogleProvider(api_key=key))
    else:
        model = FunctionModel(simulate_model)

    agent = Agent(
        model,
        instructions=(
            "The scenario date is Friday, December 4, 2026. Call find_tasks before "
            "answering any question about due tasks. Only report the returned tasks, "
            "using their full titles and ISO dates."
        ),
        tools=[find_tasks],
        retries=0,
    )
    try:
        result = agent.run_sync(
            QUESTION,
            usage_limits=UsageLimits(request_limit=2, tool_calls_limit=1),
            timeout=30,
        )
    except ModelHTTPError as error:
        parser.exit(1, f"Gemini API request failed with HTTP {error.status_code}.\n")
    except (AgentRunError, OSError) as error:
        parser.exit(1, f"Probe failed with {type(error).__name__}.\n")

    parts = [part for message in result.all_messages() for part in message.parts]
    calls = [part for part in parts if isinstance(part, ToolCallPart)]
    returns = [part for part in parts if isinstance(part, ToolReturnPart)]
    if (
        len(calls) != 1
        or len(returns) != 1
        or calls[0].tool_name != "find_tasks"
        or calls[0].args_as_dict() != {"period": "this_week"}
        or calls[0].tool_call_id != returns[0].tool_call_id
        or returns[0].outcome != "success"
        or returns[0].content != TASKS["this_week"]
        or "Linear Algebra Problem Set" not in result.output
        or "2026-12-06" not in result.output
        or "Databases Reading" in result.output
    ):
        parser.exit(1, "Probe failed: expected one matching tool call and a grounded answer.\n")

    print(f"Mode: {MODEL} (live)" if args.live else "Mode: offline simulation")
    print(f"Question: {QUESTION}")
    print(f"Tool call: {calls[0].tool_name}({json.dumps(calls[0].args_as_dict())})")
    print(f"Tool result: {json.dumps(returns[0].content)}")
    print(f"Answer: {result.output}")
    print("PASS")


if __name__ == "__main__":
    main()
