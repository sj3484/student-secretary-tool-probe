"""Layer 4 · Agent planner: deterministic study scheduling, earliest deadline first.

The model only chooses to call propose_plan and passes the time budget. This
code builds the blocks and saves a draft with a snapshot of what it used:

- A task broken into steps is scheduled step by step; otherwise it gets its estimate.
- The estimate is the student's own, else learned from how long finished tasks of the
  same category took, else the default task length.
- Protected times from the student's preferences are never used; a block that would
  cross one is split around it. A unit that only partly fits is scheduled in part.
"""

import re
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Literal

from statistics import median

from secretary.config import (
    DEMO_DATE,
    MAX_DAILY_STUDY_MINUTES,
    MIN_SESSION_MINUTES,
    PARTS_OF_DAY,
)
from secretary.storage.task_store import latest_plan, planning_inputs, save_plan_draft

MIN_BLOCK_MINUTES = 30  # A unit is not split into a piece shorter than this (shorter units fit whole).
LEARN_FROM = 2  # Finished tasks with a recorded time needed before an estimate is learned.
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


CHINESE_NUMBER = {"一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
HOURS = r"(\d+(?:\.\d+)?|[一两二三四五六七八九十])\s*个?\s*(半)?\s*(?:hours?|hrs?|h\b|小时|钟头)"
MINUTES = r"(\d+)\s*(?:minutes?|mins?|分钟)"


def parse_availability(text: str) -> dict | None:
    """Read a time budget such as "2 hours", "90 minutes", "all day", or "周日一下午" from the student's own words.

    Returns propose_plan arguments, or None when the text gives no amount of time.
    """
    lowered = text.lower()
    part_of_day = next(
        ((minutes, start) for pattern, minutes, start in PARTS_OF_DAY if re.search(pattern, lowered)), None
    )
    start = part_of_day[1] if part_of_day else None
    if match := re.search(HOURS, lowered):
        amount = CHINESE_NUMBER.get(match[1]) or float(match[1])
        minutes = round((amount + (0.5 if match[2] else 0)) * 60)
    elif match := re.search(MINUTES, lowered):
        minutes = int(match[1])
    elif "半小时" in lowered or re.search(r"\bhalf an hour\b", lowered):
        minutes = 30
    elif part_of_day:
        minutes = part_of_day[0]
    else:
        return None
    if clock := re.search(r"\b([01]?\d|2[0-3]):([0-5]\d)\b", lowered):
        start = f"{int(clock[1]):02d}:{clock[2]}"
    day = None
    if re.search(r"\bsun(?:day)?\b|周日|周天|星期日|星期天|礼拜天", lowered):
        day = "sunday"
    elif re.search(r"\bsat(?:urday)?\b|周六|星期六|礼拜六", lowered):
        day = "saturday"
    return {"available_minutes": minutes, "day": day, "start_time": start}


def invalid(reason: str, reason_zh: str) -> dict:
    """The time budget failed one check; say which one, in both languages."""
    return {"status": "invalid_availability", "reason": reason, "reason_zh": reason_zh}


def estimate(task: dict, history: list[dict], preferences: dict) -> tuple[int, str]:
    """(minutes, where the number came from) for one task without steps."""
    if task.get("estimate_minutes"):
        return task["estimate_minutes"], "your estimate"
    times = [row["actual_minutes"] for row in history if row["category"] == task.get("category", "assignment")]
    if len(times) >= LEARN_FROM:
        learned = max(MIN_BLOCK_MINUTES, min(240, round(median(times) / 15) * 15))
        return learned, f"learned from {len(times)} finished tasks"
    return preferences["default_task_minutes"], "default"


# Starting points for "Suggest steps": (keywords in the title, typical total minutes, [(step, share)]).
# The total is at least the typical one, since an estimate learned from homework undersizes a project.
STEP_TEMPLATES = [
    (r"project|proposal|report|paper|essay|presentation|capstone", 360,
     [("Re-read the requirements", 1), ("Outline", 1), ("Draft or build", 3), ("Revise and test", 2), ("Final check and submit", 1)]),
    (r"exam|midterm|quiz|final\b|test\b", 240,
     [("Review notes", 2), ("Practice problems", 3), ("Go over mistakes", 1)]),
    (r"read|chapter|paper review", 90,
     [("Read", 3), ("Write notes", 1)]),
]
DEFAULT_STEPS = [("Read the questions", 1), ("Work the problems", 4), ("Check and submit", 1)]


def suggest_steps(title: str, total_minutes: int) -> list[tuple[str, int]]:
    """A deterministic first draft of steps for the student to edit; the model is not involved."""
    lowered = title.casefold()
    typical, template = next(
        ((minutes, steps) for pattern, minutes, steps in STEP_TEMPLATES if re.search(pattern, lowered)),
        (0, DEFAULT_STEPS),
    )
    total_minutes = max(total_minutes, typical)
    weight = sum(share for _, share in template)
    return [(step, max(10, round(total_minutes * share / weight / 5) * 5)) for step, share in template]


def parse_steps(text: str, default_minutes: int) -> list[tuple[str, int]]:
    """Read one step per line, such as "Outline | 30" or "Outline - 30 min". A line without minutes
    gets an equal share of the default."""
    lines = [line.strip(" -*•\t") for line in text.splitlines() if line.strip(" -*•\t")]
    steps = []
    for line in lines:
        match = re.fullmatch(r"(.+?)\s*(?:\||-|–|·|,|\()\s*(\d+)\s*(?:min(?:utes?)?|m|分钟)?\)?", line, re.I)
        if match:
            steps.append((match[1].strip(), int(match[2])))
        else:
            steps.append((line, None))
    share = max(5, round(default_minutes / max(len(steps), 1) / 5) * 5)
    return [(title, minutes or share) for title, minutes in steps]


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


def place(free: list[list[datetime]], minutes: int) -> tuple[list[tuple[datetime, datetime]], int]:
    """Take time for one unit from the front of the free intervals. Returns (pieces, minutes left over)."""
    pieces = []
    remaining = minutes
    while remaining > 0 and free:
        low, high = free[0]
        available = int((high - low).total_seconds() // 60)
        if available < min(MIN_BLOCK_MINUTES, remaining):
            free.pop(0)  # Too short to use; the gap stays free.
            continue
        take = min(available, remaining)
        pieces.append((low, low + timedelta(minutes=take)))
        remaining -= take
        free[0][0] = low + timedelta(minutes=take)
        if free[0][0] >= high:
            free.pop(0)
    return pieces, remaining


def build_plan(
    database: Path,
    available_minutes: int | None,
    day: Literal["saturday", "sunday"] | None,
    start_time: str | None,
    study_date: str | None,
    *,
    replaces: int | None = None,
) -> dict:
    if available_minutes is None:
        return {"status": "needs_availability"}
    inputs = planning_inputs(database)
    preferences = inputs["preferences"]
    daily_max = preferences["max_daily_minutes"]
    if available_minutes < MIN_SESSION_MINUTES:
        return invalid(
            f"{available_minutes} minutes is shorter than the {MIN_SESSION_MINUTES}-minute minimum.",
            f"{available_minutes} 分钟太短，至少需要 {MIN_SESSION_MINUTES} 分钟。",
        )
    requested_minutes = available_minutes
    available_minutes = min(available_minutes, daily_max)  # Daily maximum, applied silently.

    day_offset = 6 if day == "sunday" else 5
    monday = DEMO_DATE - timedelta(days=DEMO_DATE.weekday())
    session_date = monday + timedelta(days=day_offset)
    if study_date is not None:
        try:
            session_date = date.fromisoformat(study_date)
        except ValueError:
            return invalid(
                f"{study_date!r} is not a date in YYYY-MM-DD format.",
                f"{study_date!r} 不是 YYYY-MM-DD 格式的日期。",
            )
        if session_date < DEMO_DATE:
            return invalid(
                f"{session_date} is before today ({DEMO_DATE}); choose today or later.",
                f"{session_date} 早于今天（{DEMO_DATE}），请选今天或之后的日期。",
            )
    start_time = (start_time or preferences["default_start"]).strip()
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", start_time):
        return invalid(
            f"{start_time!r} is not a start time in HH:MM format.",
            f"{start_time!r} 不是 HH:MM 格式的开始时间。",
        )

    start = datetime.combine(session_date, time.fromisoformat(start_time))
    end = start + timedelta(minutes=available_minutes)
    if end.date() != session_date:
        return invalid(
            f"{start_time} plus {available_minutes} minutes runs past midnight; the session must end the same day.",
            f"{start_time} 开始学 {available_minutes} 分钟会跨过午夜，学习时段必须在当天结束。",
        )

    # Study time goes to coursework; payments, appointments, and admin deadlines stay reminders.
    tasks = inputs["tasks"]
    if not tasks:
        return {"status": "no_tasks"}

    windows = protected_windows(preferences, session_date)
    skipped = [
        {"label": w["label"], "start": w["start"], "end": w["end"]}
        for w in windows if w["start"] < end.strftime("%H:%M") and w["end"] > start_time
    ]
    free = free_intervals(start, end, windows)

    # Tasks without a due date are left out of the plan and listed, instead of blocking it.
    # Setting their date later marks the draft stale, and Replan picks them up.
    blocks = []
    conflicts = []
    for task in tasks:
        if not task["due"]:
            conflicts.append({"title": task["title"], "reason": "No due date yet; set it in Tasks"})
            continue
        if task["due"] < session_date.isoformat():
            conflicts.append({"title": task["title"], "reason": "Due before this session"})
            continue
        steps = inputs["steps"].get(task["source_id"])
        if steps:
            units = [(step, minutes, "your steps") for step, minutes in steps]
        else:
            minutes, basis = estimate(task, inputs["history"], preferences)
            units = [(None, minutes, basis)]
        for step, minutes, basis in units:
            label = f"{task['title']} · {step}" if step else task["title"]
            pieces, left = place(free, minutes)
            if not pieces:
                conflicts.append({"title": label, "reason": "Insufficient time in this session"})
                continue
            for index, (low, high) in enumerate(pieces, 1):
                block = {
                    "title": task["title"],
                    "due": task["due"],
                    "start": low.strftime("%H:%M"),
                    "end": high.strftime("%H:%M"),
                    "estimate": f"{minutes} min · {basis}",
                }
                detail = [step] if step else []
                if len(pieces) > 1 or left:
                    detail.append(f"part {index}")
                if detail:
                    block["detail"] = " · ".join(detail)
                blocks.append(block)
            if left:
                conflicts.append({"title": label, "reason": f"Partly scheduled; {left} more minutes needed"})

    if not blocks:
        return {"status": "no_fit", "conflicts": conflicts}
    proposal = {
        "day": session_date.isoformat(),
        "start": start_time,
        "minutes": available_minutes,
        "daily_max": daily_max,
        "blocks": blocks,
        "conflicts": conflicts,
        "protected": skipped,
    }
    if requested_minutes > available_minutes:
        proposal["capped_from"] = requested_minutes
    if replaces is not None:
        proposal["replaces_plan_id"] = replaces
    plan_id = save_plan_draft(database, inputs["snapshot"], proposal, replaces=replaces)
    if plan_id is None:
        return {"status": "plan_changed"}
    return {"status": "draft", "plan_id": plan_id, **proposal}


def replan_stale(database: Path, plan_id: int) -> dict:
    """Reuse the original time window and recompute against current task memory."""
    previous = latest_plan(database)
    if previous is None or previous["id"] != plan_id or previous["status"] != "stale":
        return {"status": "plan_changed"}
    return build_plan(
        database, previous["minutes"], None, previous["start"], previous["day"], replaces=plan_id
    )


def describe_plan(result: dict, question: str) -> str:
    """Describe the actual workflow state using the tool's output."""
    chinese = bool(re.search(r"[\u3400-\u9fff]", question))
    status = result["status"]
    hours = round(result.get("daily_max", MAX_DAILY_STUDY_MINUTES) / 60, 1)
    hours = int(hours) if hours == int(hours) else hours
    if status == "draft":
        count = len(result["blocks"])
        undated = [item["title"] for item in result["conflicts"] if item["reason"].startswith("No due date")]
        partial = [item["title"] for item in result["conflicts"] if item["reason"].startswith("Partly")]
        protected = [f"{w['label']} {w['start']}–{w['end']}" for w in result.get("protected", [])]
        if chinese:
            text = f"已生成 {count} 个学习时间块。请在 Plan 标签页查看草案并确认。"
            if result.get("capped_from"):
                text += f"每天最多学习 {hours} 小时，已按 {hours} 小时安排。"
            if protected:
                text += f"已避开受保护时段：{'、'.join(protected)}。"
            if partial:
                text += f"只排了一部分：{'、'.join(partial)}。"
            if undated:
                text += f"没有截止日期的任务暂未安排：{'、'.join(undated)}；补上日期后点 Replan。"
            return text
        text = f"The draft has {count} study blocks. Review and confirm it in the Plan tab."
        if result.get("capped_from"):
            text += f" Study time is capped at {hours} hours a day, so the session is {hours} hours."
        if protected:
            text += f" Kept your protected time free: {', '.join(protected)}."
        if partial:
            text += f" Only partly scheduled: {', '.join(partial)}."
        if undated:
            text += f" Not scheduled until they have a due date: {', '.join(undated)}."
        return text
    if status == "no_fit":
        conflicts = "; ".join(
            f"{item['title']} ({item['reason']})" for item in result["conflicts"]
        )
        if chinese:
            return f"这段时间排不下待办。请调整日期或可用时长。冲突：{conflicts}。"
        return f"No tasks fit. Choose a different date or time budget. Conflicts: {conflicts}."
    limits_zh = f"请给出同一天内的开始时间和 {MIN_SESSION_MINUTES} 分钟到 {hours} 小时的时长。"
    limits = f"Give a start time and a session of {MIN_SESSION_MINUTES} minutes to {hours} hours that ends on the same day."
    if status == "invalid_availability" and "reason" in result:
        if chinese:
            return f"没法排这个时间：{result['reason_zh']}{limits_zh}"
        return f"That time doesn't work: {result['reason']} {limits}"
    prompts = {
        "needs_availability": (
            f"周末你有多少时间可以学习？例如「周六 14:00 开始 2 小时」或「周日一整天」（每天最多 {hours} 小时）。",
            "How much time is available this weekend? For example, “2 hours on Saturday from 14:00” "
            f"or “all day Sunday” (up to {hours} hours a day).",
        ),
        "invalid_availability": (limits_zh, limits),
        "no_tasks": ("请先导入或添加一条任务，再排计划。", "Import or add a task first."),
        "plan_changed": ("计划已更新，请查看最新草案。", "The plan changed. Review the latest draft."),
    }
    return prompts[status][0 if chinese else 1]