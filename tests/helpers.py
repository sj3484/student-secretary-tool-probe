"""A scripted stand-in for Gemini: each model request makes the next step's tool calls."""

from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import FunctionModel


def tool_results(messages) -> list:
    """The tool results the model received in its latest request."""
    return [part.content for part in messages[-1].parts if isinstance(part, ToolReturnPart)]


def scripted(*steps, text="Done."):
    """steps: lists of (tool name, args), or callables that take the messages so far and return one.
    After the last step the model answers `text` (a string, or a callable that takes the messages)."""

    def model(messages, _info):
        made = sum(isinstance(message, ModelResponse) for message in messages)
        if made < len(steps):
            step = steps[made]
            calls = step(messages) if callable(step) else step
            return ModelResponse(parts=[ToolCallPart(name, args) for name, args in calls])
        return ModelResponse(parts=[TextPart(text(messages) if callable(text) else text)])

    return FunctionModel(model)


def sync_steps(ids: list[str]):
    """The model's side of a sync of messages with these source ids: list, extract all, upsert all."""

    def upserts(messages):
        candidates = [c["candidate_id"] for result in tool_results(messages) for c in result.get("candidates", [])]
        return [("upsert_task", {"candidate_id": c}) for c in candidates]

    return (
        [("list_gmail_messages", {"query": "", "limit": 10})],
        [("extract_action_items", {"text": "", "source_id": source_id}) for source_id in ids],
        upserts,
    )
