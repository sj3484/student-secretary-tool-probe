"""Layer 4 · Agent planner: deterministic study scheduling, earliest deadline first.

The agent's build_plan tool calls this code with a horizon and the student's own time budget. This
code builds the blocks over the horizon's days and saves a draft with a snapshot of what it used:

- Each task is scheduled using its estimate.
- The estimate is the student's own, else learned from how long finished tasks of the
  same category took, else the default task length.
- Protected times from the student's preferences are never used; a block that would
  cross one is split around it. A unit that only partly fits is scheduled in part.
"""

import re
from datetime import date, datetime, time, timedelta
from pathlib import Path

from statistics import median

from secretary.config import (
    current_date,
    current_time,
    MAX_DAILY_STUDY_MINUTES,
    MIN_SESSION_MINUTES,
    PARTS_OF_DAY,
)
from secretary.config import STUDY_CATEGORIES
from secretary.processing.dates import day_name, month_name, resolve_weekday
from secretary.storage.task_store import (
    confirmed_plans,
    get_plan,
    latest_plan,
    list_tasks,
    plan_overlaps,
    planning_inputs,
    save_plan_draft,
)

MIN_BLOCK_MINUTES = 30  # A unit is not split into a piece shorter than this (shorter units fit whole).
LEARN_FROM = 2  # Finished tasks with a recorded time needed before an estimate is learned.
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


ENGLISH_NUMBER = {"an": 1, "a": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
                  "eight": 8, "nine": 9, "ten": 10, "a couple of": 2, "couple of": 2, "a few": 3}
HOURS = (
    r"(\d+(?:\.\d+)?|\b(?:a couple of|couple of|a few|an|a|one|two|three|four|five|six|"
    r"seven|eight|nine|ten))\s*(?:hours?|hrs?|h(?=\d|\b))(\s+and a half)?"
)
MINUTES = r"(\d+)\s*(?:minutes?|mins?)"
# Minutes added to an hour amount: "2 hours and 30 minutes", "2 hrs 15 mins", "1h30".
EXTRA_MINUTES = r"\s*(?:and\s+)?(\d{1,2})\s*(?:minutes?|mins?)\b"
ATTACHED_MINUTES = r"(\d{2})(?:m\b|mins?\b|\b)"

# A time of day: "10:00", "9am", "9 a.m.", "9:30 pm". A bare number ("2") is not one.
MERIDIEM = r"(a\.?\s?m\b\.?|p\.?\s?m\b\.?)"
TIME_OF_DAY = r"(\d{1,2})(?::([0-5]\d))?\s*" + MERIDIEM + "?"
TIME_RANGE = re.compile(
    r"(?<![\d:.])(?:between\s+)?" + TIME_OF_DAY + r"\s*(?:to|-|–|until|till|and)\s*" + TIME_OF_DAY + r"(?![\d:])",
    re.I,
)
ONE_TIME = re.compile(r"(?<![\d:.])" + TIME_OF_DAY + r"(?![\d:])", re.I)
# A time the session must end by: "done before 5pm", "I must leave by 6pm", "no later than 21:00".
# "Not before 10am" is a start time, so a negated "before" is not one.
END_TIME = re.compile(r"\b(?<!not )(?:before|by|until|till|til|no later than)\s+(?:" + TIME_OF_DAY + r"(?![\d:])|(noon))", re.I)


def clock_minutes(hour: str, minute: str | None, meridiem: str | None) -> int | None:
    """Minutes after midnight for 9, 9:30, 9am, or 9:30 p.m.; None when it is not a time of day."""
    hour, minute = int(hour), int(minute or 0)
    if meridiem:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if meridiem.lower().startswith("p") else 0)
    return hour * 60 + minute if hour <= 23 else None


def read_clock(text: str) -> tuple[int | None, int | None, int | None]:
    """(start, session length, end), in minutes, from a time of day ("from 9am"), a range ("10:00 to
    12:00", "2-4pm", "between 1 and 3pm"), or a time to finish by ("done before 5pm"). Numbers without a
    colon or am/pm on either side are not read as times."""
    for match in TIME_RANGE.finditer(text):
        if " and" in match[0].lower() and not match[0].lower().startswith("between"):
            continue  # "and" joins a range only after "between": "2 hours and 30 minutes" is not one.
        hour1, minute1, meridiem1, hour2, minute2, meridiem2 = match.groups()
        if not (minute1 or meridiem1 or minute2 or meridiem2):
            continue
        start = clock_minutes(hour1, minute1, meridiem1 or meridiem2)  # "2-4pm": the start is pm too
        end = clock_minutes(hour2, minute2, meridiem2 or meridiem1)
        if start is not None and end is not None and start >= end and meridiem2 and not meridiem1:
            start = clock_minutes(hour1, minute1, None)  # "11 to 1pm": the start is 11:00
        if start is not None and end is not None and end > start:
            return start, end - start, None
    finish, finish_span = None, None
    if match := END_TIME.search(text):
        hour, minute, meridiem, noon = match.groups()
        finish = 12 * 60 if noon else clock_minutes(hour, minute, meridiem) if (minute or meridiem) else None
        if finish is not None:
            finish_span = match.span()
    for match in ONE_TIME.finditer(text):
        if finish_span and finish_span[0] <= match.start() < finish_span[1]:
            continue  # The time to finish by is not a start time.
        hour, minute, meridiem = match.groups()
        if (minute or meridiem) and (value := clock_minutes(hour, minute, meridiem)) is not None:
            return value, None, finish
    noon = re.search(r"\bnoon\b", text)
    if noon and not (finish_span and finish_span[0] <= noon.start() < finish_span[1]):
        return 12 * 60, None, finish
    return None, None, finish


def parse_availability(text: str) -> dict | None:
    """Read a time budget such as "2 hours", "90 minutes", "all day", "Sunday afternoon", "from 9am", or
    "10:00 to 12:00" from the student's own words.

    Returns build_plan arguments, or None when the text gives no amount of time.
    """
    lowered = text.lower()
    part_of_day = next(
        ((minutes, start) for pattern, minutes, start in PARTS_OF_DAY if re.search(pattern, lowered)), None
    )
    start = part_of_day[1] if part_of_day else None
    clock_start, clock_span, finish = read_clock(lowered)
    stated = True  # Whether the student gave an amount of time rather than a part of the day.
    if re.search(r"\bhalf an hour\b", lowered):
        minutes = 30
    elif match := re.search(HOURS, lowered):
        amount = ENGLISH_NUMBER.get(match[1]) or float(match[1])
        minutes = round((amount + (0.5 if match[2] else 0)) * 60)
        rest = lowered[match.end():]
        extra = re.match(EXTRA_MINUTES, rest) or (re.match(ATTACHED_MINUTES, rest) if match[0].endswith("h") else None)
        if extra and not match[2]:
            minutes += int(extra[1])
    elif match := re.search(MINUTES, lowered):
        minutes = int(match[1])
    elif clock_span:
        minutes = clock_span
    elif part_of_day:
        minutes, stated = part_of_day[0], False
    elif finish is not None and clock_start is not None and finish > clock_start:
        minutes = finish - clock_start  # "from 1pm, done by 5pm"
    else:
        return None
    if re.search(r"(?<![\w:])[-−]\s*\d+(?:\.\d+)?\s*(?:hours?|hrs?|h\b|minutes?|mins?)", lowered):
        minutes = -abs(minutes)  # "-2 hours" is refused, not read as 2 hours.
    if finish is not None:
        # The session ends by this time: start early enough, or shorten a part of the day to fit.
        begin = clock_start if clock_start is not None else None
        if begin is None and not stated and start is not None:
            begin = int(start[:2]) * 60 + int(start[3:])
        if begin is not None and finish > begin:
            minutes = min(minutes, finish - begin)
            clock_start = begin
        elif begin is None and finish - minutes >= 0:
            clock_start = finish - minutes
    if clock_start is not None:
        start = f"{clock_start // 60:02d}:{clock_start % 60:02d}"
    saturday = re.search(r"\bsat(?:urday)?\b", lowered)
    sunday = re.search(r"\bsun(?:day)?\b", lowered)
    day = "weekend" if saturday and sunday else "sunday" if sunday else "saturday" if saturday else None
    return {"available_minutes": minutes, "day": day, "start_time": start}


def invalid(reason: str) -> dict:
    """The time budget failed one check; say which one."""
    return {"status": "invalid_availability", "reason": reason}


def estimate(task: dict, history: list[dict], preferences: dict) -> tuple[int, str]:
    """(minutes, where the number came from) for one task."""
    if task.get("estimate_minutes"):
        return task["estimate_minutes"], "your estimate"
    times = [row["actual_minutes"] for row in history if row["category"] == task.get("category", "assignment")]
    if len(times) >= LEARN_FROM:
        learned = max(MIN_BLOCK_MINUTES, min(240, round(median(times) / 15) * 15))
        return learned, f"learned from {len(times)} finished tasks"
    return preferences["default_task_minutes"], "default"


def protected_windows(preferences: dict, day: date) -> list[dict]:
    """Protected times that apply on this date."""
    name = WEEKDAYS[day.weekday()]
    applies = {
        "every day": True, "weekdays": day.weekday() < 5, "weekends": day.weekday() >= 5,
    }
    return sorted(
        (window for window in preferences["protected"] if applies.get(window["days"], window["days"] == name)),
        key=lambda window: window["start"],
    )


def free_intervals(start: datetime, end: datetime, windows: list[dict]) -> list[list[datetime]]:
    """The session minus protected times."""
    free = [[start, end]]
    for window in windows:
        blocked_start = datetime.combine(start.date(), time.fromisoformat(window["start"]))
        blocked_end = datetime.combine(start.date(), time.fromisoformat(window["end"]))
        next_free = []
        for low, high in free:
            if blocked_end <= low or blocked_start >= high:
                next_free.append([low, high])
                continue
            if low < blocked_start:
                next_free.append([low, blocked_start])
            if blocked_end < high:
                next_free.append([blocked_end, high])
        free = next_free
    return free


def place(
    free: list[list[datetime]], minutes: int, smallest: int | None = None
) -> tuple[list[tuple[datetime, datetime]], int]:
    """Take time for one unit from the front of the free intervals. Returns (pieces, minutes left over).

    `smallest` is the shortest piece allowed: the whole unit when it is shorter than MIN_BLOCK_MINUTES,
    otherwise MIN_BLOCK_MINUTES. A split leaves at least that much for the next piece, so a 40-minute
    unit is never cut into 35 + 5; a remainder too short to be its own piece stays unscheduled.
    """
    smallest = smallest or min(MIN_BLOCK_MINUTES, minutes)
    pieces = []
    remaining = minutes
    while remaining >= smallest and free:
        low, high = free[0]
        available = int((high - low).total_seconds() // 60)
        if available < smallest:
            free.pop(0)  # Too short to use; the gap stays free.
            continue
        take = min(available, remaining)
        if take < remaining and remaining - take < smallest:
            take = remaining - smallest  # Leave a usable piece for later.
            if take < smallest:
                later = any((h - l).total_seconds() // 60 >= remaining for l, h in free[1:])
                if later:
                    free.pop(0)  # The unit fits whole further on; this gap stays free.
                    continue
                take = available  # Nothing better is left: schedule what fits.
        pieces.append((low, low + timedelta(minutes=take)))
        remaining -= take
        free[0][0] = low + timedelta(minutes=take)
        if free[0][0] >= high:
            free.pop(0)
    return pieces, remaining


DAY_NAMES = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
DAY_PATTERN = r"mon(?:day)?|tue(?:s(?:day)?)?|wed(?:nesday)?|thu(?:rs(?:day)?)?|fri(?:day)?|sat(?:urday)?|sun(?:day)?"
QUALIFIED_WEEKDAY = r"(?:(this|next|last)\s+)?(" + DAY_PATTERN + r")"
HORIZONS = ("today", "tomorrow", *DAY_NAMES, "weekend", "weekdays", "week", "next week")
# A plan request that names no day covers the next 7 days, weekdays included; the planner fills the
# earliest days first, so "plan 2 hours" starts as soon as possible.
DEFAULT_HORIZON = "week"
COUNTS = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "a few": 3, "few": 3, "couple of": 2}


def day_list(days: list[date]) -> str:
    """Several days as one horizon string ("2026-12-08,2026-12-10"), read back by horizon_days."""
    return ",".join(day.isoformat() for day in sorted(set(days)))


# A clause that says when the student cannot study: "I'm busy Thursday", "except Friday", "not on Sunday".
BUSY = (r"\b(?:busy|not free|not available|unavailable|except|but not|not on|no time|"
        r"can['’]?t (?:study|do it|make it)|cannot (?:study|do it|make it))\b[^.;!?]*")


def relative_days(text: str) -> str:
    """Write "the day after tomorrow" (and "tomorrow ... and the day after") as dates."""
    today = current_date()
    text = re.sub(r"\b(?:the\s+)?day\s+after\s+tomorrow\b", (today + timedelta(days=2)).isoformat(), text, flags=re.I)
    if re.search(r"\btomorrow\b", text, re.I):
        text = re.sub(r"\bthe\s+day\s+after\b", (today + timedelta(days=2)).isoformat(), text, flags=re.I)
    return text


def requested_horizon(text: str) -> str | None:
    """Read the student's requested days independently of their available time, leaving out days the
    student says they are busy ("Plan Wednesday 2 hours. I'm busy Thursday" → Wednesday only)."""
    text = relative_days(text.casefold())
    busy = [match.group() for match in re.finditer(BUSY, text)]
    horizon = days_named(re.sub(BUSY, " ", text))
    if not busy:
        return horizon
    excluded = set()
    for clause in busy:
        named = days_named(clause)
        excluded |= set(horizon_days(named) or []) if named else set()
    if not excluded:
        return horizon
    days = [day for day in (horizon_days(horizon) or []) if day not in excluded]
    return day_list(days) if days else horizon


def days_named(text: str) -> str | None:
    """The days a planning request names, as a horizon string (see horizon_days).

    Use the project's existing date provider through horizon_days('today'); do not introduce
    another reference clock. Restrict mixed requests to the planning clause when one is present.
    """
    clauses = list(re.finditer(r"\b(?:plan|schedule|replan|reschedule)\b", text))
    if clauses:
        # A date can precede the request: "Saturday afternoon, can you plan my studying?"
        # Prefer a day in the planning clause; otherwise read the full student message.
        after = days_named(text[clauses[-1].end():])
        if after is not None:
            return after
    today = horizon_days("today")[0]
    months = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
    found: list[tuple[str, str]] = []  # (ISO day, the name to return when it is the only one)
    for match in re.finditer(r"(?<!\d)(\d{4}-\d{2}-\d{2})(?!\d)", text):
        found.append((match[1], match[1]))
    # 12/10 anywhere; a dotted 12.10 only after "on", "for" or "by" ("from 10.30" is a time, not October 30).
    slashed = r"(?<![\d./-])(\d{1,2})/(\d{1,2})(?:/(\d{4}))?(?![\d./:]|\s*(?:hours?|hrs?|h\b))"
    dotted = r"\b(?:on|for|by)\s+(\d{1,2})\.(\d{1,2})(?:\.(\d{4}))?(?![\d./:]|\s*(?:hours?|hrs?|h\b))"
    named = r"\b(" + "|".join(months) + r")[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(\d{4}))?\b"
    for pattern, is_named in ((slashed, False), (dotted, False), (named, True)):
        for match in re.finditer(pattern, text):
            month = months.index(match[1]) + 1 if is_named else int(match[1])
            # Keep an impossible or past date explicit so validation rejects it instead of using a weekend.
            day = f"{int(match[3] or today.year):04d}-{month:02d}-{int(match[2]):02d}"
            found.append((day, day))
    if re.search(r"\btomorrow\b", text):
        found.append(((today + timedelta(days=1)).isoformat(), "tomorrow"))
    if re.search(r"\b(?:today|tonight)\b", text):
        found.append((today.isoformat(), "today"))
    if re.search(r"\byesterday\b", text):
        found.append(((today - timedelta(days=1)).isoformat(),) * 2)
    # "tomorrow and Sunday", "Monday and today": a weekday joined to a named day counts too. A weekday
    # elsewhere ("Plan tomorrow. My exam is Monday") still does not.
    joined = r"\b(?:today|tonight|tomorrow|yesterday|\d{4}-\d{2}-\d{2})(?:'s)?\s*(?:,|and|&|or)\s*(?:on\s+)?"
    for pattern in (joined + QUALIFIED_WEEKDAY + r"\b",
                    r"\b" + QUALIFIED_WEEKDAY + r"(?:'s)?\s*(?:,|and|&|or)\s*(?=(?:today|tonight|tomorrow|yesterday)\b)"):
        for match in re.finditer(pattern, text):
            day = resolve_weekday(today, WEEKDAYS.index(match[2][:3]), match[1] or "")
            found.append((day.isoformat(),) * 2)
    distinct = sorted({day for day, _ in found})
    if len(distinct) > 1:  # "Plan Dec 25 and Dec 26": both days
        return ",".join(distinct)
    if found:
        return found[0][1]
    # "the next 3 days", "next few days"
    if count := re.search(r"\bnext\s+(\d|" + "|".join(COUNTS) + r")\s+days\b", text):
        n = int(count[1]) if count[1].isdigit() else COUNTS[count[1]]
        return day_list([today + timedelta(days=offset) for offset in range(max(1, min(n, 14)))])
    # "Monday to Wednesday", "tue-thu"
    span = re.search(r"\b" + QUALIFIED_WEEKDAY + r"\s*(?:to|through|thru|until|till|-|–)\s*(" + DAY_PATTERN + r")\b", text)
    if span:
        first = resolve_weekday(today, WEEKDAYS.index(span[2][:3]), span[1] or "")
        length = (WEEKDAYS.index(span[3][:3]) - first.weekday()) % 7 + 1
        return day_list([first + timedelta(days=offset) for offset in range(length)])
    weekdays = {(week or "", WEEKDAYS.index(day[:3]))
                for week, day in re.findall(r"\b" + QUALIFIED_WEEKDAY + r"\b", text)}
    if weekdays == {("", 5), ("", 6)}:
        return "weekend"
    if len(weekdays) == 1:
        week, weekday = next(iter(weekdays))
        return f"{week} {DAY_NAMES[weekday]}".strip()
    if weekdays:
        return day_list([resolve_weekday(today, weekday, week) for week, weekday in weekdays])
    if re.search(r"\bweekend\b", text):
        return "weekend"
    if re.search(r"\bweekdays?\b", text):
        return "weekdays"
    if re.search(r"\bnext week\b", text):
        return "next week"
    if re.search(r"\b(?:this week|next 7 days|week)\b", text):
        return "week"
    return None


def horizon_days(horizon: str | None) -> list[date] | None:
    """Resolve any weekday, today/tomorrow, weekend, weekdays, next 7 days, next week, an ISO date, or
    several ISO dates separated by commas. No horizon means the next 7 days.

    A bare weekday means its next occurrence including today; 'this' and 'next' name calendar weeks.
    """
    name = (horizon or DEFAULT_HORIZON).strip().lower().replace("next 7 days", "week")
    today = current_date()
    weekday = re.fullmatch(QUALIFIED_WEEKDAY, name)
    if weekday:
        return [resolve_weekday(today, WEEKDAYS.index(weekday[2][:3]), weekday[1] or "")]
    name = name.removeprefix("this ")
    monday = today - timedelta(days=today.weekday())
    # On a Saturday or Sunday, "weekdays" means the coming Monday to Friday.
    weekdays_from = monday if today.weekday() < 5 else monday + timedelta(days=7)
    fixed = {
        "today": [today],
        "tomorrow": [today + timedelta(days=1)],
        "weekend": [monday + timedelta(days=5), monday + timedelta(days=6)],
        "weekdays": [weekdays_from + timedelta(days=offset) for offset in range(5)],
        "week": [today + timedelta(days=offset) for offset in range(7)],
        "next week": [monday + timedelta(days=7 + offset) for offset in range(7)],
    }
    if "," in name:
        try:
            return sorted({date.fromisoformat(part.strip()) for part in name.split(",") if part.strip()}) or None
        except ValueError:
            return None
    if name in fixed:
        return [day for day in fixed[name] if day >= today] or None
    try:
        return [date.fromisoformat(name)]
    except ValueError:
        return None


# Clauses of a planning request that may each give a day its own budget.
BUDGET_CLAUSES = r"\s*(?:[;,]|\band\b|\bthen\b|\bplus\b)\s*"


def day_budgets(message: str) -> dict[date, tuple[int, str | None]] | None:
    """Each day's own budget when the student gives two or more ("Plan Saturday for 2 hours and Sunday
    for 4 hours" → Saturday 120, Sunday 240 minutes). None for one shared budget."""
    found = {}
    for clause in re.split(BUDGET_CLAUSES, relative_days(message), flags=re.I):
        name = requested_horizon(clause) if clause.strip() else None
        budget = parse_availability(clause) if name else None
        days = horizon_days(name) if name not in (None, "weekend", "week") else None
        if budget and days and len(days) == 1:
            found[days[0]] = (budget["available_minutes"], budget["start_time"])
    return found if len(found) >= 2 else None


def make_plan(
    database: Path,
    horizon: str | None,
    available_minutes: int | None,
    start_time: str | None = None,
    *,
    replaces: int | None = None,
    because: list[str] | None = None,
    days: list[date] | None = None,
    budgets: dict[date, tuple[int, str | None]] | None = None,
    clear: list[date] | None = None,
) -> dict:
    """Schedule open coursework into the same study window on each day of the horizon and save a draft.
    `days` overrides the horizon (a revision that also offers the days before the plan). `budgets` gives
    each day its own (minutes, start time), as in "Saturday for 2 hours and Sunday for 4 hours".
    `clear` names days that get no study time: approving the draft removes the confirmed sessions on
    them ("something came up tomorrow"), alone or with new time on other days ("move it to Saturday").

    Earliest deadline first; a unit may continue on a later day of the horizon, never after its due date.
    """
    inputs = planning_inputs(database)
    preferences = inputs["preferences"]
    daily_max = preferences["max_daily_minutes"]
    moved_from = None
    cleared = sorted(set(clear or []) - set(budgets or {}))
    if cleared and cleared[0] < current_date():
        return invalid(f"{cleared[0]} is before today ({current_date()}); choose today or later.")
    if cleared and not budgets and available_minutes is None:
        # Only days to clear: a draft with no study blocks, approved like any other.
        proposal = {
            "horizon": "days", "days": [day.isoformat() for day in cleared], "day": cleared[0].isoformat(),
            "start": None, "minutes": 0, "daily_max": daily_max, "blocks": [], "conflicts": [], "protected": [],
            "cleared": [day.isoformat() for day in cleared],
        }
        return save_draft(database, inputs, proposal, replaces, because)
    if budgets:
        days, session, requested_minutes = sorted(budgets), {}, 0
        start_assumed = not any(start for _, start in budgets.values())
        now = current_time()
        for day in days:
            minutes, day_start = budgets[day]
            day_start = (day_start or preferences["default_start"]).strip()
            label = f"{day_name(day, short=False)} {day.isoformat()}"
            if minutes <= 0:
                return invalid(f"{minutes} minutes on {label} is not an amount of study time; give a positive amount.")
            if minutes < MIN_SESSION_MINUTES:
                return invalid(f"{minutes} minutes on {label} is shorter than the {MIN_SESSION_MINUTES}-minute minimum.")
            if minutes > daily_max:  # Only a day over the daily maximum counts as capped.
                requested_minutes = max(requested_minutes, minutes)
            minutes = min(minutes, daily_max)
            begin = datetime.combine(day, time.fromisoformat(day_start))
            if day < current_date() or begin < now:
                return invalid(f"{day_start} on {label} has already passed (it is {now:%Y-%m-%d %H:%M}); choose a later time.")
            if (begin + timedelta(minutes=minutes)).date() != day:
                return invalid(f"{day_start} plus {minutes} minutes on {label} runs past midnight.")
            session[day] = (day_start, minutes)
        start_time, available_minutes = session[days[0]]
        requested_minutes = requested_minutes or available_minutes  # No day was over the maximum.
    else:
        if available_minutes is None:
            return {"status": "needs_availability"}
        if available_minutes <= 0:
            return invalid(f"{available_minutes} minutes is not an amount of study time; give a positive amount.")
        if available_minutes < MIN_SESSION_MINUTES:
            return invalid(
                f"{available_minutes} minutes is shorter than the {MIN_SESSION_MINUTES}-minute minimum.",
            )
        requested_minutes = available_minutes
        available_minutes = min(available_minutes, daily_max)  # Daily maximum, applied silently.

        days = days or horizon_days(horizon)
        if days is None:
            if horizon and re.fullmatch(r"\d{4}-\d{2}-\d{2}", horizon.strip()) and horizon.strip() < current_date().isoformat():
                return invalid(
                    f"{horizon.strip()} is before today ({current_date()}); choose today or later.",
                )
            return invalid(
                f"{horizon!r} is not a plan horizon: use {', '.join(HORIZONS)}, or a date in YYYY-MM-DD format.",
            )
        if days[0] < current_date():
            return invalid(
                f"{days[0]} is before today ({current_date()}); choose today or later.",
            )
        start_assumed = not start_time
        start_time = (start_time or preferences["default_start"]).strip()
        if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", start_time):
            return invalid(
                f"{start_time!r} is not a start time in HH:MM format.",
            )
        # Never schedule into time that has already passed today.
        now = current_time()
        moved_from = None
        today_passed = days[0] == now.date() and datetime.combine(days[0], time.fromisoformat(start_time)) < now
        if today_passed and len(days) > 1:
            days = days[1:]  # Today's window is over: the plan starts on the next day of the horizon.
            moved_from = "today"
        elif today_passed and start_assumed:
            later = now.replace(second=0) + timedelta(minutes=30 - now.minute % 30)  # The next :00 or :30.
            if later.date() != now.date():
                return invalid(f"It is {now:%H:%M}, too late to start today; choose tomorrow or a later day.")
            moved_from, start_time = start_time, later.strftime("%H:%M")
        elif today_passed:
            return invalid(
                f"{start_time} today has already passed (it is {now:%H:%M}); choose a later time or another day.",
            )
        first_start = datetime.combine(days[0], time.fromisoformat(start_time))
        if (first_start + timedelta(minutes=available_minutes)).date() != days[0]:
            return invalid(
                f"{start_time} plus {available_minutes} minutes runs past midnight; the session must end the same day.",
            )
        session = {day: (start_time, available_minutes) for day in days}

    # Study time goes to coursework; payments, appointments, and admin deadlines stay reminders.
    tasks = inputs["tasks"]
    if not tasks:
        return {"status": "no_tasks"}

    free_by_day = {}
    skipped = []
    for day in days:
        day_start, day_minutes = session[day]
        start = datetime.combine(day, time.fromisoformat(day_start))
        day_end = (start + timedelta(minutes=day_minutes)).strftime("%H:%M")
        windows = protected_windows(preferences, day)
        skipped += [
            {"day": day.isoformat(), "label": w["label"], "start": w["start"], "end": w["end"]}
            for w in windows if w["start"] < day_end and w["end"] > day_start
        ]
        free_by_day[day] = free_intervals(start, start + timedelta(minutes=day_minutes), windows)

    # Tasks without a due date are left out of the plan and listed, instead of blocking it.
    # Setting their date later makes the plan conflict, and the agent proposes a revision.
    blocks = []
    conflicts = []
    for task in tasks:
        if not task["due"]:
            conflicts.append({"title": task["title"], "reason": "No due date yet; set it in Tasks"})
            continue
        usable = [day for day in days if day.isoformat() <= task["due"]]
        if not usable:
            reason = "Due before this session" if len(days) == 1 else "Due before this plan starts"
            conflicts.append({"title": task["title"], "reason": reason})
            continue
        minutes, basis = estimate(task, inputs["history"], preferences)
        pieces, left = [], minutes
        smallest = min(MIN_BLOCK_MINUTES, minutes)
        for day in usable:
            placed, left = place(free_by_day[day], left, smallest)
            pieces += placed
            if not left:
                break
        if not pieces:
            conflicts.append({"title": task["title"], "reason": "Insufficient time in this plan" if len(days) > 1 else "Insufficient time in this session"})
            continue
        for index, (low, high) in enumerate(pieces, 1):
            block = {
                "task_id": task["source_id"],
                "day": low.date().isoformat(),
                "title": task["title"],
                "due": task["due"],
                "start": low.strftime("%H:%M"),
                "end": high.strftime("%H:%M"),
                "estimate": f"{minutes} min · {basis}",
            }
            if len(pieces) > 1 or left:
                block["detail"] = f"part {index}"
            blocks.append(block)
        if left:
            conflicts.append({"title": task["title"], "reason": f"Partly scheduled; {left} more minutes needed"})

    if not blocks:
        return {"status": "no_fit", "conflicts": conflicts}
    proposal = {
        "horizon": (horizon or DEFAULT_HORIZON).strip().lower() if horizon_days(horizon) == days else "days",
        "days": [day.isoformat() for day in days],
        "day": days[0].isoformat(),
        "start": start_time,
        "minutes": available_minutes,
        "daily_max": daily_max,
        "blocks": sorted(blocks, key=lambda block: (block["day"], block["start"])),
        "conflicts": conflicts,
        "protected": skipped,
    }
    if requested_minutes > available_minutes:
        proposal["capped_from"] = requested_minutes
    if start_assumed:
        proposal["start_assumed"] = True
    if moved_from:
        proposal["moved_from"] = moved_from
    if budgets:
        proposal["budgets"] = {day.isoformat(): {"start": start, "minutes": minutes} for day, (start, minutes) in session.items()}
    if cleared:  # "Move tomorrow's study to Saturday": Saturday gets the blocks, tomorrow is cleared.
        proposal["days"] = sorted({*proposal["days"], *(day.isoformat() for day in cleared)})
        proposal["horizon"] = "days"
        proposal["cleared"] = [day.isoformat() for day in cleared]
    return save_draft(database, inputs, proposal, replaces, because)


def save_draft(database: Path, inputs: dict, proposal: dict, replaces: int | None, because: list[str] | None) -> dict:
    """Name the plan it revises, the reasons, and the confirmed days it would replace, then save the draft."""
    if replaces is not None:
        proposal["replaces_plan_id"] = replaces
    if because:
        proposal["because"] = because
    if overlaps := plan_overlaps(database, proposal):  # Named in the reply; the student chooses at approval.
        proposal["overlaps"] = overlaps
    plan_id = save_plan_draft(database, inputs["snapshot"], proposal, replaces=replaces)
    if plan_id is None:
        return {"status": "plan_changed"}
    return {"status": "draft", "plan_id": plan_id, **proposal}


def revise_plan(
    database: Path, plan_id: int, because: list[str] | None = None, earliest: str | None = None
) -> dict:
    """Rebuild a stale or conflicting plan with its own study window, from current task memory.

    With `earliest` (a moved deadline that now falls before the plan), the revision also offers the
    days from that date up to the plan, so the work can move earlier; the student approves or rejects it.
    """
    previous = get_plan(database, plan_id)
    if previous is None or previous["status"] not in ("stale", "confirmed"):
        return {"status": "plan_changed"}
    days = [date.fromisoformat(day) for day in previous.get("days", [previous["day"]]) if day >= current_date().isoformat()]
    if not days:
        return {"status": "plan_changed"}
    if earliest and earliest < days[0].isoformat():
        first = max(date.fromisoformat(earliest), current_date())
        days = [first + timedelta(days=offset) for offset in range((days[0] - first).days)] + days
    if because is None and previous.get("changed_tasks"):
        because = [f"These tasks changed: {', '.join(previous['changed_tasks'])}"]
    budgets = None
    if previous.get("budgets"):  # Each day keeps its own budget; days offered before the plan get the first one.
        saved = {date.fromisoformat(day): (b["minutes"], b["start"]) for day, b in previous["budgets"].items()}
        budgets = {day: saved.get(day, (previous["minutes"], previous["start"])) for day in days}
    return make_plan(
        database, previous.get("horizon"), previous["minutes"], previous["start"], replaces=plan_id,
        because=because, days=days, budgets=budgets,
    )


def replan_stale(database: Path, plan_id: int) -> dict:
    """The Replan button: revise the latest plan if it went stale."""
    return revise_plan(database, plan_id)


def plan_conflicts(database: Path) -> list[dict]:
    """Confirmed plans that new or moved deadlines now conflict with, each with the reasons in words.

    A conflict is a study block that now falls after its task's due date, or a new or newly dated
    task due inside the plan's days that the plan does not cover. A deadline moving later is not one.
    """
    pending = latest_plan(database)
    revising = pending.get("replaces_plan_id") if pending and pending["status"] == "draft" else None
    current = {
        task["source_id"]: task
        for task in list_tasks(database, include_completed=False, categories=STUDY_CATEGORIES)
    }
    found = []
    for plan in confirmed_plans(database):
        days = sorted(plan.get("days") or [plan["day"]])
        if days[-1] < current_date().isoformat() or plan["id"] == revising:
            continue
        before = {row[0]: row for row in plan["snapshot"] if not row[0].startswith("~")}
        scheduled: dict[str, list[str]] = {}
        for block in plan["blocks"]:
            scheduled.setdefault(block["title"], []).append(block.get("day", plan["day"]))
        reasons, earliest = [], None
        for source_id, task in current.items():
            due = task["due"]
            if not due:
                continue
            old = before.get(source_id)
            if old is not None and old[2] == due:
                continue
            late = sorted(day for day in scheduled.get(task["title"], []) if day > due)
            if late:
                reasons.append(f"{task['title']} is now due {due}, before its study block on {late[0]}")
                earliest = min(earliest or due, due)
            elif task["title"] not in scheduled and current_date().isoformat() <= due <= days[-1]:
                kind = "New deadline" if old is None else "Newly dated"
                reasons.append(f"{kind}: {task['title']} is due {due}, inside this plan but not scheduled")
        if reasons:
            found.append({"plan_id": plan["id"], "days": days, "reasons": reasons, "earliest": earliest})
    return found


def day_label(day: str) -> str:
    """'Sat Dec 5' for an ISO day, in English whatever the computer's language."""
    value = date.fromisoformat(day)
    return f"{day_name(value)} {month_name(value)} {value.day}"


def days_label(days: list[str]) -> str:
    return ", ".join(day_label(day) for day in days)


def approve_label(plan: dict, shared: list[str]) -> str:
    """The approve button for a draft that shares days with a confirmed plan. It names every day the click
    changes: "Clear Sun Dec 13, add Mon Dec 14" for a move, not just the replaced day."""
    block_days = {block.get("day", plan.get("day")) for block in plan.get("blocks", [])}

    def part(verb: str, days: list[str]) -> str:
        return f"{verb} {days_label(days)}" if len(days) <= 2 else f"{verb} {len(days)} days"

    parts = [part(verb, days) for verb, days in (
        ("Replace", [day for day in shared if day in block_days]),
        ("Clear", [day for day in shared if day not in block_days]),
        ("add", sorted(block_days - set(shared))),
    ) if days]
    label = ", ".join(parts) or part("Replace", shared)
    return label[0].upper() + label[1:]


def overlap_notice(overlaps: list[dict]) -> str:
    """Compact approval impact; the shared days and retained days stay explicit."""
    parts = []
    for overlap in overlaps:
        text = f"Plan #{overlap['plan_id']} already covers {days_label(overlap['days'])}."
        if overlap["keeps_days"]:
            text += f" Replace these days only; keep {len(overlap['keeps_days'])} other day(s)."
        else:
            text += f" Replacing ends plan #{overlap['plan_id']}."
        if overlap["repeated"]:
            text += f" {len(overlap['repeated'])} task(s) also appear on other days."
        parts.append(text)
    return " ".join(parts) + " Choose Replace or Keep; nothing changes before your decision."


def describe_plan(result: dict) -> str:
    """Describe the actual workflow state using the tool's output."""
    status = result["status"]
    hours = round(result.get("daily_max", MAX_DAILY_STUDY_MINUTES) / 60, 1)
    hours = int(hours) if hours == int(hours) else hours
    if status == "manual_change":
        busy = "; ".join(f"{day_label(day)} {', '.join(spans)}" for day, spans in result["busy"].items())
        if not result["blocks"]:
            return (f"None of your confirmed study blocks fall in your busy time ({busy}), so nothing needs to "
                    "change.")
        hits = ", ".join(f"{day_label(b['day'])} {b['start']}–{b['end']} {b['title']}" for b in result["blocks"])
        count = len(result["blocks"])
        return (f"{count} confirmed study block{'s' if count != 1 else ''} overlap{'s' if count == 1 else ''} your busy "
                f"time ({busy}): {hits}. Confirmed plans are changed by hand, so I have not changed anything. "
                "Move or remove these blocks in Plan → Edit schedule.")
    if status == "change_refused":
        return f"{result['reason']} Nothing has changed."
    if status == "nothing_scheduled":
        return (f"You have no confirmed study sessions on {days_label(result['days'])}, so there is nothing to cancel. "
                "Your Current schedule is in the Plan tab.")
    if status == "draft" and result.get("cleared") and not result["blocks"]:
        removed = sum(o["blocks"] for o in result.get("overlaps", []))
        return (f"Draft: no study on {days_label(result['cleared'])}. Approving it removes {removed} study "
                f"block{'s' if removed != 1 else ''} there; your other days stay as they are. Review it in Plan.")
    if status == "draft":
        count = len(result["blocks"])
        days = sorted({b.get("day", result["day"]) for b in result["blocks"]}) or [result["day"]]
        span = days_label(days) if len(days) <= 2 else f"{day_label(days[0])}–{day_label(days[-1])}"
        across = f"over {len(days)} days ({span})" if len(days) > 1 else f"on {span}"
        text = f"Draft: {count} study block{'s' if count != 1 else ''} {across}; starts at {result['start']}."
        cleared = result.get("cleared") or []
        if cleared:
            text += f" Approving it also clears {days_label(cleared)}."
        shared = sorted({day for o in result.get("overlaps", []) for day in o["days"]} - set(cleared))
        if shared:
            text += f" Replaces existing sessions on {days_label(shared)} only if approved."
        elif result.get("because"):
            text += " Your confirmed plan stays in place until you approve."
        if result.get("budgets") and len(result["budgets"]) <= 3:
            text += " Study time: " + ", ".join(
                f"{day_name(date.fromisoformat(day), short=False)} {b['minutes'] / 60:g} h from {b['start']}"
                for day, b in result["budgets"].items()) + "."
        if result.get("moved_from") == "today":
            text += f" Today's {result['start']} start has already passed, so the plan starts {result['day']}."
        elif result.get("moved_from"):
            text += f" {result['moved_from']} has already passed today, so it starts at {result['start']}."
        if result.get("capped_from"):
            text += f" Study time is capped at {hours} hours a day."
        partial = sum(item["reason"].startswith("Partly") for item in result["conflicts"])
        undated = sum(item["reason"].startswith("No due date") for item in result["conflicts"])
        if partial:
            text += f" {partial} task{'s are' if partial != 1 else ' is'} partly scheduled."
        if undated:
            text += f" {undated} task{'s need due dates' if undated != 1 else ' needs a due date'}."
        return text + " Review it in Plan."
    if status == "no_fit":
        reasons = [item["reason"] for item in result["conflicts"]]
        hints = []
        if any(r.startswith("Due before") for r in reasons):
            hints.append('try today or "this week"')
        if any(r.startswith("No due date") for r in reasons):
            hints.append("set missing due dates in Tasks")
        if any(not r.startswith(("Due before", "No due date")) for r in reasons):
            hints.append("allow more study time")
        return "No tasks fit; " + (", or ".join(hints) + "." if hints else "choose another date or time budget.")
    limits = f"Use a session of {MIN_SESSION_MINUTES} minutes to {hours} hours that ends on the same day."
    if status == "invalid_availability" and "reason" in result:
        return f"That time doesn't work: {result['reason']}"
    if status == "needs_availability" and result.get("horizon", DEFAULT_HORIZON) not in ("weekend", "this weekend"):
        horizon = result.get("horizon", DEFAULT_HORIZON)
        days = horizon_days(horizon)
        if horizon == "week":
            label = "each day over the next 7 days"
        elif days and len(days) > 1:
            label = "on " + ", ".join(f"{day_name(day)} {month_name(day)} {day.day}" for day in days)
        else:
            label = f"on {day_name(days[0])}, {month_name(days[0])} {days[0].day}" if days else f"for {horizon}"
        # The per-day example names days of this horizon; a single day gets no per-day example.
        per_day = (f"“{day_name(days[0], short=False)} 2 hours and {day_name(days[1], short=False)} 3 hours”, "
                   if days and len(days) > 1 else "")
        return (f"How much time is available {label}? For example, “2 hours from 14:00”, "
                f"{per_day}or “all day” (up to {hours} hours a day).")
    prompts = {
        "needs_availability": "How much time is available this weekend? For example, “2 hours on Saturday from 14:00” "
                              f"or “all day Sunday” (up to {hours} hours a day).",
        "invalid_availability": limits,
        "no_tasks": "Import or add a task first.",
        "plan_changed": "The plan changed. Review the latest draft.",
    }
    return prompts[status]
