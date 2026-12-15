"""Layer 4 · Agent tools: the five callable functions from the proposal (section 3).

    list_gmail_messages(query, limit)      authorized messages and their source links
    extract_action_items(text, source_id)  structured task candidates, each with a supporting excerpt
    upsert_task(candidate_id)              validate, merge duplicates, save; reports plan conflicts
    retrieve_context(task_id, period)      related tasks, history, and preferences
    build_plan(horizon, availability)      deterministic scheduler; the draft waits for the student

The agent calls them in that order during a sync or a chat turn. Each call works on one `Workflow`
(one turn), which keeps what the earlier calls returned. That gives code-enforced checks between steps:

- Email bodies stay in the workflow. list_gmail_messages returns ids, subjects, and links only, and
  extract_action_items reads the body by source_id, so the planning model never sees email text.
- upsert_task takes the id of a candidate extracted in this turn, never task fields, so the model
  cannot change a title or invent a date between extraction and saving.
- build_plan requires a successful task-list lookup and reads the time budget from the student's words.

Every call is recorded in `events` for the activity panel.
"""

import re
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Callable, Literal

from secretary.agent.guardrails import (
    ISO_DATE,
    MONTH_DATE,
    OPENER,
    SLASH_DATE,
    SHORT_DASH_DATE,
    CLAUSE_SPLIT,
    DOT_DATE,
    RELATIVE_DAY,
    WEEKDAY_DATE,
    due_for,
    email_sync_requested,
    explicit_due_date,
    task_creation_requested,
)
from secretary.agent.plan_changes import apply_change, time_problem
from secretary.agent.planner import (
    DEFAULT_HORIZON,
    day_budgets,
    estimate,
    make_plan,
    parse_availability,
    requested_horizon,
    horizon_days,
    read_clock,
    plan_conflicts,
    revise_plan,
)
from secretary.config import current_date
from secretary.processing.dedupe import apply_corrections, merge_records, title_key
from secretary.processing.email_screen import screen
from secretary.processing.email_parser import (
    cancel_sentences,
    category_of,
    extract_tasks,
    gmail_link,
    message_records,
    names_task,
    strip_quoted,
)
from secretary.processing.llm_extractor import extract_with_model, normalize, title_in
from secretary.sources.sample_inbox import SAMPLE_INBOX
from secretary.processing.courses import (
    chat_course,
    course_key,
    course_number,
    display_title,
    email_course,
    missing_details,
    identity,
    numbered,
    query_reference,
    task_course,
)
from secretary.storage.task_store import (
    Period,
    add_task_note,
    import_records,
    known_courses,
    set_task_course,
    latest_plan,
    list_tasks,
    load_corrections,
    load_sender_answers,
    load_preferences,
    save_manual_task,
    seen_message_ids,
    update_task_due,
)

MAX_LIST = 20  # At most this many emails per Gmail sync, including multiple list calls.


def a_year_from_today() -> date:
    """The latest due date a chat task may have: the same day next year (Feb 28 for Feb 29)."""
    today = current_date()
    try:
        return today.replace(year=today.year + 1)
    except ValueError:
        return today.replace(year=today.year + 1, day=28)


def planning_declined(message: str) -> bool:
    """A refusal to plan is not an availability reply or permission to change a schedule."""
    return bool(re.search(
        r"\b(?:do not|don['’]?t|never|without|no need to|avoid|skip|stop)\b[^.!?;,]{0,50}"
        r"\b(?:plan(?:ning)?|replan(?:ning)?|reschedul\w*|schedul\w*)\b", message, re.I
    ))


def planning_requested(message: str) -> bool:
    """Recognize an instruction to plan, rather than a plan question or a time statement."""
    if planning_declined(message):
        return False
    # Other ways to ask ("give me a study plan", "let's plan Saturday", "study plan: 2 hours tonight") from PR #29.
    action = (r"(?:(?:help\s+me\s+)?(?:plan|schedule|replan|reschedule)\b|"
              r"(?:help\s+me\s+)?(?:make|build|create|draft|revise|update|adjust|redo|prepare|generate|give\s+me|get\s+me|"
              r"set\s+up|put\s+together|lay\s+out|map\s+out|organi[sz]e)\b"
              r"[^.!?;]{0,50}\b(?:plan|schedule|study\s+time)\b|"
              r"organi[sz]e\s+(?:my\s+)?(?:week|weekend|day|evening|studying)\b)")
    prefix = (r"^" + OPENER + r"(?:please\s+)?(?:(?:can|could|would|will)\s+(?:you|u)\s+(?:please\s+)?(?:just\s+)?|"
              r"let['’]?s\s+|let\s+us\s+|"
              r"i(?:['’]d|\s+would)\s+like\s+(?:you\s+to\s+)?|"
              r"i\s+(?:want|need)\s+(?:you\s+to\s+)?)?")
    clauses = re.split(r"[.!?;,\n]|\b(?:and|then|but)\b", message, flags=re.I)
    return any(re.search(prefix + action, clause.strip(), re.I) or re.search(
        r"^(?:i\s+(?:need|want)|i(?:['’]d|\s+would)\s+like)\s+(?:a\s+)?(?:study\s+)?(?:plan|schedule)\b"
        r"|^would\s+you\s+mind\s+(?:planning|scheduling|replanning|rescheduling)\b"
        r"|^(?:a\s+)?(?:study\s+)?(?:plan|schedule)\s*(?::|for\b)(?![^.!?]*\b(?:is|was|are|were)\b)", clause.strip(), re.I
    ) for clause in clauses)


@dataclass
class Mailbox:
    """Where list_gmail_messages reads: the student's Gmail (read-only session) or the sample inbox."""

    kind: Literal["gmail", "sample"]
    session: object = None
    account: str | None = None
    after: int | None = None  # Gmail: only mail received after this Unix time

    @property
    def label(self) -> str:
        return f"Gmail ({self.account})" if self.kind == "gmail" else "sample inbox"


@dataclass
class Workflow:
    """Everything one turn's tool calls share."""

    database: Path
    message: str = ""  # the student's words this turn; empty for a sync started with a button
    mailbox: Mailbox | None = None
    extract_model: object = None  # the model extract_action_items uses, or None for the rule parser
    screen_model: object = None  # the model that sorts school mail from personal mail, or None for rules
    driver: str = "agent"  # who is calling the tools: "agent" (the model) or "app" (a rule or the fallback)
    emails: dict[str, tuple[str, str, str]] = field(default_factory=dict)  # source_id -> (id, subject, body)
    listed: list[str] = field(default_factory=list)
    personal: list[tuple[str, str]] = field(default_factory=list)  # (Gmail id, subject) the screen set aside
    screener: str | None = None  # who screened this turn's Gmail messages
    senders: dict[str, str] = field(default_factory=dict)  # Gmail id -> From header
    received: dict[str, int] = field(default_factory=dict)  # Gmail id -> arrival time (Unix seconds)
    extracted: dict[str, dict] = field(default_factory=dict)  # source_id -> extraction result
    candidates: dict[str, dict] = field(default_factory=dict)
    outcomes: dict[str, dict] = field(default_factory=dict)  # candidate_id -> upsert result
    # Cancellation notices read this turn: a task saved later in the same sync is checked against them.
    cancel_notices: list[dict] = field(default_factory=list)
    planning_context_read: bool = False
    planning_authorized: bool = False  # An explicit request, or a reply to a pending planning question.
    mail_checked: bool = False
    chat_creation_refused: bool = False
    lookup: dict | None = None
    not_connected: bool = False  # list_gmail_messages found no mailbox this turn.
    plan: dict | None = None
    conflicts: list[dict] = field(default_factory=list)
    clarify: dict | None = None  # the question the turn ends with, if any
    # The student's answer to "which course is it for?": a saved task's source_id, or "new" for another task.
    course_choice: str | None = None
    mentions: dict[str, int] = field(default_factory=dict)  # title key -> chat tasks extracted with it so far
    more: bool = False
    events: list[dict] = field(default_factory=list)
    calls: list[tuple[str, dict]] = field(default_factory=list)  # what the model asked for, with arguments
    lock: threading.Lock = field(default_factory=threading.Lock)
    extraction_locks: dict[str, threading.Lock] = field(default_factory=dict)

    on_event: Callable[[str], None] | None = field(default=None, repr=False, compare=False)

    def log(self, tool: str, args: str, result: str) -> None:
        self.events.append({"tool": tool, "args": args, "result": result, "by": self.driver})
        if self.on_event is not None:
            self.on_event(tool)

    # 1 ───────────────────────────────────────────────────────────────────────────
    def list_gmail_messages(self, query: str = "", limit: int = 10) -> dict:
        """List the authorized messages to read: id, subject, and link. Bodies are not returned."""
        with self.lock:
            limit = max(1, min(int(limit or 10), MAX_LIST))
            query = " ".join(str(query or "").split())[:100]
            # In chat, mail is read only when the student asked for it. Without this a question such as
            # "what is due this week?" could start a full sync and save tasks nobody asked for, since the
            # app finishes any sync the model starts. A sync from the buttons has no chat message.
            if self.driver == "agent" and self.message and not email_sync_requested(self.message):
                self.log("list_gmail_messages", f"{query!r}, {limit}", "refused · the student did not ask to check email")
                return {"status": "not_requested",
                        "detail": "The student did not ask to check email. Answer from retrieve_context."}
            if self.mailbox is None:
                self.not_connected = True
                result = {"status": "not_connected", "detail": "No mailbox is connected. The student can sign in to Gmail or load the sample inbox."}
                self.log("list_gmail_messages", f"{query!r}, {limit}", "no mailbox connected")
                return result
            if self.mailbox.kind == "sample":
                words = [w for w in re.findall(r"[^\s:]+", query.casefold()) if ":" not in w]
                messages = [m for m in SAMPLE_INBOX if not words or any(w in f"{m[1]} {m[2]}".casefold() for w in words)]
                messages = list(messages[:limit])
                ids = [m[0] for m in messages]
            else:
                from secretary.sources.gmail import gmail_query, read_messages

                remaining = MAX_LIST - len(self.listed) - len(self.personal)
                if remaining <= 0:
                    self.log("list_gmail_messages", f"{query!r}, {limit}", "batch limit reached · continue next sync")
                    return {"mailbox": self.mailbox.label, "messages": [], "more": self.more}
                limit = min(limit, remaining)
                seen = seen_message_ids(self.database, self.mailbox.account)
                seen |= {m[0] for m in self.personal}
                seen |= {message[0] for message in self.emails.values()}
                stats: dict = {}
                senders: dict = {}
                received: dict = {}
                search = gmail_query() + (f" {query}" if query else "")
                messages = read_messages(
                    self.mailbox.session, search, limit, after=self.mailbox.after, skip=seen, stats=stats,
                    senders=senders, received=received,
                )
                messages = [m for m in messages if m[0] not in seen]
                # The inbox mixes school and personal mail: only school mail goes on to the agent and the
                # extractor. Personal mail is recorded as read so later syncs skip it.
                fresh = [m for m in messages if f"gmail:{m[0]}" not in self.emails]
                school, screener = self.screen_messages(fresh, senders)
                if fresh and "failed" not in (self.screener or ""):  # A failure earlier this turn stays reported.
                    self.screener = screener
                personal = [m for m in fresh if not school[m[0]]]
                self.personal += [(m[0], m[1]) for m in personal]
                self.senders.update(senders)
                self.received.update(received)
                messages = [m for m in messages if school.get(m[0], True)]
                ids = [f"gmail:{m[0]}" for m in messages]
                self.more = bool(stats.get("more"))
                if personal:
                    self.log("screen", f"{len(fresh)} new message(s)",
                             f"{len(personal)} personal set aside · {screener}")
            listed = []
            for source_id, message in zip(ids, messages):
                if source_id not in self.emails:
                    self.emails[source_id] = message
                    self.listed.append(source_id)
                link = gmail_link(message[0], self.mailbox.account) if self.mailbox.kind == "gmail" else None
                listed.append({"source_id": source_id, "subject": message[1][:120], "link": link})
            result = {"mailbox": self.mailbox.label, "messages": listed, "more": self.more}
            self.mail_checked = True
            if listed:
                self.planning_context_read = False
            if self.personal:
                result["personal_skipped"] = len(self.personal)
            self.log("list_gmail_messages", f"{query!r}, {limit}", f"{len(listed)} message(s) from {self.mailbox.label}")
            return result

    def screen_messages(self, messages: list, senders: dict) -> tuple[dict[str, bool], str]:
        if self.screen_model is None or not messages:
            return screen(messages, senders, None)
        # Its own model call, on a fresh thread for the same reason as the extractor's.
        with ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(screen, messages, senders, self.screen_model).result()

    # 2 ───────────────────────────────────────────────────────────────────────────
    def extract_action_items(self, text: str = "", source_id: str = "") -> dict:
        """Return task candidates. For an email, pass its source_id (the body is read here); for a task
        the student typed, pass source_id "chat" and the task as the student named it."""
        source_id = str(source_id or "").strip()
        if source_id in self.emails:
            return self.extract_email(source_id)
        if source_id in ("chat", "manual", ""):
            with self.lock:
                return self.extract_chat(str(text or ""))
        self.log("extract_action_items", source_id, "unknown source")
        return {"status": "unknown_source", "detail": "List messages first, or use source_id 'chat' for a task the student typed."}

    def extract_email(self, source_id: str) -> dict:
        # Agent tool calls can run concurrently. Keep the cache check and extraction
        # together for one message, without blocking extraction of other messages.
        with self.lock:
            source_lock = self.extraction_locks.setdefault(source_id, threading.Lock())
        with source_lock:
            return self._extract_email(source_id)

    def _extract_email(self, source_id: str) -> dict:
        if source_id in self.extracted:
            return self.extracted[source_id]
        message_id, subject, body = self.emails[source_id]
        # Only the new part of the email: a reply's quoted history ("On Dec 1, ... wrote:") is an old notice.
        body = strip_quoted(body)
        gmail = source_id.startswith("gmail:")
        corrections = load_corrections(self.database)
        records, rejected, extractor = None, [], "rules"
        if self.extract_model is not None:
            try:
                # The extractor is its own model call. It runs on a fresh thread because Pydantic AI does not
                # allow a nested synchronous run inside the agent's tool call.
                with ThreadPoolExecutor(max_workers=1) as pool:
                    found = pool.submit(
                        extract_with_model, [(message_id, subject, body)], self.extract_model,
                        gmail=gmail, corrections=corrections,
                    ).result()[message_id]
                records, rejected, extractor = found["records"], found["rejected"], "model"
            except Exception as error:  # Any model or network failure: the rule parser still reads the mail.
                extractor = f"rules (model failed: {type(error).__name__})"
        if records is None:
            records = message_records(message_id, subject, body) if gmail else extract_tasks(message_id, subject, body)
            if gmail and extractor != "rules":
                # The model failed: these rule results get their own ids, so the model's tasks from the same
                # email are not mistaken for them when the next sync reads it again (see sync_report).
                records = [{**record, "source_id": record["source_id"].rsplit(":", 1)[0] + f":r{index}"}
                           for index, record in enumerate(records)]
        if gmail:  # Who sent it and when, so a later notice from the same sender can update the date.
            records = [{**record, "source_sender": self.senders.get(message_id),
                        "source_received": self.received.get(message_id)} for record in records]
        # Memory: the student's earlier corrections are applied before anything is saved.
        records = apply_corrections(records, corrections)
        # The course number, from the subject or the email's text; without one the task waits under Needs details.
        records = [{**record, "course": record.get("course") or email_course(subject, body, record.get("excerpt"))}
                   for record in records]
        records += self.cancellations(source_id, subject, body, records)
        if gmail and (sentences := cancel_sentences(subject, body)):
            with self.lock:
                self.cancel_notices.append({"source": source_id, "subject": subject, "sentences": sentences,
                                            "received": self.received.get(message_id),
                                            "course": email_course(subject, body)})
        with self.lock:
            shown = []
            for record in records:
                candidate_id = f"c{len(self.candidates) + 1}"
                self.candidates[candidate_id] = {"kind": "email", "source": source_id, "record": record}
                shown.append(candidate_view(candidate_id, record))
            result = {"source_id": source_id, "extractor": extractor, "candidates": shown, "rejected": rejected}
            self.extracted[source_id] = result
            summary = ", ".join(f"{c['title']} ({c['due'] or 'no date'})" for c in shown) or "no deadline found"
            self.log("extract_action_items", source_id, f"{len(shown)} candidate(s) · {extractor} · {summary}")
            return result

    def cancellations(self, source_id: str, subject: str, body: str, records: list[dict]) -> list[dict]:
        """Saved open tasks this email says are cancelled. Each becomes a candidate that upsert_task flags
        for the student to delete; nothing is deleted without them."""
        cancels = cancel_sentences(subject, body)
        if not cancels:
            return []
        new = {title_key(record["title"]) for record in records}
        found = []
        for task in list_tasks(self.database, include_completed=False):
            sentence = next((s for s in cancels if names_task(task["title"], s)), None)
            if sentence is None or title_key(task["title"]) in new:
                continue
            found.append({
                "source_id": f"cancel:{source_id}:{task['source_id']}",
                "cancels": task["source_id"],
                "title": task["title"],
                "due": task["due"],
                "category": task["category"],
                "excerpt": sentence,
                "review": f"The email “{subject}” says this is cancelled; delete it in Tasks if that is right",
            })
        return found

    def extract_chat(self, text: str) -> dict:
        message = self.message
        if not task_creation_requested(message):
            self.chat_creation_refused = True
            self.log("extract_action_items", "chat", "refused · the student did not ask to add a task")
            return {"status": "not_requested", "detail": "Only add a task the student explicitly asks to add."}
        title = chat_title(text)
        if not title or not title_in(title, message):
            self.log("extract_action_items", f"chat {text!r}", "rejected · title is not in the student's message")
            return {"status": "rejected", "detail": "Pass the task title as the student wrote it."}
        due = due_for(title, message)  # The date comes from the student's words, never from the model.
        # The course, from this task's own part of the message: the nth part that names it, when the student
        # names it n times ("HW3 for Algebra due Dec 11 and HW3 for Physics due Dec 12").
        naming = [part for part in re.split(CLAUSE_SPLIT, message, flags=re.I) if names_task(title, part)]
        seen = self.mentions[title_key(title)] = self.mentions.get(title_key(title), -1) + 1
        clause = naming[seen] if seen < len(naming) else naming[0] if naming else message
        course, title = chat_course(title, clause, known_courses(self.database))
        if course and len(naming) > 1 and (own := explicit_due_date(clause)):
            due = own  # Told apart by course, each keeps the date of its own part.
        for known_id, known in self.candidates.items():  # The same task named twice in one message is one task.
            if known["kind"] == "chat" and identity(known["record"]) == identity({"title": title, "course": course}):
                self.log("extract_action_items", f"chat {title!r}", f"{known_id} · same task as before")
                return {"source_id": "chat", "candidates": [candidate_view(known_id, known["record"])]}
        record = {
            "title": title[0].upper() + title[1:],
            "course": course,
            "due": due.isoformat() if due else None,
            "category": category_of(title, message, None),
            "excerpt": message,
        }
        candidate_id = f"c{len(self.candidates) + 1}"
        self.candidates[candidate_id] = {"kind": "chat", "source": "chat", "record": record}
        self.log("extract_action_items", f"chat {title!r}", f"{candidate_id} · due {record['due'] or 'not given'}")
        return {"source_id": "chat", "candidates": [candidate_view(candidate_id, record)]}

    # 3 ───────────────────────────────────────────────────────────────────────────
    def upsert_task(self, candidate_id: str) -> dict:
        """Validate one candidate from this turn, merge it with a saved duplicate, and save it."""
        with self.lock:
            candidate_id = str(candidate_id).strip()
            if candidate_id in self.outcomes:
                return self.outcomes[candidate_id]
            candidate = self.candidates.get(candidate_id)
            if candidate is None:
                self.log("upsert_task", candidate_id, "unknown candidate")
                return {"status": "unknown_candidate", "detail": "Pass a candidate_id returned by extract_action_items in this turn."}
            record = candidate["record"]
            if candidate["kind"] == "chat":
                outcome = self.save_chat(record)
            else:
                outcome = self.save_email(record)
            if outcome["status"] in ("created", "updated"):
                self.planning_context_read = False  # A lookup made before this write is out of date.
                known = {c["plan_id"] for c in self.conflicts}
                fresh = [c for c in plan_conflicts(self.database) if c["plan_id"] not in known]
                if fresh:
                    self.conflicts += fresh
                    outcome["plan_conflict"] = fresh[0]
            self.outcomes[candidate_id] = outcome
            note = f" · plan conflict: {'; '.join(outcome['plan_conflict']['reasons'])}" if "plan_conflict" in outcome else ""
            self.log("upsert_task", candidate_id, f"{outcome['status'].replace('_', ' ')} · {outcome.get('title', '')}{note}")
            return outcome

    def save_chat(self, record: dict) -> dict:
        course = record.get("course")
        # The date question names the course ("HW3 for Algebra"), so the answer finds this task again.
        asked = record["title"] + (f" for {course}" if course and course_key(course) not in course_key(record["title"]) else "")
        shown = display_title({"title": record["title"], "course": course})
        if record["due"] is not None and record["due"] < current_date().isoformat():
            # A date that has passed ("due 2026-01-10" in December) is a slip: ask again, save nothing.
            self.ask_due_date(asked)
            return {"status": "past_date", "title": shown, "asked": asked, "due": record["due"]}
        if record["due"] is not None and record["due"] > a_year_from_today().isoformat():
            # "Dec 9, 2028" is a typo more often than a deadline: ask again, save nothing (PR #29).
            self.ask_due_date(asked)
            return {"status": "too_far", "title": shown, "asked": asked, "due": record["due"]}
        same = self.same_task(record)
        if isinstance(same, dict):  # The course decides which task it is: ask.
            return same
        if record["due"] is None:
            # Saved under "Needs details"; a bare date in the next message fills it in.
            if same:
                return {"status": "already_exists", "title": display_title(same[0]), "due": same[0]["due"]}
            self.ask_due_date(asked)
            try:
                saved = save_manual_task(self.database, record["title"], None, course)
            except ValueError:
                return {"status": "needs_title"}
            return self.ask_course_number({**saved, "title": shown, "asked": asked}, record["title"], course, None)
        waiting = next((t for t in same if t["due"] is None), None)
        if waiting:  # A task waiting for a date gets this one.
            update_task_due(self.database, waiting, date.fromisoformat(record["due"]))
            return self.ask_course_number({"status": "updated", "title": display_title(waiting), "due": record["due"]},
                                          waiting["title"], task_course(waiting), record["due"])
        exact = next((t for t in same if t["due"] == record["due"]), None)
        if exact:  # "HW3" after "Homework 3" on the same date: keep the saved one.
            return {"status": "already_exists", "title": display_title(exact), "due": exact["due"]}
        if same:
            return {"status": "exists_with_other_date", "title": display_title(same[0]), "due": same[0]["due"]}
        try:
            saved = save_manual_task(self.database, record["title"], date.fromisoformat(record["due"]), course)
        except ValueError:
            return {"status": "needs_title"}
        if saved["status"] != "created":
            return saved
        return self.ask_course_number({**saved, "title": shown}, record["title"], course, record["due"])

    def ask_course_number(self, outcome: dict, title: str, course: str | None, due: str | None) -> dict:
        """A saved chat task without a course number waits under Needs details. A pending question (its date,
        or another task's) goes first; the course number is asked once nothing else is."""
        if course_number(course):
            return outcome
        saved = next((t for t in list_tasks(self.database, include_completed=False)
                      if t["title"] == title and t["due"] == due and course_key(task_course(t)) == course_key(course)), None)
        if saved is None:
            return outcome
        question = {"kind": "course", "title": display_title(saved), "due": due, "course": course,
                    "choices": [], "task_id": saved["source_id"]}
        if not self.clarify:
            self.clarify = question
        return {**outcome, "needs": missing_details(saved), "number_question": question}

    def same_task(self, record: dict) -> list[dict] | dict:
        """The saved open tasks this chat task is, by course and title (docs: secretary/processing/courses.py).

        A known course and title identify the task. An omitted course needs clarification when any matching
        task has a course, even if another match has no course. A title without a number ("Reading") repeats,
        so it matches only on the same date or while the saved one has no date."""
        course, work = identity(record)
        named = [t for t in list_tasks(self.database, include_completed=False) if identity(t)[1] == work]
        if not numbered(work) and record["due"] is not None:
            named = [t for t in named if t["due"] in (None, record["due"])]
        if self.course_choice == "new":
            return []
        if self.course_choice:
            chosen = [t for t in named if t["source_id"] == self.course_choice]
            if chosen and record.get("course") and not task_course(chosen[0]):
                set_task_course(self.database, chosen[0], record["course"])  # The student said it is this one.
            return chosen
        same = [t for t in named if identity(t)[0] == course]
        unsure = [t for t in named if bool(identity(t)[0]) != bool(course)]
        if not unsure or (course and same):
            return same
        options = unsure if course else named
        choices = [{"task_id": t["source_id"], "title": display_title(t), "course": task_course(t), "due": t["due"]}
                   for t in options]
        if not (self.clarify and self.clarify.get("kind") == "course"):
            self.clarify = {"kind": "course", "title": record["title"], "due": record["due"],
                            "course": record.get("course"), "choices": choices}
        return {"status": "needs_course", "title": record["title"], "course": record.get("course"), "choices": choices}

    def ask_due_date(self, title: str) -> None:
        """Ask for this task's date; with several in one message, the next ones wait in a queue."""
        if self.clarify and self.clarify.get("kind") == "course":
            return  # One question at a time: the course first; the task waits under Needs details.
        if self.clarify and self.clarify.get("kind") == "due_date":
            if title != self.clarify["title"] and title not in self.clarify.get("queue", []):
                self.clarify["queue"] = [*self.clarify.get("queue", []), title]
        else:
            self.clarify = {"kind": "due_date", "title": title}

    def save_email(self, record: dict) -> dict:
        if record.get("cancels"):  # A cancellation notice: flag the saved task, never create one.
            flagged = record["review"] not in (next(
                (t["review"] or "" for t in list_tasks(self.database) if t["source_id"] == record["cancels"]), ""))
            if flagged:
                add_task_note(self.database, record["cancels"], record["review"])
            return {"status": "flagged" if flagged else "already_saved", "title": record["title"],
                    "due": record["due"], "needs_review": record["review"]}
        before = {task["source_id"]: task["due"] for task in list_tasks(self.database)}
        saved = list_tasks(self.database)
        if record["source_id"] in before:
            status = "already_saved"
        else:
            notes: list[tuple[dict, str]] = []
            fresh, updates = merge_records([dict(record)], saved, notes, load_sender_answers(self.database))
            import_records(self.database, fresh)
            changed = [task for task, due in updates if update_task_due(self.database, task, date.fromisoformat(due))]
            for task, note in notes:  # After the date updates, which clear older date notes.
                add_task_note(self.database, task["source_id"], note)
            status = "created" if fresh else "updated" if changed else "flagged" if notes else "already_saved"
            review = (fresh[0].get("review") if fresh else None) or "; ".join(note for _, note in notes) or None
            if review:
                record = {**record, "review": review}
        if note := self.flag_if_cancelled_later(record):
            record = {**record, "review": "; ".join(n for n in (record.get("review"), note) if n)}
            status = "flagged" if status == "already_saved" else status
        outcome = {"status": status, "title": record["title"], "due": record["due"]}
        if record.get("review"):
            outcome["needs_review"] = record["review"]
        return outcome

    def flag_if_cancelled_later(self, record: dict) -> str | None:
        """A task and its cancellation can arrive in one sync. Every email is read before any task is saved,
        so the cancellation found nothing to flag; flag the task now if a later email this turn cancels it.
        Nothing is deleted: the student decides."""
        received = record.get("source_received")
        course = record.get("course")
        for notice in self.cancel_notices:
            if notice["source"] == record["source_id"].split(":r")[0] or received is None:
                continue
            cancelled_at = notice["received"] or 0
            if cancelled_at <= received:
                continue  # Only a later notice cancels; "HW 6 cancelled" then "HW 6 is back" keeps HW 6.
            if course and notice["course"] and notice["course"] != course:
                continue  # COMS 4701 cancelling its HW 6 says nothing about COMS 4995's HW 6.
            if not any(names_task(record["title"], sentence) for sentence in notice["sentences"]):
                continue
            note = f"The email “{notice['subject']}” says this is cancelled; delete it in Tasks if that is right"
            key = title_key(record["title"])
            matched = False
            for task in list_tasks(self.database, include_completed=False):
                same_course = not course or task_course(task) in (None, course)
                if not same_course or title_key(task["title"]) != key:
                    continue
                saved_at = task.get("source_received")
                if saved_at is not None and saved_at >= cancelled_at:
                    continue  # An older release may have merged into a newer notice that reopened the task.
                if note not in (task["review"] or ""):
                    add_task_note(self.database, task["source_id"], note)
                matched = True
            if matched:
                return note
        return None

    # 4 ───────────────────────────────────────────────────────────────────────────
    def finish_email_before_context(self) -> None:
        """Complete requested email ingestion before a query can supply planning context."""
        pending = any(source_id not in self.extracted for source_id in self.listed) or any(
            candidate["kind"] == "email" and candidate_id not in self.outcomes
            for candidate_id, candidate in self.candidates.items()
        )
        requested = self.mailbox is not None and email_sync_requested(self.message) and not self.mail_checked
        if pending or requested:
            caller = self.driver
            try:
                finish_sync(self)
            finally:
                self.driver = caller

    def retrieve_context(self, task_id: str | None = None, period: Period = "all") -> dict:
        """Read saved tasks, history, and preferences before answering or planning."""
        self.finish_email_before_context()
        with self.lock:
            preferences = load_preferences(self.database)
            prefs = {
                "default_start": preferences["default_start"],
                "max_daily_minutes": preferences["max_daily_minutes"],
                "protected": [f"{w['label']} {w['start']}-{w['end']} ({w['days']})" for w in preferences["protected"]],
            }
            all_tasks = list_tasks(self.database)
            history = [t for t in all_tasks if t["completed"] and t["actual_minutes"]]
            plan = latest_plan(self.database)
            plan_state = {"status": plan["status"], "days": plan.get("days", [plan["day"]])} if plan else None
            if task_id is None and not self.planning_authorized and not task_creation_requested(self.message):
                task_id = query_reference(self.message, all_tasks)
            if task_id:
                result = self.task_context(str(task_id), all_tasks, history, preferences)
                if result is None:
                    self.lookup = {"period": period, "dated": [], "needs_review": [], "missing": str(task_id)}
                    self.log("retrieve_context", str(task_id), "no such task")
                    return {"status": "unknown_task", "detail": "Use a task_id or title from retrieve_context."}
                result["preferences"] = prefs
                if result.get("status") == "ambiguous_task":
                    self.log("retrieve_context", str(task_id), f"{len(result['choices'])} tasks by that name · asked which course")
                    return result
                self.log("retrieve_context", str(task_id), f"{result['task']['title']} · {len(result['similar'])} similar")
                return result
            rows = list_tasks(self.database, period, include_completed=False)
            lookup = {
                "period": period,
                "dated": [
                    {"task_id": r["source_id"], "title": display_title(r), "due": r["due"], "category": r["category"],
                     "source": r["source_subject"][:80], "needs": missing_details(r)}
                    for r in rows if r["due"]
                ],
                # "needs" lists what keeps a task under Needs details (a course number, a due date), as in the UI.
                "needs_review": [
                    {"task_id": r["source_id"], "title": display_title(r), "source": r["source_subject"][:80],
                     "needs": missing_details(r)}
                    for r in rows if not r["due"]
                ],
                # Finished tasks in the period, for "show completed tasks"; the lists above are open tasks only.
                "completed": [
                    {"task_id": r["source_id"], "title": display_title(r), "due": r["due"]}
                    for r in list_tasks(self.database, period) if r["completed"]
                ],
            }
            conflicts = plan_conflicts(self.database)
            known = {c["plan_id"] for c in self.conflicts}
            # A conflict found here (a date edited in the task menu) can be revised by build_plan like one from a sync.
            self.conflicts += [c for c in conflicts if c["plan_id"] not in known]
            result = {**lookup, "preferences": prefs, "finished_with_times": len(history), "plan": plan_state,
                      "plan_conflicts": conflicts}
            note = f" · {len(conflicts)} plan conflict(s)" if conflicts else ""
            self.log("retrieve_context", period, f"{len(lookup['dated'])} dated, {len(lookup['needs_review'])} undated · preferences{note}")
            self.lookup = lookup
            self.planning_context_read = True
            return result

    def task_context(self, task_id: str, all_tasks: list[dict], history: list[dict], preferences: dict) -> dict | None:
        task = next((t for t in all_tasks if t["source_id"] == task_id), None)
        if task is None:  # A title: "HW3", or with its course, "Algebra HW3".
            known = tuple({c for t in all_tasks if (c := task_course(t))})
            course, work = identity({"title": task_id}, known)
            matches = [t for t in all_tasks if (identity(t)[1] == work or (not course and re.search(
                r"(?<!\w)" + re.escape(work) + r"(?!\w)", title_key(t["title"]))))
                       and (not course or identity(t)[0] == course)]
            matches = [t for t in matches if not t["completed"]] or matches
            if len(matches) > 1:  # Different courses or dates: never choose one deadline arbitrarily.
                rows = [{"task_id": t["source_id"], "title": display_title(t), "course": task_course(t), "due": t["due"]} for t in matches]
                self.lookup = {"period": "all", "dated": [r for r in rows if r["due"]],
                               "needs_review": [r for r in rows if not r["due"]], "ambiguous": task_id}
                return {"status": "ambiguous_task", "choices": rows,
                        "detail": "Several saved tasks have this name in different courses; the reply lists them."}
            task = matches[0] if matches else None
        if task is None:
            return None
        minutes, basis = estimate(task, history, preferences)
        similar = [
            {"title": t["title"], "due": t["due"], "completed": bool(t["completed"]),
             "took_minutes": t["actual_minutes"]}
            for t in all_tasks if t["source_id"] != task["source_id"] and t["category"] == task["category"]
        ][:8]
        view = {"task_id": task["source_id"], "title": display_title(task), "due": task["due"], "category": task["category"],
                "completed": bool(task["completed"]), "review": task["review"], "estimate": f"{minutes} min ({basis})"}
        dated = [view] if task["due"] else []
        self.lookup = {"period": "all", "dated": dated, "needs_review": [] if task["due"] else [view],
                       "task": view, "similar": similar}
        return {"task": view, "similar": similar}

    # 5 ───────────────────────────────────────────────────────────────────────────
    def build_plan(self, horizon: str = DEFAULT_HORIZON, availability: str = "") -> dict:
        """Propose study blocks with the deterministic scheduler and save them as a draft for approval."""
        if not self.planning_authorized:
            self.log("build_plan", f"{horizon}, {availability!r}", "refused · the student did not ask for a plan")
            return {"status": "not_requested", "detail": "Only build or revise a plan when the student asks."}
        self.finish_email_before_context()
        with self.lock:
            if not self.planning_context_read:
                self.log("build_plan", f"{horizon}, {availability!r}", "refused · planning context not retrieved")
                return {"status": "needs_context", "detail": "Call retrieve_context without a task_id first to read the task list and planning preferences."}
            # The budget comes from the student's own words: the whole message first (the model may quote only
            # part of it, "saturday afternoon" out of "a couple of hours saturday afternoon"), then a phrase the
            # model quoted from it.
            requested = requested_horizon(self.message)
            # The days come from the student's words too: a day the model names but the student did not
            # ("weekend" for "plan 2 hours") is replaced by the next 7 days. The app passes the days of a
            # pending question, which the student gave in an earlier message.
            chosen = " ".join(str(horizon or "").split()).casefold()
            if self.driver != "app" and chosen not in self.message.casefold():
                chosen = ""
            horizon = requested or chosen or DEFAULT_HORIZON
            budget = parse_availability(self.message)
            words = " ".join(str(availability or "").split())
            if budget is None and words and normalize(words) in normalize(self.message):
                budget = parse_availability(words)
            per_day = day_budgets(self.message)  # "Saturday for 2 hours and Sunday for 4 hours"
            problem = time_problem(self.message)  # "from 18:00 to 08:00", "from 25:00": say so, never guess
            if problem:
                result = {"status": "invalid_availability", "reason": problem}
                args = f"{horizon}, {availability or self.message!r}"
            elif per_day:
                result = make_plan(self.database, horizon, None, budgets=per_day)
                args = ", ".join(f"{day.isoformat()} {minutes} min" for day, (minutes, _) in sorted(per_day.items()))
            elif budget is None and self.conflicts and requested is None:
                conflict = self.conflicts[0]
                result = revise_plan(
                    self.database, conflict["plan_id"], because=conflict["reasons"], earliest=conflict.get("earliest")
                )
                args = f"revise plan #{conflict['plan_id']}"
            elif budget is None:
                result = {"status": "needs_availability", "horizon": horizon}
                args = f"{horizon}, {availability!r}"
            else:
                result = make_plan(self.database, horizon, budget["available_minutes"], budget["start_time"])
                args = f"{horizon}, {availability or self.message!r}"
            self.plan = result
            if result["status"] in ("needs_availability", "invalid_availability"):
                self.clarify = {"kind": "availability"}
                if horizon != DEFAULT_HORIZON:
                    days = horizon_days(horizon)
                    self.clarify["horizon"] = days[0].isoformat() if days and len(days) == 1 else horizon
                start, _, _ = read_clock(self.message.casefold())
                if start is not None and not problem:
                    self.clarify["start_time"] = f"{start // 60:02d}:{start % 60:02d}"
            if result["status"] == "draft":
                summary = f"draft #{result['plan_id']} · {len(result['blocks'])} block(s) over {len({b.get('day', result['day']) for b in result['blocks']})} day(s) · waiting for approval"
            else:
                summary = result["status"].replace("_", " ") + (f" · {result['reason']}" if result.get("reason") else "")
            self.log("build_plan", args, summary)
            return result

    def change_plan(self, request: dict) -> bool:
        """A change to the confirmed plan read by rules (plan_changes.change_request): clear, move or re-time
        days. It goes through make_plan like build_plan and waits for the Approve button. False when the
        request does not concern the confirmed plan."""
        with self.lock:
            result = apply_change(self.database, request)
            if result is None:
                return False
            self.plan = result
            parts = [f"clear {', '.join(day.isoformat() for day in request['clear'])}"] if request["clear"] else []
            parts += [f"{day.isoformat()} {minutes or 'same'} min from {start or 'same time'}"
                      for day, (minutes, start) in sorted(request["budgets"].items())]
            if request["move_to"] is not None:
                parts.append(f"move to {request['move_to'].isoformat()}")
            parts += [f"busy {day.isoformat()} {low}-{high}" for day, spans in sorted((request.get("busy") or {}).items())
                      for low, high in spans]
            if result["status"] == "manual_change":  # Nothing drafted: the student edits the plan by hand.
                self.log("retrieve_context", "plan check · " + "; ".join(parts),
                         f"{len(result['blocks'])} confirmed block(s) overlap · no change, edit by hand")
                return True
            if result["status"] == "draft":
                summary = (f"draft #{result['plan_id']} · {len(result['blocks'])} block(s)"
                           + (f" · clears {len(result.get('cleared', []))} day(s)" if result.get("cleared") else "")
                           + " · waiting for approval")
            else:
                summary = result["status"].replace("_", " ") + (f" · {result['reason']}" if result.get("reason") else "")
            self.log("build_plan", "change · " + "; ".join(parts), summary)
            return True


# A dotted date is removed with its "due"; a relative day only at the end, so "Tonight's reading" keeps its name.
DATE_WORDS = "|".join(f"(?:{p})" for p in (ISO_DATE, MONTH_DATE, SLASH_DATE, SHORT_DASH_DATE, WEEKDAY_DATE, DOT_DATE, RELATIVE_DAY + r"\W*$"))


# Vague or relative "when" words a student puts after a task's name ("due soon", "in two weeks", "at 11:59pm").
# From PR #29.
VAGUE_WHEN = (r"(?:(?:due|by|on|for|in|at)\s+)?(?:soon(?:ish)?|sometime(?:\s+(?:soon|this\s+week|next\s+week))?|whenever|"
              r"later|today|tonight|tomorrow|yesterday|(?:this|next)\s+week|(?:the\s+)?end\s+of\s+(?:the\s+)?(?:month|week|semester)|"
              r"in\s+(?:a|one|two|three|four|\d+)\s+(?:days?|weeks?)|\d{1,2}(?::\d{2})?\s*(?:am|pm)(?:\s+[a-z]{2,4})?)")


def chat_title(text: str) -> str:
    """The task's name without the add verb or the deadline the student wrote around it
    ("Add a statistics homework due Dec 10" → "statistics homework", "remind me to study end of month" → "study")."""
    title = " ".join(str(text or "").split())
    title = re.sub(DATE_WORDS, " ", title, flags=re.I)
    title = re.sub(r"\b(?:on|to)\s+(?:my|the)\s+(?:list|calendar|task\s*list|tasks)\b", " ", title, flags=re.I)
    title = re.sub(r"[\s,]+(?:thanks|thx|pls|plz|please)[.!]*$", "", title.strip(), flags=re.I)
    for _ in range(3):  # "due at 11:59pm", then "due"
        title = re.sub(rf"[\s,]*\b{VAGUE_WHEN}[\s.!?]*$", "", title.strip(), flags=re.I)
        title = re.sub(r"\b(?:due|by|on|before|for|at|to)\s*$", "", title.strip(" .,:;\"'"), flags=re.I)
    title = re.sub(r"^(?:(?:please|pls|plz|yo|hey|add|create|put(?:\s+down)?|remind\s+me\s+(?:to|about|of)|"
                   r"(?:a\s+)?task(?:\s+for)?:?|a|an|the|my)\s+)+", "", title.strip(), flags=re.I)
    return " ".join(title.split()).strip(" .,:;\"'")[:160]


def candidate_view(candidate_id: str, record: dict) -> dict:
    """What the model sees of a candidate: fields and a short supporting excerpt, not the whole email."""
    view = {
        "candidate_id": candidate_id,
        "title": record["title"],
        "course": task_course(record),
        "category": record.get("category", "assignment"),
        "due": record["due"],
        "excerpt": (record.get("excerpt") or "")[:200],
        "confidence": "needs review" if record.get("review") or not record["due"] else "high",
    }
    if record.get("review"):
        view["review"] = record["review"]
    if record.get("link"):
        view["link"] = record["link"]
    return view


def finish_sync(workflow: Workflow) -> None:
    """Run whatever the sync still needs, in the proposal's order, with the same tools.

    Used when no model is available, and after the model's turn so a skipped message or candidate is
    still handled. The calls are logged as made by the app.
    """
    workflow.driver = "app"
    if not workflow.mail_checked and workflow.mailbox is not None:
        workflow.list_gmail_messages("", MAX_LIST)
    for source_id in list(workflow.listed):
        workflow.extract_action_items("", source_id)
    for candidate_id, candidate in list(workflow.candidates.items()):
        if candidate["kind"] == "email":
            workflow.upsert_task(candidate_id)


def sync_report(workflow: Workflow) -> dict:
    """One line per message read: new tasks, a changed date, a saved task flagged, already saved, no deadline
    found, or personal."""
    messages = []
    for source_id in workflow.listed:
        message_id, subject, _ = workflow.emails[source_id]
        extraction = workflow.extracted.get(source_id, {"candidates": [], "rejected": [], "extractor": "skipped"})
        outcomes = [workflow.outcomes.get(c["candidate_id"], {"status": "skipped", "title": c["title"]}) for c in extraction["candidates"]]
        added = [o["title"] for o in outcomes if o["status"] == "created"]
        updated = [o["title"] for o in outcomes if o["status"] == "updated"]
        if not extraction["candidates"]:
            result, titles = "no_deadline", []
        elif added:
            result, titles = "added", added + updated
        elif updated:
            result, titles = "updated", updated
        elif any(o["status"] == "flagged" for o in outcomes):
            result, titles = "flagged", [o["title"] for o in outcomes if o["status"] == "flagged"]
        else:
            result, titles = "known", [o["title"] for o in outcomes]
        messages.append({
            "id": message_id, "subject": subject, "result": result, "tasks": titles,
            "rejected": extraction["rejected"], "added": len(added), "updated": len(updated),
            # The model failed and the rules read it: not recorded as processed, so the next sync retries it.
            "retry": extraction["extractor"].startswith("rules (model failed"),
        })
    for message_id, subject in workflow.personal:
        messages.append({"id": message_id, "subject": subject, "result": "personal", "tasks": [],
                         "rejected": [], "added": 0, "updated": 0})
    extractors = {workflow.extracted[s]["extractor"] for s in workflow.listed if s in workflow.extracted}
    return {
        "mailbox": workflow.mailbox.label if workflow.mailbox else None,
        "extractor": ", ".join(sorted(extractors)) or "none",
        "messages": messages,
        "added": sum(m["added"] for m in messages),
        "updated": sum(m["updated"] for m in messages),
        "no_deadline": sum(m["result"] == "no_deadline" for m in messages),
        "personal": len(workflow.personal),
        "screener": workflow.screener,
        "rejected": sum(len(m["rejected"]) for m in messages),
        "more": workflow.more,
    }
