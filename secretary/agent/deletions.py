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
                                          task_course, course_key)
from secretary.processing.dedupe import title_key
from secretary.storage.task_store import deletion_plans, delete_selection, list_tasks

REQUEST = re.compile(
    OPENER + CHANGE_PREFIX.removeprefix("^") + r"(?P<verb>delete|remove|erase|cancel|drop|clear)\s+(?P<target>.+?)\s*[.!?]*$", re.I)
CONFIRM = re.compile(r"(?:yes(?:[, ]+(?:please|delete(?: them| it| these)?|confirm))?|confirm(?: deletion)?|"
                     r"delete(?: it| them| these)?|确认(?:删除)?|是的|删除)[.!\s]*", re.I)
KEEP = re.compile(r"(?:no(?: thanks)?|keep(?: it| them| everything)?|cancel(?: deletion)?|never mind|"
                  r"don't delete(?: it| them)?|do not delete(?: it| them)?|取消|不删(?:了)?|保留)[.!\s]*", re.I)
BULK = re.compile(r"\b(?:all|every|everything|both)\b|全部|所有", re.I)
TASKS = re.compile(r"\b(?:tasks?|assignments?|homework|deadlines?|reminders?)\b|任务|待办", re.I)
PLANS = re.compile(r"\b(?:plans?|schedules?|study|sessions?|blocks?)\b|计划|日程", re.I)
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
    return match


def task_matches(text: str, tasks: list[dict]) -> list[dict]:
    """Match a normalized assignment and its course. Never choose among matching rows."""
    reference = query_reference(text, tasks)
    known = tuple({c for task in tasks if (c := task_course(task))})
    if reference:
        course, work = identity({"title": reference}, known)
        return [task for task in tasks if identity(task, known)[1] == work
                and (not course or identity(task, known)[0] == course)]
    # A fully quoted literal title can be used even when it contains interface words such as "plan".
    literal = re.search(r"[\"“](.+?)[\"”]", text)
    if literal:
        return [task for task in tasks if title_key(display_title(task)) == title_key(literal[1])
                or title_key(task["title"]) == title_key(literal[1])]
    return []


def date_filter(text: str) -> set[str]:
    # named_days handles relative dates, weekdays, ISO, slash dates, and English month names.
    days = named_days(text)
    if not days and (due := explicit_due_date(text)):
        days = [due]
    return {day.isoformat() for day in days}


def task_item(task: dict) -> dict:
    return {"kind": "task", "id": task["source_id"], "snapshot": task,
            "label": f"Task: {display_title(task)} · {task['due'] or 'no date'}"
                     + (" · Needs details" if not task["completed"] and missing_details(task) else "")}


def plan_item(plan: dict) -> dict:
    return {"kind": "plan", "id": plan["id"], "snapshot": plan,
            "label": f"Plan #{plan['id']} · {plan['status']} · "
                     + ", ".join(plan.get("days") or [plan["day"]])
                     + f" · {len(plan.get('blocks', []))} study blocks"}


def selector_remainder(text: str) -> str:
    dates = (r"\b(?:(?:this|next)\s+)?(?:mon(?:day)?|tue(?:sday)?|wed(?:nesday)?|thu(?:rsday)?|"
             r"fri(?:day)?|sat(?:urday)?|sun(?:day)?|today|tonight|tomorrow)\b|"
             r"\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}[/-]\d{1,2}\b|"
             r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+\d{1,2}(?:st|nd|rd|th)?\b")
    text = re.sub(dates, " ", text, flags=re.I)
    text = re.sub(r"\b\d{1,2}(?::\d{2})?\s*(?:am|pm)\b|\b\d{1,2}:\d{2}\b", " ", text, flags=re.I)
    return title_key(re.sub(r"\b(?:all|every|my|the|a|an|on|at|from|in|for|of|calendar|events?|study|"
                            r"sessions?|blocks?|schedule|plans?|tasks?|assignments?|homework|deadlines?|"
                            r"reminders?|needs?|details|completed|saved|current|confirmed|draft)\b|['’]s", " ", text, flags=re.I))


def session_items(plans: list[dict], text: str, tasks: list[dict], days: set[str]) -> list[dict]:
    # Sessions can be selected by a task name, date, and/or start time.
    matched = task_matches(text, tasks)
    ids = {task["source_id"] for task in matched}
    reference = query_reference(text, tasks)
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
            if reference:
                linked = block.get("task_id")
                if not linked:
                    legacy = [task for task in tasks if task["title"] == block["title"] and task["due"] == block["due"]]
                    linked = legacy[0]["source_id"] if len(legacy) == 1 else None
                if linked not in ids:
                    continue
            if not reference:
                # Don't silently ignore an unknown name ("delete nonexistent event tomorrow").
                if selector_remainder(text):
                    continue
            items.append({"kind": "session", "id": plan["id"], "index": index, "snapshot": plan,
                          "label": f"Study: {day} {block['start']}–{block['end']} · {block['title']} · Plan #{plan['id']}"})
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
    if proposal.get("legacy_warning"):
        note += " Some older study blocks cannot be matched to one course; they will stay. Delete those by date and time."
    return f"Delete {len(items)} item{'s' if len(items) != 1 else ''}?\n\n{shown}\n\n{note} Reply “confirm” or “cancel”."


def confirmation(items: list[dict], database, *, bulk: bool = False) -> dict:
    proposal = {"status": "confirm" if len(items) == 1 or bulk else "choose", "items": items}
    ids = {i["id"] for i in items if i["kind"] == "task"}
    if ids:
        tasks = list_tasks(database)
        for plan in deletion_plans(database):
            for block in plan.get("blocks", []) if plan["status"] == "confirmed" else []:
                matches = {t["source_id"] for t in tasks if t["title"] == block["title"] and t["due"] == block["due"]}
                if not block.get("task_id") and matches & ids and not matches <= ids:
                    proposal["legacy_warning"] = True
    return {**proposal, "text": describe_selection(proposal)}


def selection(message: str, database, match: re.Match) -> dict:
    target = match["target"]
    if MAIL.search(target) and not CALENDAR.search(target):
        return {"status": "unsupported", "text": "I can delete saved tasks or study schedules. Gmail is read-only; emails cannot be deleted here."}
    tasks, plans = list_tasks(database), deletion_plans(database)
    if len({title_key(m[0]) for m in re.finditer(NUMBERED_WORK, target, re.I)}) > 1:
        return {"status": "missing", "text": "Please name one task at a time, or explicitly ask to delete all tasks in a scope."}
    quoted = bool(re.search(r'["“].+?["”]', target))
    days = date_filter(target) if not quoted else set()
    if not quoted and not days and re.search("|".join((ISO_DATE, MONTH_DATE, SLASH_DATE, SHORT_DASH_DATE)), target, re.I):
        return {"status": "missing", "text": "That date is invalid. Give a valid date before selecting items to delete."}
    if not quoted and re.search(r"\b\d{1,2}(?::\d{2})?\s*(?:am|pm)\b|\b\d{1,2}:\d{2}\b", target, re.I) and read_clock(target.casefold())[0] is None:
        return {"status": "missing", "text": "That time is invalid. Give a valid start time to select a study session."}
    bulk = bool(BULK.search(target)) and not quoted
    needs = bool(NEEDS.search(target)) and not quoted
    calendar = bool(CALENDAR.search(target)) and not quoted
    plan_id = re.search(r"\bplan\s*#?\s*(\d+)\b", target, re.I) if not quoted else None
    items = []
    if plan_id:
        items = [plan_item(plan) for plan in plans if plan["id"] == int(plan_id[1])]
    elif PLANS.search(target) and not calendar and not TASKS.search(target) and not quoted:
        if not query_reference(target, tasks) and selector_remainder(target):
            return {"status": "missing", "text": "Give a plan number, a date, or say “delete all plans”."}
        if not days and not bulk and not re.search(r"\b(?:draft|current|confirmed)\b", target, re.I):
            return {"status": "missing", "text": "Which plan? Give its number, a date, or say “delete all plans”."}
        if re.search(r"\bdraft\b", target, re.I):
            items = [plan_item(plan) for plan in plans if plan["status"] in ("draft", "stale")]
        elif days or re.search(r"\b(?:sessions?|blocks?)\b", target, re.I):
            items = session_items(plans, target, tasks, days)
        else:
            items = [plan_item(plan) for plan in plans if bulk or plan["status"] == "confirmed"]
    else:
        candidates = [task for task in tasks if not needs or not task["completed"] and missing_details(task)]
        # A course-only bulk scope must never widen to other courses, even if no matching task exists.
        from secretary.processing.courses import subject_course
        course = subject_course(target)
        if course:
            candidates = [task for task in candidates if course_key(task_course(task)) == course_key(course)]
        if re.search(r"\bcompleted\b", target, re.I):
            candidates = [task for task in candidates if task["completed"]]
        named = task_matches(target, candidates)
        reference = query_reference(target, candidates)
        if reference or quoted:
            candidates = named
        elif not (bulk and (TASKS.search(target) or needs or calendar) or needs or
                  calendar and days):
            candidates = []
        elif selector_remainder(re.sub(re.escape(course), " ", target, flags=re.I) if course else target):
            candidates = []  # e.g. "delete all important tasks" needs an explicit supported scope.
        if days:
            candidates = [task for task in candidates if task["due"] in days]
        if calendar:
            candidates = [task for task in candidates if task.get("due") and (task["completed"] or not missing_details(task))]
        items = [task_item(task) for task in candidates]
        if calendar:
            items += session_items(plans, target, tasks, days)
    if not items:
        return {"status": "missing", "text": "No matching saved item. Give the task name, plan number, or date."}
    # Plural dates alone are not authorization to delete every matching object. Explicit "all" is.
    return confirmation(items, database, bulk=bulk)


def handle_deletion(message: str, database, pending: dict | None = None) -> dict | None:
    """Return a deletion response, or None when this message starts a different workflow."""
    text = message.strip()
    if pending and KEEP.fullmatch(text):
        return {"status": "canceled", "text": "Deletion canceled. Nothing changed."}
    match = deletion_request(text)
    if match:
        return selection(text, database, match)
    if not pending:
        return None
    if pending["status"] == "confirm" and CONFIRM.fullmatch(text):
        result = delete_selection(database, pending["items"])
        if result["status"] == "stale":
            return {**result, "text": "The selected items changed. Nothing was deleted; ask again to review the current items."}
        name = (pending["items"][0]["label"] if len(pending["items"]) == 1 else
                f"{len(pending['items'])} selected items")
        return {**result, "text": f"Deleted: {name}."}
    if pending["status"] == "choose":
        items = pending["items"]
        number = re.fullmatch(r"(?:item\s*|#)?(\d+)[.)]?", text, re.I)
        chosen = [items[int(number[1]) - 1]] if number and 1 <= int(number[1]) <= len(items) else []
        if not number and not re.match(r"(?:what|when|why|how|show|list|add|plan|check)\b", text, re.I):
            matches = task_matches(text, [i["snapshot"] for i in items if i["kind"] == "task"])
            chosen = [i for i in items if i["kind"] == "task" and i["id"] in {t["source_id"] for t in matches}]
            chosen += [i for i in items if i["kind"] != "task" and title_key(text) == title_key(i["label"])]
        if len(chosen) == 1:
            return confirmation(chosen, database)
        if number or CONFIRM.fullmatch(text) or chosen:
            return {**pending, "text": describe_selection(pending)}
    if CONFIRM.fullmatch(text):
        return {**pending, "text": describe_selection(pending)}
    # A new question abandons the pending deletion, so a later "yes" cannot act on stale intent.
    return None
