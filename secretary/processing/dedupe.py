"""Layer 2 · Processing: merge repeated notices so each task appears once on the dashboard.

Two records are the same task when their titles match after normalization ("HW 3" = "Homework 3").
A repeated notice is dropped. A notice that moves the deadline ("was moved to"), or gives a clear date
for a task still waiting for one, becomes an update to the saved task instead of a second task.
"""

import re

ALIASES = [
    (r"\bhw\b", "homework"), (r"\bpset\b|\bps\b", "problem set"), (r"\bproj\b", "project"),
    (r"\bassn\b|\basgmt\b", "assignment"), (r"\bmidterm exam\b", "midterm"), (r"\bfinal exam\b", "final"),
]


def title_key(title: str) -> str:
    """Normalized title used to recognize the same task across notices and sources."""
    key = title.casefold()
    for pattern, word in ALIASES:
        key = re.sub(pattern, word, key)
    key = re.sub(r"[#№]", " ", key)
    key = re.sub(r"\b(?:the|a|an|your|our|no\.?)\b", " ", key)
    key = re.sub(r"[^\w$]+", " ", key)
    return " ".join(key.split())


def merge_records(records: list[dict], saved_tasks: list[dict]) -> tuple[list[dict], list[tuple[dict, str]]]:
    """Split a batch into (new records, deadline updates as (saved task, new due date)).

    Records are read in order, so a later notice in the same batch can update an earlier one.
    """
    known = {title_key(task["title"]): dict(task) for task in saved_tasks}
    fresh: list[dict] = []
    updates: dict[str, tuple[dict, str]] = {}
    for record in records:
        key = title_key(record["title"])
        existing = known.get(key)
        if existing is None:
            known[key] = record
            fresh.append(record)
            continue
        if record["due"] is None or record["due"] == existing["due"]:
            continue  # A repeat, or a vaguer version of what is already known.
        if record.get("change") or existing["due"] is None:
            if existing in fresh:  # Not saved yet: just carry the newer date.
                existing["due"] = record["due"]
            else:
                updates[existing["source_id"]] = (existing, record["due"])
                existing = {**existing, "due": record["due"]}
            known[key] = existing
        # A different date without "moved to" is kept as the earlier fact; the student can edit it.
    return fresh, list(updates.values())


def apply_corrections(records: list[dict], corrections: dict[str, dict]) -> list[dict]:
    """Reuse the student's earlier fixes: a notice whose extracted title was renamed or recategorized
    gets the corrected title and category, so it merges with the saved task instead of reappearing.
    The extracted title is kept as source_title so a later fix still finds it.
    """
    corrected = []
    for record in records:
        fix = corrections.get(title_key(record["title"]))
        if fix is None:
            corrected.append(record)
            continue
        corrected.append({
            **record,
            "source_title": record.get("source_title") or record["title"],
            "title": fix["title"] or record["title"],
            "category": fix["category"] or record.get("category", "assignment"),
        })
    return corrected
