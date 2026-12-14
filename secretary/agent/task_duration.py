"""Explicit chat estimate edits, with a pending operation kept through task disambiguation."""
import re
from decimal import Decimal, InvalidOperation

from secretary.agent.guardrails import email_sync_requested, retracted, task_lookup_requested
from secretary.agent.planner import ENGLISH_NUMBER
from secretary.agent.tools import planning_requested
from secretary.processing.courses import course_key, display_title, task_course
from secretary.processing.dedupe import title_key
from secretary.storage.task_store import adjust_task_estimate, list_tasks

NUMBER = r"(?:[+-]?\d+(?:\.\d+)?|one|two|three|four|five|six|seven|eight|nine|ten|an?|half|半|一|二|两|三|四|五|六|七|八|九|十)"
HOUR = r"(?:hours?|hrs?|h\b|个?小时|钟头)"
MINUTE = r"(?:minutes?|mins?|m\b|分钟)"
DURATION = rf"(?:(?:half\s+(?:an?\s+)?hour|半个?小时|半小时)|{NUMBER}\s*{HOUR}(?:\s*(?:and\s+)?(?:a\s+half|{NUMBER}\s*{MINUTE}))?|{NUMBER}\s*{MINUTE})"
CN = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10, "半": .5}


def amount(text: str) -> int | None:
    text = text.lower().strip()
    if re.fullmatch(r"half\s+(?:an?\s+)?hour|半个?小时|半小时", text):
        return 30
    total = Decimal(0)
    for number, unit in re.findall(rf"({NUMBER})\s*({HOUR}|{MINUTE})", text, re.I):
        try:
            value = Decimal(str(CN.get(number, ENGLISH_NUMBER.get(number, .5 if number == "half" else number))))
        except InvalidOperation:
            return None
        if value < 0:
            return None
        total += value * (60 if re.fullmatch(HOUR, unit, re.I) else 1)
    if re.search(r"and\s+a\s+half$", text):
        total += 30
    return int(total) if total == int(total) else None


def duration_request(message: str) -> dict | None:
    text = message.strip().rstrip(".!?。！")
    if re.search(r"\b(?:don't|do not|not|never mind|cancel|forget|if|suppose|example)\b|不要|别给|取消|算了|假如|如果", text, re.I):
        return None
    if re.match(r"(?:how|what|when|why|can i|could i|is |does |tell me|show me)\b|怎么|如何|能不能告诉", text, re.I):
        return None
    text = re.sub(r"^(?:please\s+|(?:can|could|would) you\s+)+", "", text, flags=re.I)
    patterns = [
        ("add", rf"add\s+(?:(?:an?\s+)?(?:extra|another)\s+)?(?P<duration>{DURATION})\s*(?:more\s+|extra\s+)?(?:to|for|on)\s+(?P<ref>.+)"),
        ("add", rf"(?:i\s+)?(?:need|want)\s+(?:an?\s+)?(?:extra|another)\s+(?P<duration>{DURATION})\s+(?:on|for|to)\s+(?P<ref>.+)"),
        ("add", rf"(?:give|allow)\s+(?P<ref>.+?)\s+(?:an?\s+)?(?:extra|another)\s+(?P<duration>{DURATION})"),
        ("add", rf"increase\s+(?:the\s+)?(?:time|estimate|duration)\s+(?:for|of)\s+(?P<ref>.+?)\s+by\s+(?P<duration>{DURATION})"),
        ("add", rf"(?P<ref>.+?)\s+(?:needs?|takes?|will take)\s+(?:an?\s+)?(?:extra|another)\s+(?P<duration>{DURATION})"),
        ("add", rf"increase\s+(?P<ref>.+?)\s+by\s+(?P<duration>{DURATION})"),
        ("add", rf"(?P<ref>.+?)\s+(?:needs?|will take|takes?)\s+(?P<duration>{DURATION})\s+(?:more|longer)"),
        ("add", rf"(?:给|为)?(?P<ref>.+?)(?:加多|多加|再加|增加|加|需要多花|要多花|再多)\s*(?P<duration>{DURATION})"),
        ("set", rf"(?:set|change|update)\s+(?:the\s+)?(?:estimate|duration|estimated time|time)\s+(?:for|of)\s+(?P<ref>.+?)\s+to\s+(?P<duration>{DURATION})"),
        ("set", rf"(?:把|将)?(?P<ref>.+?)(?:的)?(?:预计时间|预计时长|预估时间|时间)(?:改成|改为|设为|设置为)\s*(?P<duration>{DURATION})"),
    ]
    for mode, pattern in patterns:
        if match := re.fullmatch(pattern, text, re.I):
            reference = re.sub(r"^(?:my|the)\s+", "", match['ref'].strip(), flags=re.I).strip(" '’\"")
            reference = re.sub(r"的$", "", reference).strip()
            return {"mode": mode, "minutes": amount(match['duration']), "reference": reference}
    return None


def pending_answer(message: str) -> bool:
    """A new question/action leaves this edit, rather than being consumed as a task selection."""
    return not (task_lookup_requested(message) or email_sync_requested(message) or planning_requested(message)
                or re.match(r"(?:what|when|why|how|show|list|add|delete|rename|mark)\b|添加|删除|查询|什么时候|截止", message, re.I))


def edit_duration(workflow, request: dict, *, pending: dict | None = None, answer: str = "") -> str:
    """Resolve a task with the existing retrieval tool; only an explicit selected task can be updated."""
    if request["minutes"] is None or request["minutes"] <= 0:
        return "Give a positive whole number of minutes, for example ‘add 30 minutes to HW3’."
    workflow.driver = "app"
    reference = request["reference"]
    if pending:
        allowed = pending["choices"]
        selection = answer.strip().rstrip(".!。")
        index = re.fullmatch(r"(?:#|number\s+|第)?\s*(\d+)(?:个)?", selection, re.I)
        if index and 1 <= int(index[1]) <= len(allowed):
            reference = allowed[int(index[1]) - 1]
        else:
            candidates = [t for t in list_tasks(workflow.database) if t["source_id"] in allowed]
            direct = [t for t in candidates if title_key(display_title(t)) == title_key(selection)]
            course = [t for t in candidates if course_key(task_course(t)) == course_key(selection)]
            chosen = direct or course
            reference = chosen[0]["source_id"] if len(chosen) == 1 else selection
    context = workflow.retrieve_context(task_id=reference)
    if context.get("status") == "ambiguous_task":
        choices = context["choices"]
        if pending:
            choices = [t for t in choices if t["task_id"] in pending["choices"]]
        if len(choices) > 1:
            workflow.clarify = {"kind": "task_duration", "request": request,
                                "choices": [t["task_id"] for t in choices]}
            rows = [f"{i}. {t['title']} · {t['due'] or 'no due date'}" for i, t in enumerate(choices, 1)]
            operation = f"add {request['minutes']} minutes to" if request["mode"] == "add" else f"set the {request['minutes']}-minute estimate for"
            return "\n".join([f"Which task should I {operation}?", *rows, "Reply with its number or course."])
        if len(choices) == 1:
            context = workflow.retrieve_context(task_id=choices[0]["task_id"])
    task = context.get("task")
    if not task or (pending and task["task_id"] not in pending["choices"]):
        if pending:
            workflow.clarify = pending
            return "That doesn’t identify one of the listed tasks. Reply with its number or full course and task name."
        return f"No saved task matches {request['reference']}. Give its course and task name."
    result = adjust_task_estimate(workflow.database, task["task_id"], request["minutes"], relative=request["mode"] == "add")
    note = result["status"] + (f" · {result['before']} → {result['after']} min" if result["status"] == "updated" else "")
    workflow.log("update_task_estimate", task['task_id'], note)
    if result["status"] == "invalid":
        return "The total estimate must be between 5 and 1,440 minutes. Nothing changed."
    if result["status"] == "completed":
        return "That task is already completed. Reopen it in Tasks before changing its estimate."
    if result["status"] == "not_study":
        return "That item isn’t a study task, so it has no study-time estimate."
    if result["status"] != "updated":
        return "The task is no longer available. Nothing changed."
    # A deterministic acknowledgement: do not turn an edit into a new task or a study-plan write.
    return f"{task['title']} · {result['before']} → {result['after']} min. Replan to update any confirmed study sessions."
