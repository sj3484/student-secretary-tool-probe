"""Layer 4 · Changes to a confirmed study plan asked for in chat.

Three kinds, read by rules from the student's words, never by the model:
- clear a day: "Something came up tomorrow, cancel my study sessions", "I can't study Friday";
- move a day: "Move tomorrow's study time to Saturday" (Saturday gets the time tomorrow had), or with a new
  time, "Move tomorrow's study to Monday at 3pm", "... to Monday from 15:00 for 1 hour";
- change a day's time: "I only have 1 hour tomorrow now", "Start tomorrow's sessions at 4pm instead",
  "Override my plan for tomorrow: 2 hours from 19:00".

Busy for part of a day ("I'm busy from 12 to 2 tomorrow") is not changed in chat: study blocks are edited by
hand in Plan → Edit schedule, so the reply says which sessions overlap and where to change them.

Each change is an ordinary draft built by make_plan. Approving it replaces only the days it names
(resolve_plan), so these requests need no new tool, no delete permission and no second approval path:
the Approve button still makes every change.
"""

import re
from datetime import date

from secretary.agent.planner import (current_date, days_named, horizon_days, invalid, make_plan, parse_availability,
                                     read_clock, relative_days)
from secretary.storage.task_store import confirmed_plans

DAY_WORDS = (r"(?:(?:this|next)\s+)?(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*|today|tonight|tomorrow|\d{4}-\d{2}-\d{2}|"
             r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s+\d{1,2}(?:st|nd|rd|th)?|\d{1,2}/\d{1,2}")
STUDY_WORDS = r"(?:study(?:ing)?|sessions?|plans?|schedule|blocks?|study time)"
CLEAR = re.compile(
    r"\b(?:cancel|clear|skip|drop|scrap|free up|remove|delete|call off|undo)\b[^.!?]{0,40}?\b" + STUDY_WORDS + r"\b"
    r"|\b(?:can['’]?t|cannot|can not|won['’]?t be able to|unable to|not able to|don['’]?t have time to)\s+study\b"
    r"|\bno (?:time to study|studying|study)\b"
    r"|\bsomething (?:came|has come|just came) up\b"
    r"|\b(?:i['’]?m|i am|i['’]?ll be|i will be)\s+(?:busy|sick|ill|away|out of town|traveling|travelling)\b",
    re.I,
)
# Asks to cancel study time outright (as opposed to "I'm busy tomorrow", which may be about something else).
EXPLICIT_CLEAR = re.compile(r"\b(?:cancel|clear|skip|drop|scrap|free up|remove|delete|call off|undo)\b", re.I)
MOVE = re.compile(
    r"\b(?:move|shift|push|reschedule|switch)\b(?P<what>[^.!?]{0,60}?)\b(?:to|until|till)\s+(?P<to>" + DAY_WORDS + r")\b",
    re.I,
)
CHANGE = re.compile(
    r"\b(?:only have|only got|instead|change|replace|override|update|start|make it|shorten|extend|lengthen|cut|reduce|trim|now|more|extra)\b",
    re.I,
)
# "Cancel tomorrow", "skip Monday, ...": a bare day after the verb, not "cancel tomorrow's quiz".
CLEAR_DAY = re.compile(r"\b(?:cancel|clear|skip|scrap|call off|drop)\s+(?:my\s+|the\s+)?(?:" + DAY_WORDS
                       + r")(?=\s*(?:$|[.,;!?]|and\b|then\b|so\b|but\b))", re.I)
# "Extend tomorrow's study by an hour", "1 more hour on Monday", "cut Monday by 30 minutes": a change relative
# to the confirmed session, never a new total.
LONGER = re.compile(r"\b(?:extend|lengthen)\b[^.!?]*\bby\b|\b(?:\d+|an?|one|two|three|half an?)\s+(?:more|extra)\s+"
                    r"(?:hours?|minutes?|mins?|hrs?)\b|\b(?:hours?|minutes?|mins?)\s+(?:more|longer)\b", re.I)
SHORTER = re.compile(r"\b(?:shorten|cut|reduce|trim)\b[^.!?]*\bby\b|\b(?:hours?|minutes?|mins?)\s+(?:less|shorter)\b",
                     re.I)
MORE_TIME = re.compile(r"\b(?:more|extra)\s+(?=hours?|minutes?|mins?|hrs?)", re.I)
# Plan edits the rules cannot make in chat ("move the 12pm block to 4pm", "swap Saturday and Monday").
PLAN_EDIT = re.compile(
    r"\b(?:move|shift|push|reschedule|switch|swap|extend|shorten|change|edit|rearrange)\b[^.!?]{0,60}?\b" + STUDY_WORDS
    + r"\b|\b" + STUDY_WORDS + r"\b[^.!?]{0,40}?\b(?:move|shift|push|reschedule|swap|earlier|later)\b", re.I)
KEEP_PLAN = re.compile(r"\bkeep (?:the|my|this|that) (?:plan|schedule|sessions?|study)\b|\bi['’]?m (?:actually )?free\b"
                       r"|\bnever ?mind\b[^.!?]*\b(?:plan|schedule|study)\b", re.I)
PAST_MOVE = re.compile(r"\b(?:move|shift|push|reschedule|switch)\b[^.!?]{0,60}?\bto\s+(?:yesterday|last\s+\w+)\b", re.I)
EDIT_HELP = ("I can change a whole day of your confirmed plan in chat: for example “Move Saturday's study to Sunday”, "
             "“Start Monday's sessions at 5pm instead”, “Extend tomorrow's study by an hour”, or “Cancel tomorrow's "
             "study”; you approve each change. To move or remove one block, use Plan → Edit schedule. "
             "Nothing has changed.")
CLAUSES = r"[.;!?\n]|,\s*(?:so|and|but|then)?\b|\b(?:and|so|but|then)\b"
SENTENCE_END = re.compile(r"[.!?;\n](?=\s|$)")


# A time span someone is busy: "12 to 2", "from 12pm-2pm", "between 1:30 and 3", "noon to 2", "9pm to midnight".
CLOCK = r"(noon|midnight|\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?"
SPAN = re.compile(r"(?<![\d/-])\b(?:from\s+|between\s+)?" + CLOCK + r"\s*(?:to|until|till|-|–|and)\s*" + CLOCK
                  + r"(?![\d/-])(?!\s*(?:hours?|hrs?|h\b|min))", re.I)


def span_hour(hour: str, minute: str | None, meridiem: str | None) -> tuple[int | None, bool]:
    """(minutes after midnight, whether the hour was a guess). A bare hour is read as a waking hour:
    8–11 morning, 12 noon, 1–7 afternoon; that guess can still move by 12 hours to end after the start.
    A 24-hour time ("08:00", "14:00") or an am/pm time is taken as written."""
    word = hour.lower()
    if word in ("noon", "midnight"):
        return (12 * 60 if word == "noon" else 24 * 60), False
    value, minutes = int(hour), int(minute or 0)
    if value > 23 or minutes > 59:
        return None, False
    if meridiem:
        if value > 12 or value == 0:
            return None, False
        return (value % 12 + (12 if meridiem.lower().startswith("p") else 0)) * 60 + minutes, False
    if hour.startswith("0") or value >= 13 or value == 0 or (minute and len(hour) == 2):
        return value * 60 + minutes, False  # 24-hour clock: "08:00", "14:00", "12:00", "10:30"
    return (value + 12 if value <= 7 else value) * 60 + minutes, True


def busy_span(text: str) -> tuple[str, str] | str | None:
    """The (start, end) a clause says the student is busy, as HH:MM; a reason string when the span is
    not a usable time of one day ("14:00 to 13:00", "10pm to 2am"); None when there is no span."""
    for match in SPAN.finditer(text):
        h1, m1, p1, h2, m2, p2 = match.groups()
        if p2 and not p1 and h1.lower() not in ("noon", "midnight") and int(h1) <= 12 and not h1.startswith("0"):
            # "11 to 1pm" is 11am; "1 to 3pm" is 1pm.
            same = (int(h1) % 12) * 60 + int(m1 or 0) < (int(h2) % 12) * 60 + int(m2 or 0)
            p1 = p2 if same else ("am" if p2.lower().startswith("p") else "pm")
        (start, _), (end, guessed) = span_hour(h1, m1, p1), span_hour(h2, m2, p2)
        if start is None or end is None:
            return None  # BAD_CLOCK names the impossible time.
        start %= 24 * 60  # "midnight to 2" starts at 00:00
        if end <= start and guessed and end + 12 * 60 > start:
            end += 12 * 60  # "11 to 1": 11:00–13:00
        shown = f"{clock_text(start)} to {clock_text(end % (24 * 60))}"
        if end == start:
            return f"{shown} starts and ends at the same time; give a span like 12:00 to 14:00."
        if end < start:
            return (f"{shown} ends before it starts or runs past midnight; give a span within one day, "
                    "like 12:00 to 14:00, and name each day separately.")
        return clock_text(start), clock_text(min(end, 24 * 60 - 1))
    return None


def clock_text(minute: int | None) -> str | None:
    return None if minute is None else f"{minute // 60:02d}:{minute % 60:02d}"


def move_time(text: str, move: re.Match, target: date) -> tuple[tuple[int | None, str | None], int]:
    """The new time written after a move's target day ("... to Monday, starting at 3pm", "... to Monday from
    15:00 for 1 hour"): ((minutes, start), where the move's words end). It stops at the end of the sentence
    or at a clause about another day, so "... to Monday and I only have 1 hour Friday" leaves Friday alone."""
    stop = SENTENCE_END.search(text, move.end())
    limit = stop.start() if stop else len(text)
    minutes, start, end, cursor = None, None, move.end(), move.end()
    for cut in [*re.finditer(CLAUSES, text[:limit], flags=re.I), None]:
        if cut is not None and cut.start() < cursor:
            continue
        clause = text[cursor:cut.start() if cut else limit]
        cursor = cut.end() if cut else limit
        if not clause.strip():
            continue
        if named_days(clause) not in ([], [target]):
            break
        budget = parse_availability(clause)
        clock, _, _ = read_clock(clause.casefold())
        if budget is None and clock is None:
            break
        minutes = budget["available_minutes"] if budget else minutes
        start = (budget or {}).get("start_time") or clock_text(clock) or start
        end = cursor
    return (minutes, start), end


def named_days(text: str) -> list[date]:
    """The days a piece of the student's words names, in order."""
    text = re.sub(r"\b(?:tmr|tmrw|tmw|2moro|2morrow)\b", "tomorrow", text.casefold())
    text = re.sub(r"\btonight\b", "today", relative_days(text))
    name = days_named(text)
    return list(horizon_days(name) or []) if name else []


def scheduled(database) -> dict[str, tuple[int, str]]:
    """Each day with confirmed study blocks: (minutes, start) of the session that day."""
    days = {}
    for plan in confirmed_plans(database):
        budgets = plan.get("budgets") or {}
        for block in plan.get("blocks", []):
            day = block.get("day", plan["day"])
            saved = budgets.get(day)
            days[day] = (saved["minutes"], saved["start"]) if saved else (plan["minutes"], plan["start"])
    return days


# A clock that names no real time: "25:00", "3:75", "13pm". Read as nothing, it would keep the old start.
BAD_CLOCK = re.compile(r"\b(?:(?:2[4-9]|[3-9]\d):\d{2}|\d{1,2}:[6-9]\d|(?:1[3-9]|2\d)\s*(?:am|pm))\b", re.I)


def time_problem(text: str) -> str | None:
    """Why the times in a message cannot be used ("25:00", "14:00 to 13:00", "10pm to 2am"), or None.
    Only ranges with a written clock time (a colon, am/pm, noon or midnight) are checked, so a date range
    such as "Dec 5 to 7" is never read as a time."""
    if bad := BAD_CLOCK.search(text):
        return f"{bad[0]} is not a time of day; give a time like 15:00 or 3pm."
    for match in SPAN.finditer(text):
        h1, m1, p1, h2, m2, p2 = match.groups()
        if m1 or p1 or m2 or p2 or {h1.lower(), h2.lower()} & {"noon", "midnight"}:
            if isinstance(span := busy_span(match[0]), str):
                return span
    return None


def change_request(message: str) -> dict | None:
    """Read a change to study days from the student's words, or None.

    {"clear": [days], "budgets": {day: (minutes or None, start or None)}, "move_to": day or None,
     "move_time": (minutes or None, start or None), "explicit": bool}
    """
    # "between 11 and 1" is one span: keep its "and" from splitting the clause.
    text = re.sub(r"\bbetween\s+(\S+(?:\s*(?:am|pm))?)\s+and\s+", r"from \1 to ", " ".join(message.split()), flags=re.I)
    clear, budgets, busy, move_to, new_time, rest = [], {}, {}, None, (None, None), text
    relative, problem = {}, None
    if PAST_MOVE.search(text):
        problem = "That day has already passed; choose today or a later day."
    if move := MOVE.search(text):
        target = named_days(move["to"])
        source = named_days(text[:move.start("to")])
        if len(target) == 1 and source and target[0] not in source:
            clear, move_to = source, target[0]
            # The move and its new time are read here; the source days are only ever cleared.
            new_time, end = move_time(text, move, move_to)
            rest = f"{text[:move.start()]} . {text[end:]}"
            again = re.compile(r"\b(?:" + DAY_WORDS + r")['’]s\b[^.!?]{0,40}?\bto\s+(?:" + DAY_WORDS + r")\b", re.I)
            if MOVE.search(text, move.end()) or again.search(text, move.end()):
                problem = problem or ("I can move one day per message. Send the first move, approve or reject "
                                      "its draft, then send the next.")
    bad_span, busy_days = None, []
    for clause in re.split(CLAUSES, rest, flags=re.I):
        if not clause or not clause.strip():
            continue
        days = named_days(clause)
        # "busy from 12 to 2 tomorrow and from 3 to 4": a span after a busy clause keeps its day.
        span = busy_span(clause) if CLEAR.search(clause) or (busy_days and not days) else None
        days = days or (busy_days if span else [])
        if not days:
            continue
        if isinstance(span, str) and not move_to:
            bad_span = bad_span or span  # Never read an unusable span as "busy all day".
            continue
        if span and not move_to:
            for day in days:
                busy.setdefault(day, []).append(span)
            busy_days = days
            continue
        busy_days = []
        budget = parse_availability(MORE_TIME.sub("", clause))
        start, _, _ = read_clock(clause.casefold())
        if budget is not None or (start is not None and CHANGE.search(clause)):
            minutes = budget["available_minutes"] if budget else None
            begin = (budget or {}).get("start_time") or clock_text(start)
            sign = 1 if LONGER.search(clause) else -1 if SHORTER.search(clause) else 0
            for day in days:
                budgets[day] = (minutes, begin)
                if sign and minutes:
                    relative[day] = sign
        elif (CLEAR.search(clause) or CLEAR_DAY.search(clause)) and not move_to:
            clear += [day for day in days if day not in clear]
    if not clear and not budgets and not busy and not bad_span and not problem:
        return None
    if budgets and not clear and not CHANGE.search(text):
        return None  # "Plan Saturday 3 hours" is an ordinary plan request.
    bad = BAD_CLOCK.search(text)
    return {"clear": clear, "budgets": budgets, "busy": busy, "move_to": move_to, "move_time": new_time,
            "explicit": bool(EXPLICIT_CLEAR.search(text)), "bad_time": bad[0] if bad else None,
            "bad_span": bad_span, "relative": relative, "refused": problem, "problem": time_problem(text)}


def apply_change(database, request: dict) -> dict | None:
    """Build the draft for a change request. None when the request does not concern the confirmed plan
    (so the turn continues as before)."""
    sessions = scheduled(database)
    if request.get("bad_time"):
        return invalid(f"{request['bad_time']} is not a time of day; give a start like 15:00 or 3pm.")
    if request.get("bad_span"):
        return invalid(request["bad_span"])
    if request.get("refused"):
        return {"status": "change_refused", "reason": request["refused"]}
    if request.get("problem"):
        return invalid(request["problem"])
    if request.get("busy") and not request["clear"] and not request["budgets"] and request["move_to"] is None:
        return busy_reply(database, request["busy"])
    clear = [day for day in request["clear"] if day.isoformat() in sessions]
    budgets = dict(request["budgets"])
    if request["move_to"] is not None:
        target = request["move_to"]
        if target < current_date():
            return invalid(f"{target} is before today ({current_date()}); choose today or later.")
        if not clear:
            return {"status": "nothing_scheduled", "days": [day.isoformat() for day in request["clear"]]}
        # Every moved day's time goes to the target, on top of what is already confirmed there, unless the
        # student gave the target a new length or start ("... to Monday from 15:00 for 1 hour").
        asked_minutes, asked_start = request.get("move_time") or (None, None)
        kept = sessions.get(target.isoformat()) if target not in clear else None
        minutes = asked_minutes or sum(sessions[day.isoformat()][0] for day in clear) + (kept[0] if kept else 0)
        start = asked_start or (kept[1] if kept else sessions[clear[0].isoformat()][1])
        budgets.setdefault(target, (minutes, start))
    for day, sign in (request.get("relative") or {}).items():
        saved = sessions.get(day.isoformat())
        name = f"{day:%a %b} {day.day}"
        if saved is None:
            return {"status": "change_refused", "reason": f"You have no confirmed study on {name} to make longer or "
                                                          f"shorter; to add some, ask “Plan {day:%A} 1 hour”."}
        minutes = saved[0] + sign * budgets[day][0]
        if minutes <= 0:
            return {"status": "change_refused", "reason": f"That leaves no study time on {name}; to cancel the day, "
                                                          f"ask “Cancel {day:%A}'s study”."}
        budgets[day] = (minutes, budgets[day][1])
    for day, (minutes, start) in list(budgets.items()):
        saved = sessions.get(day.isoformat())
        if minutes is None and saved is None:
            return None  # "start at 4pm tomorrow" with nothing confirmed tomorrow: not a change.
        budgets[day] = (minutes if minutes is not None else saved[0], start or (saved[1] if saved else None))
    if request["clear"] and not clear and not budgets:
        if request["explicit"]:
            return {"status": "nothing_scheduled", "days": [day.isoformat() for day in request["clear"]]}
        return None
    if not clear and not any(day.isoformat() in sessions for day in budgets) and not request["explicit"]:
        # A new day's budget with nothing confirmed anywhere it touches is a plan request, not a change.
        return None
    return make_plan(database, None, None, budgets=budgets or None, clear=clear)


def busy_reply(database, busy: dict[date, list[tuple[str, str]]]) -> dict | None:
    """"I'm busy from 12 to 2 tomorrow": find the confirmed blocks in that time. Nothing is changed or drafted;
    the student edits the plan by hand. None when nothing is confirmed on those days (the turn goes on)."""
    blocks = [{**block, "day": block.get("day", plan["day"])} for plan in confirmed_plans(database)
              for block in plan.get("blocks", [])]
    days = [day for day in busy if any(b["day"] == day.isoformat() for b in blocks)]
    if not days:
        return None
    hits = [b for b in blocks for day in days if b["day"] == day.isoformat()
            and any(b["start"] < high and b["end"] > low for low, high in busy[day])]
    return {"status": "manual_change", "days": [day.isoformat() for day in days],
            "busy": {day.isoformat(): [f"{low}–{high}" for low, high in busy[day]] for day in days},
            "blocks": sorted(hits, key=lambda b: (b["day"], b["start"]))}


# "What's my study schedule tomorrow?", "When are my study sessions this week?", "Show my plan".
SCHEDULE_QUESTION = re.compile(
    r"^(?:what(?:['’]s| is| are)?|when|which|show|list|do i have)\b(?![^.!?]*\b(?:should|make|create|build|draft)\b)[^.!]{0,40}?\b(?:schedule|plan|"
    r"study (?:sessions?|blocks?|time)|sessions?|blocks?)\b(?![^.!?]*\b(?:due|deadline)\b)"
    r"(?<!\bnew plan)(?![^.!?]*\b(?:should|make|create|build|draft|new)\b)", re.I)


def schedule_reply(text: str, database) -> str:
    """The confirmed study blocks, for the days the question names (or all upcoming), read from saved plans."""
    from secretary.agent.planner import day_label
    today = current_date().isoformat()
    blocks = sorted(({**b, "day": b.get("day", plan["day"])} for plan in confirmed_plans(database)
                     for b in plan.get("blocks", [])), key=lambda b: (b["day"], b["start"]))
    days = {day.isoformat() for day in named_days(text)}
    shown = [b for b in blocks if (b["day"] in days if days else b["day"] >= today)]
    where = ", ".join(day_label(day) for day in sorted(days)) if days else "the coming days"
    if not shown:
        return f"You have no confirmed study blocks on {where}. Ask me to plan study time if you want some."
    lines = "\n".join(f"- {day_label(b['day'])} {b['start']}–{b['end']} · {b['title']}" for b in shown)
    return f"Your confirmed study blocks ({where}):\n{lines}\nTo change one, use Plan → Edit schedule."


def plan_change_help(message: str, database) -> str | None:
    """A rule reply to a plan edit chat cannot make, to "keep the plan", or to a question about the confirmed
    schedule, when a plan is confirmed; else None."""
    if not scheduled(database):
        return None
    text = " ".join(message.split())
    if SCHEDULE_QUESTION.search(text):
        return schedule_reply(text, database)
    if KEEP_PLAN.search(text):
        return "OK, your confirmed plan stays as it is; nothing changed."
    if PLAN_EDIT.search(text):
        return EDIT_HELP
    return None
