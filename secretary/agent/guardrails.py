"""Layer 4 · Agent guardrails: recognize explicit requests and render saved task facts."""

import re
from datetime import date, timedelta

from secretary.config import current_date
from secretary.processing.dates import infer_year
from secretary.processing.email_parser import names_task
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
TASK_ACTION = r"(?:add|create|put|remind\s+me)"
TASK_REQUEST = re.compile(
    rf"^(?:please[\s,]+)?(?:"
    rf"(?:(?:can|could|would|will)\s+you\s+(?:please[\s,]+)?|"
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


# Changes to saved tasks that chat cannot make; the student makes them in the Tasks tab.
CHANGE_PREFIX = (
    r"^(?:please[\s,]+)?(?:(?:can|could|would|will)\s+(?:you|u)\s+(?:please\s+)?|"
    r"i(?:['’]d|\s+would)\s+like\s+(?:you\s+)?to\s+|i\s+(?:want|need)\s+(?:you\s+)?to\s+|help\s+me\s+)?"
)
CHANGE_VERBS = {
    "delete": "open the task's ⋯ menu in the Tasks tab and choose Delete task",
    "remove": "open the task's ⋯ menu in the Tasks tab and choose Delete task",
    "erase": "open the task's ⋯ menu in the Tasks tab and choose Delete task",
    "rename": "open the task's ⋯ menu in the Tasks tab and use Correct",
    "edit": "open the task's ⋯ menu in the Tasks tab: Details sets the due date, Correct fixes the title",
    "modify": "open the task's ⋯ menu in the Tasks tab: Details sets the due date, Correct fixes the title",
    "change": "open the task's ⋯ menu in the Tasks tab: Details sets the due date, Correct fixes the title",
    "update": "open the task's ⋯ menu in the Tasks tab: Details sets the due date, Correct fixes the title",
    "move": "open the task's ⋯ menu in the Tasks tab and set a new due date",
    "postpone": "open the task's ⋯ menu in the Tasks tab and set a new due date",
    "switch": "open the task's ⋯ menu in the Tasks tab and set a new due date or title",
    "swap": "open the task's ⋯ menu in the Tasks tab and set a new due date or title",
    "mark": "tick the checkbox next to the task in the Tasks tab",
    "complete": "tick the checkbox next to the task in the Tasks tab",
    "finish": "tick the checkbox next to the task in the Tasks tab",
    "merge": "open the task's ⋯ menu in the Tasks tab and answer Same task or Different task",
    "undo": "make the change again in the Tasks tab",
}
CHANGE_REQUEST = re.compile(CHANGE_PREFIX + r"(" + "|".join(CHANGE_VERBS) + r")\b", re.I)
CAPABILITIES = "In chat I can add a task, answer questions about your tasks, check your email, and draft a study plan."


def unsupported_change(text: str) -> str | None:
    """The reply to a request to change saved tasks in a way chat does not support, or None.

    Plan changes ("move my study block") and email requests go to the agent as before."""
    message = " ".join(text.split())
    match = CHANGE_REQUEST.match(message)
    if not match or re.search(r"\b(?:plans?|study|sessions?|blocks?|e-?mails?|inbox|gmail)\b", message, re.I):
        return None
    verb = match[1].lower()
    action = {"mark": "mark tasks done", "complete": "mark tasks done", "finish": "mark tasks done",
              "undo": "undo changes", "switch": "change tasks", "swap": "change tasks"}.get(verb, f"{verb} tasks")
    return f"Chat can't {action} yet. To do it yourself, {CHANGE_VERBS[verb]}. {CAPABILITIES}"


# The student takes back what they just asked ("add HW due Dec 9, actually forget it", "plan tomorrow for
# 2 hours, actually I am not free"). Nothing is written.
RETRACTION = re.compile(
    r"\b(?:forget (?:it|that|about it)|never\s?mind|nvm|scratch that|cancel that|ignore that|don['’]?t bother|"
    r"actually,?\s+(?:no[.!]?$|don['’]?t\s+(?:add|plan|do)|do not\s+(?:add|plan|do))|"
    # "I'm busy" alone takes the request back; "busy on Sunday morning" is a constraint, not a refusal.
    r"i(?:['’]m| am)\s+(?:actually\s+)?(?:not free|not available|busy)\b(?!\s+(?:on|in|at|from|until|till|before|after|"
    r"this|next|during|between|until|\w+day|morning|afternoon|evening|tonight|tomorrow|today)\b)|"
    r"i\s+(?:can['’]?t|cannot)\s+(?:make it|do it))",
    re.I,
)


def retracted(text: str) -> bool:
    """The message takes back a request it made (or a pending one): see RETRACTION."""
    return bool(RETRACTION.search(" ".join(text.split())))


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


# Due dates a student types that the other patterns miss: today, tonight, tomorrow, the day after
# tomorrow, and a dotted month.day after "due/by/on" ("due 12.9"; a bare "3.5" may be a version or a score).
RELATIVE_DAY = r"\b(?:(?:the\s+)?day\s+after\s+tomorrow|tomorrow|tonight|today)\b(?!['’]s)"
DOT_DATE = r"(?:\b(?:due|by|on|before)\s+|^\s*)(\d{1,2})\.(\d{1,2})(?![\d.])"
RELATIVE_OFFSETS = {"today": 0, "tonight": 0, "tomorrow": 1}


def explicit_due_date(text: str) -> date | None:
    """Resolve one clear date from the student's own message: 2026-12-11, Dec 11, 12/11, due 12.11,
    (next) Friday, today, tonight, tomorrow, or the day after tomorrow."""
    dates = named_dates(text)
    for word in re.findall(RELATIVE_DAY, text, re.I):
        word = word.lower()
        dates.add(current_date() + timedelta(days=RELATIVE_OFFSETS.get(word, 2)))
    for month, day in re.findall(DOT_DATE, text, re.I):
        try:
            dates.add(infer_year(int(month), int(day)))
        except ValueError:
            dates.add(None)
    return dates.pop() if len(dates) == 1 and None not in dates else None


# Clauses of a message that adds several tasks ("HW due Dec 9 and Quiz due Dec 11"). A comma before a
# year ("Dec 9, 2026") does not split.
CLAUSE_SPLIT = r"\s*(?:[;]|,(?!\s*\d{4}\b)|\band\b|\balso\b|\bplus\b)\s*"


def due_for(title: str, message: str) -> date | None:
    """The due date the student gave for this one task.

    Its own clause's date ("HW due Dec 9 and Quiz due Dec 11" → Dec 9 for HW). A clause without a date
    shares the first date after it ("HW and Quiz due Dec 11" → both Dec 11), never one before it, which
    belongs to another task. A title the clauses do not name falls back to the whole message."""
    clauses = [part for part in re.split(CLAUSE_SPLIT, message, flags=re.I) if part.strip()]
    own = next((index for index, clause in enumerate(clauses) if names_task(title, clause)), None)
    if own is None or len(clauses) == 1:
        return explicit_due_date(message)
    for clause in clauses[own:]:
        if named_dates(clause) or re.search(RELATIVE_DAY, clause, re.I) or re.search(DOT_DATE, clause, re.I):
            return explicit_due_date(clause)
    return None


def named_dates(text: str) -> set[date | None]:
    """Calendar dates and weekdays ("Friday", "next Monday") in the student's message."""
    dates = mentioned_dates(text)
    monday = current_date() - timedelta(days=current_date().weekday())
    for week, weekday in re.findall(WEEKDAY_DATE, text, re.I):
        offset = WEEKDAYS.index(weekday.lower())
        if week.lower() == "next" or (not week and offset < current_date().weekday()):
            offset += 7
        dates.add(monday + timedelta(days=offset))
    return dates


def mentioned_dates(text: str) -> set[date | None]:
    """Collect explicit calendar dates in a reply. None marks an impossible date."""
    found: set[date | None] = set()

    def add(year, month, day):
        try:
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


def asks_completed(message: str) -> bool:
    """'Show completed tasks', 'what have I finished?'; not 'what is not done yet?'."""
    return bool(re.search(r"\b(?:completed|finished|done)\b", message, re.I)) and not re.search(
        r"\b(?:not|un\w+|still|left|open|remaining|yet|need to|have to)\b", message, re.I)


def asked_day(message: str, lookup: dict) -> date | None:
    """The one day a question about deadlines names ("which tasks are due Dec 9?", "anything due
    tomorrow?"), if the lookup's period covers it."""
    if not re.search(r"\b(?:due|deadlines?)\b", message, re.I):
        return None
    day = explicit_due_date(message)
    window = period_range(lookup["period"]) if lookup["period"] in PERIOD_WORDS else None
    return day if day is not None and (window is None or window[0] <= day < window[1]) else None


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
    if asks_completed(message):
        done = [f"- {row['title']}" + (f" · {row['due']}" if row["due"] else "") for row in lookup.get("completed", [])]
        return "\n".join(["Completed tasks:", *done] if done else ["No completed tasks were found for this period."])
    named = content_words(message)
    day = asked_day(message, lookup)
    if day is not None and not named:  # "Which tasks are due Dec 9?": that day only.
        rows = [f"- {row['title']} · {row['due']}" for row in lookup["dated"] if row["due"] == day.isoformat()]
        if rows:
            return "\n".join([f"Due {day.isoformat()}:", *rows])
    lines = [f"- {row['title']} · {row['due']}" for row in lookup["dated"]]
    pending = ", ".join(row["title"] for row in lookup["needs_review"])
    head = "Open tasks from your saved list:" if lines else "No open tasks were found for this period."
    if re.search(r"\bhow many\b", message, re.I):
        count = len(lookup["dated"]) + len(lookup["needs_review"])
        head = (f"You have {count} open task{'s' if count != 1 else ''}"
                + (f" ({len(lookup['needs_review'])} without a due date)" if lookup["needs_review"] else "")
                + (":" if count else "."))
    # A blank line ends the Markdown list, so these lines are not glued onto its last item.
    tail = ["", f"Needs a due date: {pending}"] if pending else []
    # Suggest adding only when the student named a task ("my chemistry quiz") that is not saved under any
    # name, not for "is anything due Friday?".
    saved = any(named & content_words(row["title"]) for row in [*lookup["dated"], *lookup["needs_review"]])
    hint = ["", 'To save a new one, say "add ... due YYYY-MM-DD".'] if contradicted and named and not saved else []
    return "\n".join([*lead, head, *lines, *tail, *hint])
