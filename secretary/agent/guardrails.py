"""Layer 4 · Agent guardrails: read dates from the student's message and check the model's answer.

The answer check returns a free-text lookup only if every date in it came from
find_tasks and it does not claim a write. Otherwise the reply is rebuilt from data.
"""

import re
from datetime import date, timedelta

from secretary.config import DEMO_DATE
from secretary.storage.task_store import period_range

WEEKDAYS = "一二三四五六日"
ISO_DATE = r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)"
CHINESE_DATE = r"(?:(\d{4})年\s*)?(\d{1,2})月\s*(\d{1,2})[日号]"
CHINESE_WEEKDAY = r"(本|这|下)?(?:周|星期)([一二三四五六日天])"
MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
MONTH_DATE = r"\b(" + "|".join(MONTHS) + r")[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?\b(?:,?\s+(\d{4}))?"
SLASH_DATE = r"(?<![\d/])(\d{1,2})/(\d{1,2})(?:/(\d{4}))?(?![\d/])"
STATE_CLAIM = (
    r"\b(?:i(?:'ve| have)?|has been|have been|was|were|is now|are now)\s+"
    r"(?:added|created|confirmed|scheduled|completed|deleted)\b|已(?:添加|确认|安排|删除|完成)"
)


def explicit_due_date(text: str) -> date | None:
    """Resolve a clear date from the student's own message."""
    dates = set()
    try:
        for value in re.findall(ISO_DATE, text):
            dates.add(date.fromisoformat(value))
        for year, month, day in re.findall(CHINESE_DATE, text):
            dates.add(date(int(year or DEMO_DATE.year), int(month), int(day)))
    except ValueError:
        return None

    monday = DEMO_DATE - timedelta(days=DEMO_DATE.weekday())
    for week, weekday in re.findall(CHINESE_WEEKDAY, text):
        offset = WEEKDAYS.index(weekday.replace("天", "日"))
        if week == "下" or (not week and offset < DEMO_DATE.weekday()):
            offset += 7
        dates.add(monday + timedelta(days=offset))

    return dates.pop() if len(dates) == 1 else None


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
    for year, month, day in re.findall(CHINESE_DATE, text):
        add(year, month, day)
    for month, day, year in re.findall(MONTH_DATE, text, re.I):
        add(year, MONTHS.index(month.lower()) + 1, day)
    for month, day, year in re.findall(SLASH_DATE, text):
        add(year, month, day)
    return found


def period_bounds(period: str) -> set[date]:
    """First and last day of the requested period, which an answer may restate."""
    monday = DEMO_DATE - timedelta(days=DEMO_DATE.weekday())
    if period == "this_week":
        return {monday, monday + timedelta(days=6)}
    if period == "next_week":
        return {monday + timedelta(days=7), monday + timedelta(days=13)}
    if period == "this_month":
        first = DEMO_DATE.replace(day=1)
        return {first, (first + timedelta(days=32)).replace(day=1) - timedelta(days=1)}
    return set()


def grounded_lookup(text: str, lookup: dict) -> bool:
    """A lookup answer may only state dates returned by find_tasks and may not claim a write."""
    allowed = {date.fromisoformat(row["due"]) for row in lookup["dated"]} | {DEMO_DATE}
    allowed |= period_bounds(lookup["period"])
    return mentioned_dates(text) <= allowed and not re.search(STATE_CLAIM, text, re.I)


def render_lookup(lookup: dict, question: str) -> str:
    """Deterministic answer built only from the find_tasks result.

    Used when the model's own answer could not be verified. If the student's message
    names a date that no saved task has (a false premise such as "my quiz is due
    Dec 11, right?"), the answer says so first instead of leaving the student to
    notice the absence in a list.
    """
    chinese = bool(re.search(r"[㐀-鿿]", question))
    lines = [f"- {row['title']} · {row['due']}" for row in lookup["dated"]]
    pending = ", ".join(row["title"] for row in lookup["needs_review"])
    saved = {date.fromisoformat(row["due"]) for row in lookup["dated"]}
    window = period_range(lookup["period"])
    named = sorted(day for day in mentioned_dates(question) if day is not None and day not in saved)
    # "Not saved" is only claimed for dates the lookup actually covered.
    missing = [day for day in named if window is None or window[0] <= day < window[1]]
    unchecked = [day for day in named if day not in missing]
    days = ", ".join(day.isoformat() for day in missing)
    other = ", ".join(day.isoformat() for day in unchecked)
    if window is not None:
        first, last = window[0].isoformat(), (window[1] - timedelta(days=1)).isoformat()
    if chinese:
        lead = [f"你已保存的未完成任务里，没有在 {days} 截止的。"] if missing else []
        if unchecked:
            lead.append(f"这次只查了 {first} 到 {last}，不包括 {other}。可以问“列出我所有的任务”来查全部日期。")
        head = "已保存的未完成任务：" if lines else "这个时间范围内没有未完成任务。"
        tail = [f"需要补截止日期：{pending}"] if pending else []
        hint = ["如果要新建，可以说“添加 … 截止 YYYY-MM-DD”。"] if missing else []
    else:
        lead = [f"None of your saved open tasks is due {days}."] if missing else []
        if unchecked:
            lead.append(f"I only checked {first} to {last}, which does not include {other}. "
                        "Ask “List all my saved tasks” to check every date.")
        head = "Open tasks from your saved list:" if lines else "No open tasks were found for this period."
        tail = [f"Needs a due date: {pending}"] if pending else []
        hint = ["To save a new one, say “add … due YYYY-MM-DD”."] if missing else []
    return "\n".join([*lead, head, *lines, *tail, *hint])
