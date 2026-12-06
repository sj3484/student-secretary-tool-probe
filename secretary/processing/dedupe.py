"""Layer 2 · Processing: merge repeated notices so each task appears once on the dashboard.

Two records are the same task when their titles match after normalization ("HW 3" = "HW3" = "Homework 3").
A repeated notice is dropped. A notice that moves the deadline ("was moved to"), or gives a clear date
for a task still waiting for one, becomes an update to the saved task instead of a second task.

A different date for the same title is never dropped silently. From the same source (the same sender, or
the sample inbox), the more recent notice wins and the task says its date changed. From another
source it may be a different course's task with the same name ("HW 3"), so both are kept and the new one
is flagged as a possible duplicate. A notice about a saved task that hints at a change without a date
("extended by two days") flags the saved task.
"""

import re

ALIASES = [
    (r"\bhw\b", "homework"), (r"\bpset\b|\bps\b", "problem set"), (r"\bproj\b", "project"),
    (r"\bassn\b|\basgmt\b", "assignment"), (r"\bmidterm exam\b", "midterm"), (r"\bfinal exam\b", "final"),
]


# Words that say a deadline changed. A notice with one of them but no new date flags the saved task.
CHANGE_WORDS = r"\b(?:extend(?:ed|s)?|extension|postpone[ds]?|delay(?:ed|s)?|push(?:ed)? back|moved|rescheduled|changed)\b"


def title_key(title: str) -> str:
    """Normalized title used to recognize the same task across notices and sources."""
    # Letters and digits apart first, so "HW3" reads like "HW 3" and becomes "homework 3".
    key = re.sub(r"(?<=[^\W\d_])(?=\d)|(?<=\d)(?=[^\W\d_])", " ", title.casefold())
    for pattern, word in ALIASES:
        key = re.sub(pattern, word, key)
    key = re.sub(r"[#№]", " ", key)
    key = re.sub(r"\b(?:the|a|an|your|our|no\.?)\b", " ", key)
    key = re.sub(r"[^\w$]+", " ", key)
    return " ".join(key.split())


def sender_address(sender: str | None) -> str:
    """The address in a From header ("Prof. Lee <lee@cs.columbia.edu>" gives "lee@cs.columbia.edu")."""
    match = re.search(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", sender or "")
    return match[0].casefold() if match else ""


def same_source(record: dict, existing: dict) -> bool:
    """Both notices come from one source: the same email sender, or the sample inbox. Two Gmail notices
    without a known sender are not assumed to share one."""
    mine, theirs = sender_address(record.get("source_sender")), sender_address(existing.get("source_sender"))
    if mine or theirs:
        return mine == theirs
    family = record["source_id"].split(":")[0].split("-")[0]
    return family not in ("gmail", "manual") and family == existing["source_id"].split(":")[0].split("-")[0]


def is_newer(record: dict, existing: dict) -> bool:
    """The record's email arrived after the existing task's; unknown times count as newer (read later)."""
    mine, theirs = record.get("source_received"), existing.get("source_received")
    return mine is None or theirs is None or mine > theirs


def add_note(record: dict, note: str) -> dict:
    notes = [n for n in (record.get("review") or "").split("; ") if n and n != note]
    return {**record, "review": "; ".join([*notes, note])}


def merge_records(
    records: list[dict], saved_tasks: list[dict], notes: list[tuple[dict, str]] | None = None
) -> tuple[list[dict], list[tuple[dict, str]]]:
    """Split a batch into (new records, deadline updates as (saved task, new due date)).

    Records are read in order, so a later notice in the same batch can update an earlier one.
    notes, if given, receives (saved task, note) for saved tasks the student should check.
    """
    notes = notes if notes is not None else []
    known: dict[str, list[dict]] = {}
    for task in saved_tasks:
        known.setdefault(title_key(task["title"]), []).append(dict(task))
    fresh: list[dict] = []
    updates: dict[str, tuple[dict, str]] = {}

    def replace(old: dict, new: dict) -> None:
        """Swap a known task for its updated copy (in the batch too, if it is not saved yet)."""
        same = known[title_key(old["title"])]
        same[same.index(old)] = new
        if old in fresh:
            fresh[fresh.index(old)] = new

    def flag(task: dict, note: str) -> None:
        if task in fresh:
            replace(task, add_note(task, note))
        else:
            notes.append((task, note))

    for record in records:
        key = title_key(record["title"])
        matches = known.get(key, [])
        if not matches:
            known[key] = [record]
            fresh.append(record)
            continue
        ours = [task for task in matches if same_source(record, task)]
        if record["due"] is None:
            # A vaguer repeat, unless it hints that the date changed ("extended by two days").
            dated = [task for task in ours or matches if task["due"] is not None]
            if dated and re.search(CHANGE_WORDS, record.get("excerpt") or "", re.I):
                flag(dated[0], f"Date may have changed: “{(record.get('excerpt') or '')[:120]}”; check")
            continue
        if any(task["due"] == record["due"] for task in matches):
            continue  # A repeat.
        undated = [task for task in matches if task["due"] is None]
        if record.get("change") or undated:
            # "Moved to", or a first clear date: update the task this notice is about.
            target, changed = (ours or undated or matches)[0], None
        elif ours:
            target = ours[0]
            if not is_newer(record, target):
                continue  # An older notice from the same source: the newer date stands.
            changed = f"Date changed by a later notice (was {target['due']}); check"
        else:
            # Another source, another date: maybe another course's task with the same name. Keep both.
            other = matches[0]
            origin = (other.get("source_subject") or "another source")[:60]
            record = add_note(record, f"Possible duplicate: “{other['title']}” is due {other['due']} from {origin}; check")
            matches.append(record)
            fresh.append(record)
            continue
        updated = {**target, "due": record["due"]}
        if target in fresh:  # Not saved yet: just carry the newer date.
            replace(target, add_note(updated, changed) if changed else updated)
            continue
        updates[target["source_id"]] = (target, record["due"])
        if changed:
            notes.append((target, changed))
        replace(target, updated)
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
