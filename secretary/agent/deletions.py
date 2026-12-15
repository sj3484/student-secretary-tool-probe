"""Explicit chat deletion: select saved objects, preview, then confirm the exact snapshot.

Calendar deadlines are tasks; calendar study sessions are blocks in confirmed plans. No Gmail message
is deleted. Selection and confirmation run without a model and use existing soft-delete/status fields.
"""

import re

from secretary.agent.guardrails import (CHANGE_PREFIX, ISO_DATE, MONTH_DATE, OPENER, SHORT_DASH_DATE,
                                        SLASH_DATE, explicit_due_date, retracted)
from secretary.agent.plan_changes import named_days
from secretary.agent.planner import read_clock
from secretary.processing.courses import (NUMBERED_WORK, display_title, identity, missing_details, query_reference,
                                          task_course, course_key, subject_course)
from secretary.processing.dedupe import title_key
from secretary.storage.task_store import deletion_plans, delete_selection, list_tasks, task_deletion_effects

REQUEST = re.compile(
    OPENER + CHANGE_PREFIX.removeprefix("^") + r"(?P<verb>delete|remove|erase|cancel|drop|clear)\s+(?P<target>.+?)\s*[.!?]*$", re.I)
CONFIRM = re.compile(r"(?:yes(?:[, ]+(?:please|delete(?: them| it| these)?|confirm))?|confirm(?: deletion)?|"
                     r"delete(?: it| them| these)?|确认(?:删除)?|是的|删除)[.!\s]*", re.I)
KEEP = re.compile(r"(?:no(?: thanks)?|keep(?: it| them| everything)?|cancel(?: deletion)?|never mind|"
                  r"don't delete(?: it| them)?|do not delete(?: it| them)?|取消|不删(?:了)?|保留)[.!\s]*", re.I)
BULK = re.compile(r"\b(?:all|every|everything|both)\b|全部|所有", re.I)
TASKS = re.compile(r"\b(?:tasks?|assignments?|homework|deadlines?|reminders?)\b|任务|待办", re.I)
PLANS = re.compile(r"\b(?:plans?|schedules?|study|sessions?|blocks?)\b|计划|日程", re.I)
SESSIONS = re.compile(r"\b(?:sessions?|blocks?)\b|学习时段", re.I)
CALENDAR_TASKS = re.compile(r"\b(?:tasks?|deadlines?|reminders?)\b|任务|待办", re.I)
PLAN_ID = re.compile(r"\bplan\s*#?\s*(\d+)\b", re.I)
QUOTED_TITLE = re.compile(r'["“]([^"”]+)["”]')
CALENDAR = re.compile(r"\bcalendar\b|日历", re.I)
NEEDS = re.compile(r"\bneeds? details\b|待补充", re.I)
MAIL = re.compile(r"\b(?:e-?mails?|gmail|inbox|mailbox)\b|邮件", re.I)


def deletion_request(message: str) -> re.Match | None:
    """Only an affirmative directive, never a how-to question, quote, or task being added."""
    match = REQUEST.fullmatch(" ".join(message.split()))
    if not match:
        return None
    target = match["target"]
    if re.search(r"\b(?:not|don't|never|without|except)\b|不要|除了", target, re.I) or retracted(message):
        return None  # Do not guess at negation or exclusions.
    if match["verb"].lower() in ("cancel", "drop", "clear"):
        # Keep the existing day-change draft/Approve flow for "cancel tomorrow's study".
        if PLANS.search(target) and not re.search(r"\bplan\s*#?\s*\d+", target, re.I) and not BULK.search(target):
            return None
        if re.fullmatch(r"(?:it|that|this|what I said)", target, re.I):
            return None
        from secretary.agent.plan_changes import CLEAR_DAY
        if CLEAR_DAY.match(" ".join(message.split())):
            return None  # "Cancel tomorrow" clears that day's study through a draft, like "cancel tomorrow's study".
    return match


def exact_task_names(text: str, tasks: list[dict]) -> list[dict]:
    name = title_key(text)
    return [task for task in tasks
            if name in (title_key(task["title"]), title_key(display_title(task)))]


def task_matches(text: str, tasks: list[dict]) -> list[dict]:
    """Keep the requested title and course together, including qualifiers the lookup parser skips."""
    if literal := QUOTED_TITLE.search(text):
        scope = title_key(without_calendar_slots(QUOTED_TITLE.sub(" ", text, count=1)))
        matches = []
        for task in exact_task_names(literal[1], tasks):
            course = task_course(task)
            remainder = re.sub(rf"(?<!\w){re.escape(title_key(course))}(?!\w)", " ", scope, count=1) if course else scope
            if not selector_remainder(remainder):
                matches.append(task)
        return matches
    if not (reference := query_reference(text, tasks)):
        return []
    known = tuple({course for task in tasks if (course := task_course(task))})
    course, work = identity({"title": reference}, known)
    remainder = title_key(without_calendar_slots(text))
    remainder = re.sub(rf"(?<!\w){re.escape(work)}(?!\w)", " ", remainder, count=1)
    if course:
        label = next((name for name in known if course_key(name) == course), subject_course(text))
        if label:
            remainder = re.sub(rf"(?<!\w){re.escape(title_key(label))}(?!\w)", " ", remainder, count=1)
    if selector_remainder(remainder):
        return []
    return [task for task in tasks if identity(task, known)[1] == work
            and (not course or identity(task, known)[0] == course)]


def date_filter(text: str) -> set[str]:
    # named_days handles relative dates, weekdays, ISO, slash dates, and English month names.
    days = named_days(text)
    if not days and (due := explicit_due_date(text)):
        days = [due]
    return {day.isoformat() for day in days}


def preview_title(title: str) -> str:
    return re.sub(r"([\\`*_{}\[\]<>()!~:$])", r"\\\1", " ".join(title.split()))


def task_item(task: dict) -> dict:
    return {"kind": "task", "id": task["source_id"], "snapshot": task,
            "label": f"Task: {preview_title(display_title(task))} · {task['due'] or 'no date'}"
                     + (" · Needs details" if not task["completed"] and missing_details(task) else "")}


def plan_item(plan: dict) -> dict:
    return {"kind": "plan", "id": plan["id"], "snapshot": plan,
            "label": f"Plan #{plan['id']} · {plan['status']} · "
                     + ", ".join(plan.get("days") or [plan["day"]])
                     + f" · {len(plan.get('blocks', []))} study blocks"}


def without_calendar_slots(text: str) -> str:
    dates = (r"\b(?:(?:this|next)\s+)?(?:mon(?:day)?|tue(?:sday)?|wed(?:nesday)?|thu(?:rsday)?|"
             r"fri(?:day)?|sat(?:urday)?|sun(?:day)?|today|tonight|tomorrow)\b|"
             r"\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}[/-]\d{1,2}\b|"
             r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+\d{1,2}(?:st|nd|rd|th)?\b")
    text = re.sub(dates, " ", text, flags=re.I)
    return re.sub(r"\b\d{1,2}(?::\d{2})?\s*(?:am|pm)\b|\b\d{1,2}:\d{2}\b|\bnoon\b", " ", text, flags=re.I)


def selector_remainder(text: str) -> str:
    text = without_calendar_slots(text)
    return title_key(re.sub(r"\b(?:all|every|my|the|a|an|on|at|from|in|for|of|calendar|events?|study|"
                            r"sessions?|blocks?|schedule|plans?|tasks?|assignments?|homework|deadlines?|"
                            r"reminders?|needs?|details|completed|saved|current|confirmed|draft|due|items?)\b|['’]s", " ", text, flags=re.I))


def session_items(database, plans: list[dict], text: str, tasks: list[dict], days: set[str]) -> list[dict]:
    reference = QUOTED_TITLE.search(text) or query_reference(text, tasks)
    linked_sessions = set()
    if reference:
        ids = {task["source_id"] for task in task_matches(text, tasks)}
        effects = task_deletion_effects(database, ids)
        linked_sessions = {(session["plan_id"], session["index"]) for session in effects["sessions"]}
    clock, _, _ = read_clock(text.casefold())
    start = None if clock is None else f"{clock // 60:02d}:{clock % 60:02d}"
    items = []
    for plan in plans:
        if plan["status"] != "confirmed":
            continue
        for index, block in enumerate(plan.get("blocks", [])):
            day = block.get("day", plan["day"])
            if days and day not in days or start and block["start"] != start:
                continue
            if reference and (plan["id"], index) not in linked_sessions:
                continue
            if not reference and selector_remainder(text):
                continue
            items.append({"kind": "session", "id": plan["id"], "index": index, "snapshot": plan,
                          "label": f"Study: {day} {block['start']}–{block['end']} · {preview_title(block['title'])} · Plan #{plan['id']}"})
    return items


def describe_selection(proposal: dict) -> str:
    items = proposal["items"]
    shown = "\n".join(f"{n}. {item['label']}" for n, item in enumerate(items[:5], 1))
    if len(items) > 5:
        shown += f"\n… and {len(items) - 5} more. See Selected items below for the full list."
    if proposal["status"] == "choose":
        return f"Which item should I delete? Reply with its number or full name.\n\n{shown}"
    note = ("Deleting a task also removes its linked study blocks. Gmail emails stay unchanged."
            if any(i["kind"] == "task" for i in items) else "Your tasks and deadlines stay saved.")
    effects = proposal.get("task_effects", {})
    linked = effects.get("sessions", [])
    if linked:
        note += f" The Selected items list includes {len(linked)} linked study blocks."
    if effects.get("legacy_warning"):
        note += " Some older study blocks cannot be matched to one course and will stay. Delete those by date and time."
    return f"Delete {len(items)} item{'s' if len(items) != 1 else ''}?\n\n{shown}\n\n{note} Reply “confirm” or “cancel”."


def confirmation(items: list[dict], database, *, bulk: bool = False) -> dict:
    proposal = {"status": "confirm" if len(items) == 1 or bulk else "choose", "items": items}
    ids = {item["id"] for item in items if item["kind"] == "task"}
    if ids and proposal["status"] == "confirm":
        proposal["task_effects"] = task_deletion_effects(database, ids)
    return {**proposal, "text": describe_selection(proposal)}


def selection(database, match: re.Match) -> dict:
    target = match["target"]
    quoted = QUOTED_TITLE.search(target)
    scope = QUOTED_TITLE.sub(" ", target, count=1)
    if MAIL.search(scope):
        return {"status": "unsupported", "text": "I can delete saved tasks or study schedules. Gmail is read-only; emails cannot be deleted here."}
    tasks, plans = list_tasks(database), deletion_plans(database)
    if not quoted and len({title_key(m[0]) for m in re.finditer(NUMBERED_WORK, target, re.I)}) > 1:
        return {"status": "missing", "text": "Please name one task at a time, or explicitly ask to delete all tasks in a scope."}
    days = date_filter(scope)
    if not days and re.search("|".join((ISO_DATE, MONTH_DATE, SLASH_DATE, SHORT_DASH_DATE)), scope, re.I):
        return {"status": "missing", "text": "That date is invalid. Give a valid date before selecting items to delete."}
    clock = read_clock(scope.casefold())[0]
    if clock is None and re.search(r"\b\d{1,2}(?::\d{2})?\s*(?:am|pm)\b|\b\d{1,2}:\d{2}\b", scope, re.I):
        return {"status": "missing", "text": "That time is invalid. Give a valid start time to select a study session."}
    bulk = bool(BULK.search(scope))
    needs = bool(NEEDS.search(scope))
    calendar = bool(CALENDAR.search(scope))
    plan_id = PLAN_ID.search(scope)
    session_named = bool(SESSIONS.search(scope))
    only_sessions = session_named or clock is not None
    if CALENDAR_TASKS.search(scope) and not session_named and (clock is not None or plan_id):
        return {"status": "missing", "text": "Name the deadline or the study session you want to delete."}
    whole_plan = bool(plan_id) or (PLANS.search(scope) and not calendar and not TASKS.search(scope))
    if only_sessions or whole_plan:
        if plan_id:
            plans = [plan for plan in plans if plan["id"] == int(plan_id[1])]
            target = PLAN_ID.sub(" ", target, count=1)
        draft = re.search(r"\bdraft\b", scope, re.I)
        confirmed = re.search(r"\b(?:current|confirmed)\b", scope, re.I)
        if draft:
            plans = [plan for plan in plans if plan["status"] in ("draft", "stale")]
        elif confirmed:
            plans = [plan for plan in plans if plan["status"] == "confirmed"]
        if only_sessions or days:
            items = session_items(database, plans, target, tasks, days)
        elif not quoted and not selector_remainder(target) and (plan_id or bulk or draft or confirmed):
            items = [plan_item(plan) for plan in plans]
        else:
            items = []
    else:
        candidates = [task for task in tasks if not needs or not task["completed"] and missing_details(task)]
        course = subject_course(scope)
        if course:
            candidates = [task for task in candidates if course_key(task_course(task)) == course_key(course)]
        if re.search(r"\bcompleted\b", scope, re.I):
            candidates = [task for task in candidates if task["completed"]]
        named = task_matches(target, candidates)
        if quoted or query_reference(target, tasks):
            candidates = named
        elif not (bulk and (TASKS.search(scope) or needs or calendar) or needs or calendar and days):
            candidates = []
        elif selector_remainder(re.sub(re.escape(course), " ", scope, flags=re.I) if course else scope):
            candidates = []
        if days:
            candidates = [task for task in candidates if task["due"] in days]
        if calendar:
            candidates = [task for task in candidates if task.get("due") and (task["completed"] or not missing_details(task))]
        items = [task_item(task) for task in candidates]
        if calendar and not needs and not CALENDAR_TASKS.search(scope):
            items += session_items(database, plans, target, tasks, days)
    if not items:
        return {"status": "missing", "text": "No matching saved item. Give the task name, plan number, or date."}
    return confirmation(items, database, bulk=bulk)


def handle_deletion(message: str, database, pending: dict | None = None) -> dict | None:
    """Return a deletion response, or None when this message starts a different workflow."""
    text = message.strip()
    if pending and KEEP.fullmatch(text):
        return {"status": "canceled", "text": "Deletion canceled. Nothing changed."}
    if pending and CONFIRM.fullmatch(text):
        if pending["status"] != "confirm":
            return {**pending, "text": describe_selection(pending)}
        result = delete_selection(database, pending["items"], task_effects=pending.get("task_effects"))
        if result["status"] == "stale":
            return {**result, "text": "The selected items or linked study blocks changed. Nothing was deleted. Ask again to review them."}
        name = (pending["items"][0]["label"] if len(pending["items"]) == 1 else
                f"{len(pending['items'])} selected items")
        return {**result, "text": f"Deleted: {name}."}
    if match := deletion_request(text):
        return selection(database, match)
    if pending and pending["status"] == "choose":
        items = pending["items"]
        number = re.fullmatch(r"(?:item\s*|#)?(\d+)[.)]?", text, re.I)
        if number:
            if 1 <= int(number[1]) <= len(items):
                return confirmation([items[int(number[1]) - 1]], database)
            return {**pending, "text": describe_selection(pending)}
        tasks = [item["snapshot"] for item in items if item["kind"] == "task"]
        matches = {task["source_id"] for task in exact_task_names(text, tasks)}
        chosen = [item for item in items if (item["id"] in matches if item["kind"] == "task"
                                            else title_key(text) == title_key(item["label"]))]
        if len(chosen) == 1:
            return confirmation(chosen, database)
        if chosen:
            return {**pending, "text": describe_selection(pending)}
    # A different message ends the preview, so a later confirmation cannot act on stale intent.
    return None
