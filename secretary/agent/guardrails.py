"""Layer 4 · Agent guardrails: recognize explicit requests and render saved task facts."""

import re
from datetime import date, timedelta

from secretary.config import DEMO_DATE
from secretary.processing.dates import infer_year
from secretary.storage.task_store import period_range

ISO_DATE = r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)"
MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
MONTH_DATE = r"\b(" + "|".join(MONTHS) + r")[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?\b(?:,?\s+(\d{4}))?"
SLASH_DATE = r"(?<![\d/])(\d{1,2})/(\d{1,2})(?:/(\d{4}))?(?![\d/])"
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
WEEKDAY_DATE = r"\b(this|next|last)?\s*(" + "|".join(WEEKDAYS) + r")\b"
# Words a casual message may start with before the request ("yo add ...", "ugh can u ...").
OPENER = r"(?:(?:yo|hey|hi|hello|ok(?:ay)?|um+|uh+|ugh|so|oh|well)[\s,!.]+)*"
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
    r"(?:added|created|confirmed|approved|rejected|cancell?ed|scheduled|completed|deleted|removed|saved|updated|"
    r"changed|moved|sent|emailed)\b"
)
EMAIL_TARGET = r"(?:e-?mails?|mail(?:box)?|inbox|gmail)"
EMAIL_ACTION = (
    r"(?:check|sync|scan|read|import|fetch|pull|search|open|"
    r"look\s+(?:at|through)|go\s+through|see\s+(?:if|whether))"
)
EMAIL_ACTION_FORM = (
    r"(?:check(?:ing)?|sync(?:ing)?|scan(?:ning)?|read(?:ing)?|import(?:ing)?|"
    r"fetch(?:ing)?|pull(?:ing)?|search(?:ing)?|open(?:ing)?|"
    r"look(?:ing)?\s+(?:at|through)|go(?:ing)?\s+through)"
)
TASK_ACTION = r"(?:add|create|put|remind\s+me)(?!-)"  # not "add-on"
TASK_REQUEST = re.compile(
    rf"^{OPENER}(?:(?:please|pls|plz)[\s,]+)?(?:"
    rf"(?:(?:can|could|would|will)\s+(?:you|u)\s+(?:please[\s,]+)?(?:just\s+)?|"
    rf"(?:i(?:['’]d|\s+would)\s+like|i\s+(?:want|need))\s+you\s+to\s+)?{TASK_ACTION}|"
    r"would\s+you\s+mind\s+(?:adding|creating|putting|reminding\s+me))\b",
    re.I,
)
TASK_NEGATION = re.compile(
    rf"\b(?:do\s+not|don['’]?t|never|no\s+need\s+to)\s+(?:please\s+)?{TASK_ACTION}\b", re.I
)


def task_creation_requested(text: str) -> bool:
    """Authorize a chat write for a directive or a request addressed to the agent."""
    message = " ".join(text.split())
    return bool(TASK_REQUEST.match(message) and not TASK_NEGATION.search(message))


def email_sync_requested(text: str) -> bool:
    """Return whether the student clearly asked the app to read email now.

    Mentioning an email action is not consent. Negated requests, how-to
    questions, and statements about what the app can do are rejected. Button
    syncs do not use this check because their empty message is itself an
    explicit UI action.
    """

    message = " ".join(str(text or "").split())
    if not message:
        return False

    action_target = rf"\b{EMAIL_ACTION_FORM}\b[^.?!]{{0,50}}\b{EMAIL_TARGET}\b"
    negated = (
        rf"\b(?:do\s+not|don['’]?t|never|avoid|stop|skip|without|"
        rf"no\s+need\s+to|not\s+now)\b[^.?!]{{0,60}}{action_target}"
    )
    if re.search(negated, message, re.I):
        return False

    informational = (
        rf"\b(?:how|why|when|where)\s+(?:do|can|could|should|would|will)\s+"
        rf"(?:i|we|you|the\s+app)\b[^.?!]{{0,60}}{action_target}|"
        rf"\b(?:tell|show|explain)\s+(?:me\s+)?how\s+to\b[^.?!]{{0,40}}{action_target}|"
        rf"\bwhat\s+happens\s+if\b[^.?!]{{0,50}}{action_target}"
    )
    if re.search(informational, message, re.I):
        return False

    # Short questions about new mail are requests to inspect the mailbox, not
    # mere mentions such as "I saw new emails" or "There are no new emails".
    new_mail_question = (
        rf"(?:^|\b(?:are\s+there|do\s+i\s+have|have\s+i\s+got|did\s+i\s+get)\s+)"
        rf"(?:any\s+)?(?:new|unread)\s+{EMAIL_TARGET}\b"
    )
    if re.search(new_mail_question, message, re.I):
        return True

    direct = rf"(?:^|[.!?;,]\s*|\b(?:and|then|also)\s+)(?:please\s+)?{EMAIL_ACTION}\b[^.?!]{{0,50}}\b{EMAIL_TARGET}\b"
    modal_you = (
        rf"\b(?:can|could|would|will)\s+you\s+(?:please\s+)?(?:mind\s+)?"
        rf"{EMAIL_ACTION_FORM}\b[^.?!]{{0,50}}\b{EMAIL_TARGET}\b"
    )
    first_person_request = (
        rf"\b(?:i(?:'d|\s+would)\s+like|i\s+(?:want|need))\s+you\s+to\s+"
        rf"{EMAIL_ACTION}\b[^.?!]{{0,50}}\b{EMAIL_TARGET}\b|"
        rf"\blet['’]?s\s+{EMAIL_ACTION}\b[^.?!]{{0,50}}\b{EMAIL_TARGET}\b"
    )
    return bool(re.search("|".join((direct, modal_you, first_person_request)), message, re.I))


def explicit_due_date(text: str) -> date | None:
    """Resolve one clear date from the student's own message: 2026-12-11, Dec 11, 12/11, or (next) Friday."""
    dates = named_dates(text)
    return dates.pop() if len(dates) == 1 and None not in dates else None


def named_dates(text: str) -> set[date | None]:
    """Calendar dates, today, tomorrow, and weekdays ("Friday", "next Monday") in the student's message."""
    dates = mentioned_dates(text)
    monday = DEMO_DATE - timedelta(days=DEMO_DATE.weekday())
    if re.search(r"\btoday\b", text, re.I):
        dates.add(DEMO_DATE)
    if re.search(r"\btomorrow\b", text, re.I):
        dates.add(DEMO_DATE + timedelta(days=1))
    if re.search(r"\byesterday\b", text, re.I):
        dates.add(DEMO_DATE - timedelta(days=1))
    for week, weekday in re.findall(WEEKDAY_DATE, text, re.I):
        offset = WEEKDAYS.index(weekday.lower())
        if week.lower() == "next" or (not week and offset < DEMO_DATE.weekday()):
            offset += 7
        elif week.lower() == "last" and offset >= DEMO_DATE.weekday():  # "last Friday": the latest one before today.
            offset -= 7
        dates.add(monday + timedelta(days=offset))
    return dates


def mentioned_dates(text: str) -> set[date | None]:
    """Collect explicit calendar dates in a reply. None marks an impossible date."""
    found: set[date | None] = set()

    def add(year, month, day):
        try:  # Without a year, the nearest one: "Jan 5" written in December is next January.
            found.add(date(int(year), int(month), int(day)) if year else infer_year(int(month), int(day)))
        except ValueError:
            found.add(None)

    for value in re.findall(ISO_DATE, text):
        add(*value.split("-"))
    for month, day, year in re.findall(MONTH_DATE, text, re.I):
        add(year, MONTHS.index(month.lower()) + 1, day)
    for month, day, year in re.findall(SLASH_DATE, text):
        add(year, month, day)
    return found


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
        # "Is my tuition payment due Dec 20?" with "Spring tuition balance" saved for Dec 18: say so first.
        same = [f"{row['title']} · {row['due']}" for row in lookup["dated"] if named & content_words(row["title"])]
        if same:
            lines.append(f"Saved with that name: {', '.join(same)}.")
    if others:
        lines.append(f"No saved task by that name is due that day. Due then: {', '.join(others)}.")
    if unchecked:
        lines.append(f"I only checked {PERIOD_WORDS[lookup['period']]}, which does not include the date you gave. "
                     'Ask "List all my saved tasks" to check every date.')
    return lines, missing or bool(others)


def render_lookup(lookup: dict, message: str = "") -> str:
    """Deterministic answer built only from the retrieve_context result.

    If the student stated a date the saved tasks do not support (a false premise such as "my quiz is
    due Dec 11, right?"), the answer says so first instead of leaving them to notice it in a list.
    """
    lead, contradicted = premise_notes(message, lookup)
    if task := lookup.get("task"):
        due = f"Due {task['due']}" if task["due"] else "No due date saved"
        status = "Completed" if task["completed"] else "Open"
        lines = [f"{task['title']} · {due} · {status}", f"Estimated time: {task['estimate']}"]
        if task["steps"]:
            lines.append("Steps: " + ", ".join(task["steps"]))
        if task["review"]:
            lines.append(f"Needs review: {task['review']}")
        if lookup["similar"]:
            lines.append("Related tasks:")
            for row in lookup["similar"]:
                detail = f" · {row['due']}" if row["due"] else ""
                if row["took_minutes"]:
                    detail += f" · took {row['took_minutes']} min"
                lines.append(f"- {row['title']}{detail}")
        return "\n".join([*lead, *lines])
    if re.search(r"\b(?:overdue|past\s+due|late)\b", message, re.I):  # "Is X still overdue?": answer that first
        late = [f"{row['title']} · {row['due']}" for row in lookup["dated"] if row["due"] < DEMO_DATE.isoformat()]
        lead = [*lead, f"Overdue: {', '.join(late)}." if late else "None of these open tasks is overdue."]
    lines = [f"- {row['title']} · {row['due']}" for row in lookup["dated"]]
    pending = ", ".join(row["title"] for row in lookup["needs_review"])
    head = "Open tasks from your saved list:" if lines else "No open tasks were found for this period."
    # A blank line ends the Markdown list, so these lines are not glued onto its last item.
    tail = ["", f"Needs a due date: {pending}"] if pending else []
    # Suggest adding only when the student named a task ("my chemistry quiz") that is not saved under any
    # name, not for "is anything due Friday?".
    named = content_words(message)
    saved = any(named & content_words(row["title"]) for row in [*lookup["dated"], *lookup["needs_review"]])
    hint = ["", 'To save a new one, say "add ... due YYYY-MM-DD".'] if contradicted and named and not saved else []
    return "\n".join([*lead, head, *lines, *tail, *hint])
