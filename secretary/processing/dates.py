"""Layer 2 · Processing: read one deadline phrase and normalize it to the student's time zone.

Returns (date, None) for a clear date, or (None, reason) when the student must review it.
The student's zone is America/New_York; a deadline given in another zone is converted.
"""

import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from secretary.config import current_date

STUDENT_ZONE = ZoneInfo("America/New_York")
ZONES = {
    "et": "America/New_York", "est": "America/New_York", "edt": "America/New_York", "eastern": "America/New_York",
    "ct": "America/Chicago", "cst": "America/Chicago", "cdt": "America/Chicago", "central": "America/Chicago",
    "mt": "America/Denver", "mst": "America/Denver", "mdt": "America/Denver", "mountain": "America/Denver",
    "pt": "America/Los_Angeles", "pst": "America/Los_Angeles", "pdt": "America/Los_Angeles",
    "pacific": "America/Los_Angeles",
    "utc": "UTC", "gmt": "UTC",
    "cet": "Europe/Paris", "bst": "Europe/London",
    "jst": "Asia/Tokyo", "kst": "Asia/Seoul", "beijing": "Asia/Shanghai", "china": "Asia/Shanghai",
}
MONTHS = {
    name: number
    for number, names in enumerate(
        [("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"), ("may",),
         ("jun", "june"), ("jul", "july"), ("aug", "august"), ("sep", "sept", "september"),
         ("oct", "october"), ("nov", "november"), ("dec", "december")],
        start=1,
    )
    for name in names
}
DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
MONTH_NAMES = ("January", "February", "March", "April", "May", "June", "July", "August", "September",
               "October", "November", "December")


def resolve_weekday(today: date, weekday: int, modifier: str = "") -> date:
    """Resolve calendar weeks (Monday–Sunday) or the nearest occurrence of a bare weekday."""
    offset = weekday - today.weekday()
    if modifier == "this":
        return today + timedelta(days=offset)
    if modifier == "next":
        return today + timedelta(days=offset + 7)
    upcoming = offset % 7
    return today + timedelta(days=upcoming - 7 if modifier == "last" else upcoming)


def day_name(day: date, short: bool = True) -> str:
    """English weekday name; strftime("%a") follows the computer's locale and can print another language."""
    name = DAY_NAMES[day.weekday()]
    return name[:3] if short else name


def month_name(day: date, short: bool = True) -> str:
    """English month name, independent of the computer's locale."""
    name = MONTH_NAMES[day.month - 1]
    return name[:3] if short else name


def short_date(day: date) -> str:
    """'Sat, Dec 5'."""
    return f"{day_name(day)}, {month_name(day)} {day.day}"


MONTH = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?"
ZONE = r"(?:" + "|".join(sorted(ZONES, key=len, reverse=True)) + r")\b(?:\s+time\b)?"
CLOCK = r"(?:at\s+)?(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*(?P<ampm>a\.?m\.?|p\.?m\.?)?(?:\s+(?P<zone>" + ZONE + r"))?"
RELATIVE = r"(?:this|next) (?:week|month|weekend)|soon|tomorrow|tonight|today|tbd|later|end of (?:the )?(?:week|month)"

CLOCK_PLAIN = re.sub(r"\(\?P<\w+>", "(?:", CLOCK)  # The same clock without group names, to use it twice.
WEEKDAY_PREFIX = r"(?:(?:mon|tues|wednes|thurs|fri|satur|sun)day,?\s+)?"
# Other ways emails write a date: "10 Dec", "10th of December 2026", "2026/12/11", "12/11", "12月11日".
DAY_MONTH = WEEKDAY_PREFIX + r"\d{1,2}(?:st|nd|rd|th)?\s+(?:of\s+)?" + MONTH + r"(?:,?\s+\d{4})?(?:,?\s+" + CLOCK_PLAIN + r")?"
NUMERIC_DATE = r"\d{4}[/.]\d{1,2}[/.]\d{1,2}|\d{1,2}/\d{1,2}(?:/\d{4})?|\d{1,2}\s*月\s*\d{1,2}\s*[日号]"

# The phrase a deadline sentence may end with: ISO date or timestamp, or a month name with an optional time and zone.
DEADLINE = (
    r"\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:\d{2})?)?"
    r"|" + WEEKDAY_PREFIX + MONTH + r"\s+\d{1,2}(?:st|nd|rd|th)?(?:,?\s+\d{4})?(?:,?\s+" + CLOCK + r")?"
    r"|" + DAY_MONTH + r"|" + NUMERIC_DATE +
    r"|" + RELATIVE
)


def month_first(value: str) -> str:
    """Rewrite the other date forms as ISO or "Dec 11, 2026 ..." so one parser reads them all.
    A US-style 12/11 is month/day. Anything else is returned unchanged."""
    if match := re.fullmatch(r"(\d{4})[/.](\d{1,2})[/.](\d{1,2})", value):
        return f"{int(match[1]):04d}-{int(match[2]):02d}-{int(match[3]):02d}"
    match = (re.fullmatch(r"(\d{1,2})/(\d{1,2})(?:/(\d{4}))?", value)
             or re.fullmatch(r"(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]()", value))
    if match:
        if not 1 <= int(match[1]) <= 12:
            return value
        return f"{MONTH_NAMES[int(match[1]) - 1]} {int(match[2])}" + (f", {match[3]}" if match[3] else "")
    if match := re.fullmatch(
        r"(?P<weekday>(?:mon|tues|wednes|thurs|fri|satur|sun)day,?\s+)?(?P<day>\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?"
        r"(?P<month>" + MONTH + r")(?P<rest>.*)", value, re.I,
    ):
        return f"{match['weekday'] or ''}{match['month']} {match['day']}{match['rest']}"
    return value


def infer_year(month: int, day: int) -> date:
    """A date without a year is the nearest one: within about six months of the demo date."""
    for year in (current_date().year, current_date().year + 1, current_date().year - 1):
        try:
            candidate = date(year, month, day)
        except ValueError:
            continue
        if timedelta(days=-180) <= candidate - current_date() <= timedelta(days=185):
            return candidate
    return date(current_date().year, month, day)


def parse_deadline(text: str) -> tuple[date | None, str | None]:
    """(date in the student's zone, None) or (None, why the student must review it)."""
    value = month_first(" ".join(text.split()).strip(" .!,"))
    lowered = value.lower()
    if re.fullmatch(RELATIVE, lowered):
        return None, f"Relative date “{value}”"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        try:
            return date.fromisoformat(value), None
        except ValueError:
            return None, f"Invalid date “{value}”"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}T.+", value):
        try:
            stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None, f"Invalid date “{value}”"
        if stamp.tzinfo is None:
            return None, f"Time “{value}” has no time zone"
        return stamp.astimezone(STUDENT_ZONE).date(), None

    match = re.fullmatch(
        r"(?:(?:mon|tues|wednes|thurs|fri|satur|sun)day,?\s+)?(?P<month>" + MONTH + r")\s+(?P<day>\d{1,2})(?:st|nd|rd|th)?"
        r"(?:,?\s+(?P<year>\d{4}))?(?:,?\s+" + CLOCK + r")?",
        lowered,
    )
    if match is None:
        return None, f"Unclear date “{value}”"
    month = MONTHS[match["month"].rstrip(".")]
    try:
        day = date(int(match["year"]), month, int(match["day"])) if match["year"] else infer_year(month, int(match["day"]))
    except ValueError:
        return None, f"Invalid date “{value}”"
    if match["hour"] is None:
        return day, None
    hour, minute = int(match["hour"]), int(match["minute"] or 0)
    ampm = (match["ampm"] or "").replace(".", "")
    if ampm == "pm" and hour < 12:
        hour += 12
    elif ampm == "am" and hour == 12:
        hour = 0
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None, f"Invalid time “{value}”"
    zone = ZoneInfo(ZONES[match["zone"].split()[0]]) if match["zone"] else STUDENT_ZONE
    local = datetime(day.year, day.month, day.day, hour, minute, tzinfo=zone)
    return local.astimezone(STUDENT_ZONE).date(), None
