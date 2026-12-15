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
    r"\b(?:only have|only got|instead|change|replace|override|update|start|make it|shorten|extend|now)\b", re.I
)
CLAUSES = r"[.;!?\n]|,\s*(?:so|and|but|then)?\b|\b(?:and|so|but|then)\b"
SENTENCE_END = re.compile(r"[.!?;\n](?=\s|$)")


# A time span someone is busy: "12 to 2", "from 12pm-2pm", "between 1:30 and 3", "noon to 2".
CLOCK = r"(noon|\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?"
SPAN = re.compile(r"\b(?:from\s+|between\s+)?" + CLOCK + r"\s*(?:to|until|till|-|–|and)\s*" + CLOCK
                  + r"(?!\s*(?:hours?|hrs?|h\b|min))", re.I)


def span_hour(hour: str, minute: str | None, meridiem: str | None) -> int | None:
    """Minutes after midnight. A bare hour is read as a waking hour: 8–11 morning, 12 noon, 1–7 afternoon."""
    if hour.lower() == "noon":
        return 12 * 60
    value, minutes = int(hour), int(minute or 0)
    if value > 23 or minutes > 59:
        return None
    if meridiem:
        if value > 12 or value == 0:
            return None
        value = value % 12 + (12 if meridiem.lower().startswith("p") else 0)
    elif 1 <= value <= 7:
        value += 12
    return value * 60 + minutes


def busy_span(text: str) -> tuple[str, str] | None:
    """The (start, end) a clause says the student is busy, as HH:MM, or None."""
    if not (match := SPAN.search(text)):
        return None
    h1, m1, p1, h2, m2, p2 = match.groups()
    if p2 and not p1 and h1.lower() != "noon" and int(h1) <= 12:
        # "11 to 1pm" is 11am; "1 to 3pm" is 1pm.
        same = (int(h1) % 12) * 60 + int(m1 or 0) < (int(h2) % 12) * 60 + int(m2 or 0)
        p1 = p2 if same else ("am" if p2.lower().startswith("p") else "pm")
    start, end = span_hour(h1, m1, p1), span_hour(h2, m2, p2)
    if start is None or end is None:
        return None
    if end <= start and end < 12 * 60:
        end += 12 * 60
    if end <= start or end > 24 * 60:
        return None
    return clock_text(start), clock_text(min(end, 24 * 60 - 1))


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


def change_request(message: str) -> dict | None:
    """Read a change to study days from the student's words, or None.

    {"clear": [days], "budgets": {day: (minutes or None, start or None)}, "move_to": day or None,
     "move_time": (minutes or None, start or None), "explicit": bool}
    """
    # "between 11 and 1" is one span: keep its "and" from splitting the clause.
    text = re.sub(r"\bbetween\s+(\S+(?:\s*(?:am|pm))?)\s+and\s+", r"from \1 to ", " ".join(message.split()), flags=re.I)
    clear, budgets, busy, move_to, new_time, rest = [], {}, {}, None, (None, None), text
    if move := MOVE.search(text):
        target = named_days(move["to"])
        source = named_days(text[:move.start("to")])
        if len(target) == 1 and source and target[0] not in source:
            clear, move_to = source, target[0]
            # The move and its new time are read here; the source days are only ever cleared.
            new_time, end = move_time(text, move, move_to)
            rest = f"{text[:move.start()]} . {text[end:]}"
    for clause in re.split(CLAUSES, rest, flags=re.I):
        if not clause or not clause.strip():
            continue
        days = named_days(clause)
        if not days:
            continue
        span = busy_span(clause) if CLEAR.search(clause) else None
        if span and not move_to:
            for day in days:
                busy.setdefault(day, []).append(span)
            continue
        budget = parse_availability(clause)
        start, _, _ = read_clock(clause.casefold())
        if budget is not None or (start is not None and CHANGE.search(clause)):
            minutes = budget["available_minutes"] if budget else None
            begin = (budget or {}).get("start_time") or clock_text(start)
            for day in days:
                budgets[day] = (minutes, begin)
        elif CLEAR.search(clause) and not move_to:
            clear += [day for day in days if day not in clear]
    if not clear and not budgets and not busy:
        return None
    if budgets and not clear and not CHANGE.search(text):
        return None  # "Plan Saturday 3 hours" is an ordinary plan request.
    bad = BAD_CLOCK.search(text)
    return {"clear": clear, "budgets": budgets, "busy": busy, "move_to": move_to, "move_time": new_time,
            "explicit": bool(EXPLICIT_CLEAR.search(text)), "bad_time": bad[0] if bad else None}


def apply_change(database, request: dict) -> dict | None:
    """Build the draft for a change request. None when the request does not concern the confirmed plan
    (so the turn continues as before)."""
    sessions = scheduled(database)
    if request.get("bad_time"):
        return invalid(f"{request['bad_time']} is not a time of day; give a start like 15:00 or 3pm.")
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
