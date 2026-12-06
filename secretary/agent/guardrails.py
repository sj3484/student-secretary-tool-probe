"""Layer 4 · Agent guardrails: read dates from the student's message and check the model's answer.

The answer check returns a free-text lookup only if every date in it came from
retrieve_context and it does not claim a write. Otherwise the reply is rebuilt from data.
"""

import re
from datetime import date, timedelta

from secretary.config import DEMO_DATE
from secretary.storage.task_store import period_range

ISO_DATE = r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)"
MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
MONTH_DATE = r"\b(" + "|".join(MONTHS) + r")[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?\b(?:,?\s+(\d{4}))?"
SLASH_DATE = r"(?<![\d/])(\d{1,2})/(\d{1,2})(?:/(\d{4}))?(?![\d/])"
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
WEEKDAY_DATE = r"\b(this|next)?\s*(" + "|".join(WEEKDAYS) + r")\b"
PERIOD_WORDS = {"today": "today", "this_week": "this week", "next_week": "next week", "this_month": "this month"}
# Words that say nothing about which task the student means.
FILLER = frozenset(
    "what which when where that this there they them their about have need still really sure right isnt doesnt "
    "arent wasnt dont also just your mine should would could will thats theres anything something everything "
    "nothing task tasks item items deadline deadlines date dates due saved open list hand submit turn week "
    "weeks month today tomorrow next last before after".split()
)
STATE_CLAIM = (
    r"\b(?:i(?:'ve| have)?|has been|have been|was|were|is now|are now)\s+"
    r"(?:added|created|confirmed|scheduled|completed|deleted)\b"
)


def explicit_due_date(text: str) -> date | None:
    """Resolve one clear date from the student's own message: 2026-12-11, Dec 11, 12/11, or (next) Friday."""
    dates = named_dates(text)
    return dates.pop() if len(dates) == 1 and None not in dates else None


def named_dates(text: str) -> set[date | None]:
    """Calendar dates and weekdays ("Friday", "next Monday") in the student's message."""
    dates = mentioned_dates(text)
    monday = DEMO_DATE - timedelta(days=DEMO_DATE.weekday())
    for week, weekday in re.findall(WEEKDAY_DATE, text, re.I):
        offset = WEEKDAYS.index(weekday.lower())
        if week.lower() == "next" or (not week and offset < DEMO_DATE.weekday()):
            offset += 7
        dates.add(monday + timedelta(days=offset))
    return dates


def mentioned_dates(text: str) -> set[date | None]:
    """Collect explicit calendar dates in a reply. None marks an impossible date."""
    found: set[date | None] = set()

    def add(year, month, day):
        try:
            found.add(date(int(year or DEMO_DATE.year), int(month), int(day)))
        except ValueError:
            found.add(None)

    for value in re.findall(ISO_DATE, text):
        add(*value.split("-"))
    for month, day, year in re.findall(MONTH_DATE, text, re.I):
        add(year, MONTHS.index(month.lower()) + 1, day)
    for month, day, year in re.findall(SLASH_DATE, text):
        add(year, month, day)
    return found


def period_bounds(period: str) -> set[date]:
    """First and last day of the requested period, which an answer may restate."""
    window = period_range(period) if period in PERIOD_WORDS else None
    return {window[0], window[1] - timedelta(days=1)} if window else set()


def content_words(text: str) -> set[str]:
    """Words that name a task: "chemistry", "quiz", "algebra"; not dates, weekdays, or filler."""
    words = {word.rstrip("s") for word in re.findall(r"[a-z]+", text.lower().replace("'", "")) if len(word) >= 4}
    calendar = {name.rstrip("s") for name in WEEKDAYS} | set(MONTHS)
    return {w for w in words if w not in FILLER and w[:3] not in calendar and w not in calendar}


def premise_notes(message: str, lookup: dict) -> tuple[list[str], bool]:
    """Lines that answer a date the student stated ("my quiz is due Dec 11, right?") from the lookup.

    The second value is True when the saved data contradicts the student: no saved open task is due
    on a date they named inside the period the lookup covered, or the tasks due that day are not the
    one they named. A date outside the period is reported as not checked, never as missing. The lines
    do not repeat the student's date, so the reply states only dates that are saved.
    """
    window = period_range(lookup["period"]) if lookup["period"] in PERIOD_WORDS else None
    due_on: dict[date, list[str]] = {}
    for row in lookup["dated"]:
        due_on.setdefault(date.fromisoformat(row["due"]), []).append(row["title"])
    named = content_words(message)
    missing, others, unchecked = False, [], False
    for day in sorted(day for day in named_dates(message) if day is not None):
        if window and not window[0] <= day < window[1]:
            unchecked = True
        elif day not in due_on:
            missing = True
        elif named and not any(named & content_words(title) for title in due_on[day]):
            others += [f"{title} · {day.isoformat()}" for title in due_on[day]]
    lines = []
    if missing:
        lines.append("None of your saved open tasks is due on the date you gave.")
    if others:
        lines.append(f"No saved task by that name is due that day. Due then: {', '.join(others)}.")
    if unchecked:
        lines.append(f"I only checked {PERIOD_WORDS[lookup['period']]}, which does not include the date you gave. "
                     'Ask "List all my saved tasks" to check every date.')
    return lines, missing or bool(others)


def grounded_lookup(text: str, lookup: dict) -> bool:
    """A lookup answer may only state dates returned by retrieve_context and may not claim a write."""
    allowed = {date.fromisoformat(row["due"]) for row in lookup["dated"]} | {DEMO_DATE}
    allowed |= period_bounds(lookup["period"])
    return mentioned_dates(text) <= allowed and not re.search(STATE_CLAIM, text, re.I)


def render_lookup(lookup: dict, message: str = "") -> str:
    """Deterministic answer built only from the retrieve_context result.

    If the student stated a date the saved tasks do not support (a false premise such as "my quiz is
    due Dec 11, right?"), the answer says so first instead of leaving them to notice it in a list.
    """
    lead, contradicted = premise_notes(message, lookup)
    lines = [f"- {row['title']} · {row['due']}" for row in lookup["dated"]]
    pending = ", ".join(row["title"] for row in lookup["needs_review"])
    head = "Open tasks from your saved list:" if lines else "No open tasks were found for this period."
    tail = [f"Needs a due date: {pending}"] if pending else []
    # Suggest adding only when the student named a task ("my chemistry quiz"), not for "is anything due Friday?".
    hint = ['To save a new one, say "add ... due YYYY-MM-DD".'] if contradicted and content_words(message) else []
    return "\n".join([*lead, head, *lines, *tail, *hint])
