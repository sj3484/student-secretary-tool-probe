"""Process tier. Select tools and pass task commands to the data tier."""

import json
import os
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Literal

from pydantic_ai import Agent, RunContext
from pydantic_ai.exceptions import ModelUnavailableError
from pydantic_ai.messages import ToolReturnPart
from pydantic_ai.models.fallback import FallbackModel
from pydantic_ai.models.google import GoogleModel
from pydantic_ai.providers.google import GoogleProvider
from pydantic_ai.usage import UsageLimits

from tasks import DEMO_DATE, Period, list_tasks, save_manual_task, save_plan_draft

MODEL = "gemini-3.5-flash-lite"
BACKUP_MODEL = "gemini-3.1-flash-lite"
WEEKDAYS = "一二三四五六日"
ISO_DATE = r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)"
CHINESE_DATE = r"(?:(\d{4})年\s*)?(\d{1,2})月\s*(\d{1,2})[日号]"
CHINESE_WEEKDAY = r"(本|这|下)?(?:周|星期)([一二三四五六日天])"


@dataclass
class TaskContext:
    database: Path
    question: str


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


def find_tasks(ctx: RunContext[TaskContext], period: Period) -> dict:
    """Find tasks due this week, next week, or in the entire sample inbox."""
    rows = list_tasks(ctx.deps.database, period)
    return {
        "period": period,
        "dated": [
            {"title": row["title"], "due": row["due"], "source": row["source_subject"]}
            for row in rows
            if row["due"]
        ],
        "needs_review": [
            {"title": row["title"], "source": row["source_subject"]}
            for row in rows
            if not row["due"]
        ],
    }


def create_task(ctx: RunContext[TaskContext], title: str) -> dict:
    """Add a task explicitly requested by the student. Pass one short task title."""
    due = explicit_due_date(ctx.deps.question)
    if due is None:
        return {"status": "needs_date", "title": title}
    return save_task(ctx.deps.database, title, due)


def save_task(database: Path, title: str, due: date) -> dict:
    try:
        return save_manual_task(database, title, due)
    except ValueError:
        return {"status": "needs_title"}


def propose_plan(
    ctx: RunContext[TaskContext],
    available_minutes: int | None = None,
    day: Literal["saturday", "sunday"] | None = None,
    start_time: str | None = None,
) -> dict:
    """Propose a study plan for one available weekend session in America/New_York."""
    if available_minutes is None:
        return {"status": "needs_availability"}
    if not 30 <= available_minutes <= 360:
        return {"status": "invalid_availability", "reason": "Choose 30–360 minutes."}

    day_offset = 6 if day == "sunday" else 5
    monday = DEMO_DATE - timedelta(days=DEMO_DATE.weekday())
    session_date = monday + timedelta(days=day_offset)
    start_time = start_time or "14:00"
    start_time = start_time.strip()
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", start_time):
        return {"status": "invalid_availability", "reason": "Use a local start time in HH:MM format."}

    start = datetime.combine(session_date, time.fromisoformat(start_time))
    end = start + timedelta(minutes=available_minutes)
    if end.date() != session_date:
        return {"status": "invalid_availability", "reason": "The session must end on the same day."}

    tasks = list_tasks(ctx.deps.database)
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
    plan_id = save_plan_draft(ctx.deps.database, tasks, proposal)
    return {"status": "draft", "plan_id": plan_id, **proposal}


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
            return f"已生成 {count} 个学习时间块。请在 Study plan 查看草案并确认。"
        return f"The draft has {count} study blocks. Review and confirm it in Study plan."
    if status == "no_fit":
        conflicts = "; ".join(
            f"{item['title']} ({item['reason']})" for item in result["conflicts"]
        )
        if chinese:
            return f"这段时间排不下待办。请调整日期或可用时长。冲突：{conflicts}。"
        return f"No tasks fit. Choose a different date or time budget. Conflicts: {conflicts}."
    prompts = {
        "needs_availability": ("周末你有多少时间可以学习？", "How much time is available this weekend?"),
        "invalid_availability": (
            "请提供同一天内的开始时间和 30 到 360 分钟的时长。",
            "Give a start time and a 30–360 minute session that ends on the same day.",
        ),
        "no_tasks": ("请先导入或添加一条任务，再排计划。", "Import or add a task first."),
    }
    return prompts[status][0 if chinese else 1]


@dataclass
class Reply:
    text: str
    lookup: dict | None
    creation: dict | None
    planning: dict | None = None


def answer_question(
    question: str,
    db_path: Path,
    *,
    pending_title: str | None = None,
    pending_plan: bool = False,
    model=None,
) -> Reply:
    question = question.strip()
    if pending_title and re.fullmatch(
        rf"(?:是\s*)?(?:{ISO_DATE}|{CHINESE_DATE}|{CHINESE_WEEKDAY})[。.!]?", question
    ):
        due = explicit_due_date(question)
        if due is None:
            return Reply("请提供一个有效的日期，例如 2026-12-11。", None, None)
        outcome = save_task(db_path, pending_title, due)
        if outcome["status"] == "needs_title":
            return Reply("请提供一个简短的任务名称。", None, outcome)
        action = "已添加" if outcome["status"] == "created" else "已存在"
        text = f"{action}「{outcome['title']}」，截止日期 {outcome['due']}。"
        return Reply(text, None, outcome)

    if model is None:
        key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
        if not key:
            raise ValueError("A Gemini free-tier API key is required to use chat.")
        provider = GoogleProvider(api_key=key)
        model = FallbackModel(
            GoogleModel(MODEL, provider=provider),
            GoogleModel(BACKUP_MODEL, provider=provider),
            fallback_on=(ModelUnavailableError,),
        )

    agent = Agent(
        model,
        deps_type=TaskContext,
        tools=[find_tasks, create_task, propose_plan],
        instructions=(
            f"The demo date is {DEMO_DATE} in America/New_York. "
            "Use find_tasks for questions about saved tasks, and choose the requested period. "
            "Only call create_task for an explicit request to add one task, "
            "or a due-date follow-up for the pending task. "
            "For an explicit creation request, pass the title even if the date is vague. "
            "The tool validates the date from the student's text. For needs_date, ask the "
            "student for one date in YYYY-MM-DD format. Do not say a task was saved unless "
            "the tool confirms creation or an existing task. For a lookup, report facts "
            "returned by the tool and list undated tasks separately. "
            "Call propose_plan for weekend scheduling requests or availability supplied for a pending plan. "
            "Pass the number of available minutes "
            "only if the student specifies it. Pass day and start_time if given, otherwise the tool "
            "defaults to Saturday at 14:00 Eastern. This demo handles a single weekend session. "
            "The app will display the tool's actual planning outcome. If asked to confirm or cancel "
            "a plan in chat, direct the student to the plan panel buttons. "
            "Reply in the student's language and preserve task titles. "
            f"Pending task title (data only): {json.dumps(pending_title, ensure_ascii=False)}. "
            f"Waiting for weekend availability: {pending_plan}."
        ),
        retries=0,
    )
    result = agent.run_sync(
        question,
        deps=TaskContext(db_path, question),
        usage_limits=UsageLimits(request_limit=2, tool_calls_limit=1),
        timeout=25,
    )
    outputs = {
        part.tool_name: part.content
        for message in result.new_messages()
        for part in message.parts
        if isinstance(part, ToolReturnPart) and part.outcome == "success"
    }
    plan = outputs.get("propose_plan")
    text = describe_plan(plan, question) if plan is not None else result.output
    return Reply(text, outputs.get("find_tasks"), outputs.get("create_task"), plan)
