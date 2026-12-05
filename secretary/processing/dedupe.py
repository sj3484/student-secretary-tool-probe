"""Layer 2 · Processing: drop records that are already saved under another source."""


def new_records(records: list[dict], saved_tasks: list[dict]) -> list[dict]:
    """Keep records whose title and due date are not saved yet and not repeated in this batch."""
    seen = {(task["title"].casefold(), task["due"]) for task in saved_tasks}
    fresh = []
    for record in records:
        key = (record["title"].casefold(), record["due"])
        if key not in seen:
            seen.add(key)
            fresh.append(record)
    return fresh
