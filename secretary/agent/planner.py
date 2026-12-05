"""Layer 4 · Agent planner: deterministic study scheduling (one hour per task, earliest deadline first).

The model only chooses to call propose_plan and passes the time budget. This
code builds the blocks and saves a draft with a snapshot of the tasks it used.
"""

import re
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Literal

from secretary.config import DEMO_DATE
from secretary.storage.task_store import latest_plan, list_tasks, save_plan_draft


def invalid(reason: str, reason_zh: str) -> dict:
    """The time budget failed one check; say which one, in both languages."""
    return {"status": "invalid_availability", "reason": reason, "reason_zh": reason_zh}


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
    if not 30 <= available_minutes <= 360:
        return invalid(
            f"{available_minutes} minutes is outside 30–360 minutes.",
            f"{available_minutes} 分钟不在 30 到 360 分钟之间。",
        )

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
    start_time = start_time or "14:00"
    start_time = start_time.strip()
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

    tasks = list_tasks(database, include_completed=False)
    if not tasks:
        return {"status": "no_tasks"}

    pending = [task["title"] for task in tasks if not task["due"]]
    if pending:
        return {"status": "needs_deadlines", "tasks": pending}

    blocks = []
    conflicts = []
    cursor = start
    for task in tasks:
        block_end = cursor + timedelta(minutes=60)
        if task["due"] < session_date.isoformat():
            conflicts.append({"title": task["title"], "reason": "Due before this session"})
        elif block_end > end:
            conflicts.append({"title": task["title"], "reason": "Insufficient time in this session"})
        else:
            blocks.append(
                {
                    "title": task["title"],
                    "due": task["due"],
                    "start": cursor.strftime("%H:%M"),
                    "end": block_end.strftime("%H:%M"),
                }
            )
            cursor = block_end

    if not blocks:
        return {"status": "no_fit", "conflicts": conflicts}
    proposal = {
        "day": session_date.isoformat(),
        "start": start_time,
        "minutes": available_minutes,
        "blocks": blocks,
        "conflicts": conflicts,
    }
    if replaces is not None:
        proposal["replaces_plan_id"] = replaces
    plan_id = save_plan_draft(database, tasks, proposal, replaces=replaces)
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
    if status == "needs_deadlines":
        pending = ", ".join(result["tasks"])
        if chinese:
            return f"请先在任务栏补上截止日期，再重新排程：{pending}。"
        return f"Set these deadlines in Tasks, then ask for a plan again: {pending}."
    if status == "draft":
        count = len(result["blocks"])
        if chinese:
            return f"已生成 {count} 个学习时间块。请在 Plan 标签页查看草案并确认。"
        return f"The draft has {count} study blocks. Review and confirm it in the Plan tab."
    if status == "no_fit":
        conflicts = "; ".join(
            f"{item['title']} ({item['reason']})" for item in result["conflicts"]
        )
        if chinese:
            return f"这段时间排不下待办。请调整日期或可用时长。冲突：{conflicts}。"
        return f"No tasks fit. Choose a different date or time budget. Conflicts: {conflicts}."
    if status == "invalid_availability" and "reason" in result:
        if chinese:
            return f"没法排这个时间：{result['reason_zh']}请给出同一天内的开始时间和 30 到 360 分钟的时长。"
        return (
            f"That time doesn't work: {result['reason']} "
            "Give a start time and a 30–360 minute session that ends on the same day."
        )
    prompts = {
        "needs_availability": ("周末你有多少时间可以学习？", "How much time is available this weekend?"),
        "invalid_availability": (
            "请提供同一天内的开始时间和 30 到 360 分钟的时长。",
            "Give a start time and a 30–360 minute session that ends on the same day.",
        ),
        "no_tasks": ("请先导入或添加一条任务，再排计划。", "Import or add a task first."),
        "plan_changed": ("计划已更新，请查看最新草案。", "The plan changed. Review the latest draft."),
    }
    return prompts[status][0 if chinese else 1]
