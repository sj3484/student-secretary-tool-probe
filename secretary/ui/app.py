"""Layer 5 · UI: chat, saved tasks, the study plan, and agent activity.

Started through app.py at the repository root. Imports go through
secretary.pipeline; chat goes through the agent layer; the task and plan panels
read and update the storage layer directly.
"""

import html
import os
import re
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd
import streamlit as st
from pydantic_ai.exceptions import AgentRunError, ModelHTTPError

from secretary.agent.planner import describe_plan, estimate, parse_steps, replan_stale, suggest_steps
from secretary.agent.secretary_agent import answer_question
from secretary.config import DEFAULT_DATABASE, DEMO_DATE
from secretary.pipeline import (
    ASK_AFTER_DAYS,
    MAX_BACKFILL_DAYS,
    check_gmail,
    check_window,
    import_course_schedule,
    import_sample_inbox,
)
from secretary.processing.email_parser import gmail_link, link_problem
from secretary.sources.gmail import client_config, gmail_query, revoke, sign_in
from secretary.storage.task_store import (
    CATEGORIES,
    PROTECTED_DAYS,
    confirmed_plans,
    correct_task,
    delete_task,
    last_gmail_check,
    latest_plan,
    list_steps,
    list_tasks,
    load_preferences,
    resolve_plan,
    save_preferences,
    save_steps,
    set_step_done,
    set_task_completion,
    set_task_minutes,
    update_task_due,
)

st.set_page_config(page_title="Student Secretary", page_icon=":material/event_note:", layout="wide")
st.html(
    """
    <style>
      .block-container { max-width: 1280px; padding-top: 2rem; padding-bottom: 2rem; }
      [data-testid="stCaptionContainer"] { color: #475467; }

      /* Cards: white panels on the soft page background. */
      [class*="st-key-card-"] {
        background: #FFFFFF; border: 1px solid #C9D0DA; border-radius: 16px;
        padding: 1.1rem 1.2rem; box-shadow: 0 1px 3px rgba(16, 24, 40, 0.10), 0 2px 10px rgba(16, 24, 40, 0.05);
      }
      .ss-card-title { font-size: 0.78rem; font-weight: 650; letter-spacing: 0.06em; text-transform: uppercase;
        color: #344054; margin: 0 0 0.15rem; }

      /* Header */
      .ss-hero { display: flex; align-items: center; gap: 0.9rem; }
      .ss-logo { width: 46px; height: 46px; border-radius: 13px; display: grid; place-items: center;
        background: linear-gradient(135deg, #4C6EF5 0%, #7048E8 100%); box-shadow: 0 6px 16px rgba(76, 110, 245, 0.28); }
      .ss-logo::after { content: ""; width: 24px; height: 24px; background: no-repeat center / contain
        url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='white' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'%3E%3Crect x='3' y='4' width='18' height='18' rx='3'/%3E%3Cpath d='M16 2v4M8 2v4M3 10h18M8 15l2.5 2.5L16 13'/%3E%3C/svg%3E"); }
      .ss-title { font-size: 1.6rem; font-weight: 700; letter-spacing: -0.02em; margin: 0; line-height: 1.15; }
      .ss-sub { color: #475467; font-size: 0.92rem; margin: 0.15rem 0 0; }
      .ss-today { display: inline-flex; align-items: center; gap: 0.45rem; padding: 0.45rem 0.85rem;
        border-radius: 999px; background: #FFFFFF; border: 1px solid #C9D0DA; color: #1D2939; font-size: 0.88rem; }
      .ss-dot { width: 8px; height: 8px; border-radius: 50%; background: #12B886; display: inline-block; }

      /* Stats */
      .ss-stats { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 0.85rem; }
      .ss-stat { background: #FFFFFF; border: 1px solid #C9D0DA; border-radius: 16px; padding: 0.9rem 1.1rem;
        box-shadow: 0 1px 3px rgba(16, 24, 40, 0.10); border-left: 4px solid var(--accent); }
      .ss-stat-value { font-size: 1.75rem; font-weight: 700; letter-spacing: -0.02em; line-height: 1.1;
        font-variant-numeric: tabular-nums; color: #111827; }
      .ss-stat-label { color: #344054; font-weight: 500; font-size: 0.85rem; margin-top: 0.15rem; }

      /* Reminders */
      .ss-remind, .ss-remind-urgent { display: flex; gap: 0.7rem; align-items: flex-start; padding: 0.7rem 1rem;
        border-radius: 14px; font-size: 0.9rem; line-height: 1.55; }
      .ss-remind { background: #FFE3E3; border: 1px solid #FFA8A8; color: #5C1A1A; }
      .ss-remind-urgent { background: #FFF3BF; border: 1px solid #FFD43B; color: #4A3A0E; }
      .ss-bell { font-size: 1.1rem; line-height: 1.4; }

      /* Source tiles */
      [class*="st-key-tile-"] { background: #F2F4F7; border: 1px solid #D0D5DD; border-radius: 12px;
        padding: 0.8rem 0.9rem; height: 100%; }
      .ss-tile-head { display: flex; align-items: center; gap: 0.55rem; font-weight: 650; color: #111827; }
      .ss-tile-icon { width: 30px; height: 30px; border-radius: 9px; display: grid; place-items: center; font-size: 1rem; }
      .ss-tile-text { color: #475467; font-size: 0.85rem; margin: 0.35rem 0 0; line-height: 1.45; }
      .ss-avatar { width: 30px; height: 30px; border-radius: 50%; display: grid; place-items: center; color: #fff;
        font-weight: 700; font-size: 0.85rem; background: linear-gradient(135deg, #12B886, #0CA678); }

      /* Chat */
      [data-testid="stChatMessage"] { background: transparent; padding: 0.45rem 0.25rem; }
      .ss-empty { color: #344054; font-size: 0.93rem; line-height: 1.65; padding: 0.4rem 0.2rem; }
      .ss-empty h4 { color: #111827; font-size: 1.05rem; font-weight: 650; margin: 0 0 0.6rem; }
      .ss-step { display: flex; gap: 0.7rem; align-items: flex-start; margin: 0.55rem 0; }
      .ss-step-n { flex: none; width: 24px; height: 24px; border-radius: 50%; background: #EDF2FF; color: #3B5BDB;
        display: grid; place-items: center; font-size: 0.8rem; font-weight: 700; }
      .ss-step b { color: #1F2328; font-weight: 600; }
      .ss-note { margin-top: 1rem; padding: 0.6rem 0.8rem; border-radius: 10px; background: #F2F4F7; border: 1px solid #E4E7EC; font-size: 0.86rem; }

      /* Task rows */
      .st-key-task-list [data-testid="stHorizontalBlock"] { padding: 0.55rem 0.2rem; border-bottom: 1px solid #E4E7EC; }
      .st-key-task-list [data-testid="stMarkdownContainer"] p { margin-bottom: 0; line-height: 1.45; }
      .ss-chip { width: 46px; border-radius: 10px; text-align: center; padding: 0.25rem 0 0.3rem;
        background: var(--bg); color: var(--fg); line-height: 1.05; }
      .ss-chip-m { font-size: 0.66rem; font-weight: 700; letter-spacing: 0.06em; text-transform: uppercase; }
      .ss-chip-d { font-size: 1.15rem; font-weight: 700; font-variant-numeric: tabular-nums; }
      .ss-section { display: flex; align-items: center; gap: 0.5rem; margin: 0.95rem 0 0.15rem; font-size: 0.74rem;
        font-weight: 700; letter-spacing: 0.06em; text-transform: uppercase; color: var(--c); }
      .ss-section::before { content: ""; width: 7px; height: 7px; border-radius: 50%; background: var(--c); }
      .ss-count { background: #E4E7EC; color: #344054; border-radius: 999px; padding: 0.05rem 0.5rem;
        font-size: 0.72rem; letter-spacing: 0; }
      .ss-saved { margin: 0.45rem 0 0; font-size: 0.8rem; color: #2B8A3E; font-weight: 600; }

      /* Plan */
      .ss-time { font-variant-numeric: tabular-nums; color: #3B5BDB; font-weight: 600; font-size: 0.88rem; }
      .ss-plan-head { font-size: 1.05rem; font-weight: 650; color: #111827; margin: 0.4rem 0 0.1rem; }
    </style>
    """
)

database = Path(os.environ.get("STUDENT_SECRETARY_DB", DEFAULT_DATABASE))
messages = st.session_state.setdefault("messages", [])
activity = st.session_state.setdefault("activity", [])
PERIODS = {"All": "all", "Today": "today", "This week": "this_week", "This month": "this_month"}
SUGGESTIONS = [
    "List my assignments and due dates",
    "What is due this week?",
    "Plan two hours this weekend",
    "Add a quiz due 2026-12-11",
]
CATEGORY_BADGES = {
    "payment": ":violet-badge[Payment]",
    "appointment": ":blue-badge[Appointment]",
    "deadline": ":gray-badge[Admin deadline]",
}
CATEGORY_NAMES = {"assignment": "Assignment", "payment": "Payment", "appointment": "Appointment", "deadline": "Admin deadline"}
AVATARS = {"user": ":material/person:", "assistant": ":material/event_note:"}
PLAN_STATUS = {
    "draft": ("Draft · needs your confirmation", "blue"),
    "stale": ("Stale · tasks changed", "orange"),
    "confirmed": ("Confirmed", "green"),
    "canceled": ("Canceled", "gray"),
    "superseded": ("Replaced by a newer plan", "gray"),
}


def log(text: str) -> None:
    activity.insert(0, (datetime.now().strftime("%H:%M:%S"), text))


def safe(text: str) -> str:
    """Show stored titles as plain text in Markdown."""
    return re.sub(r"([\\`*_{}\[\]<>()#+\-.!|~:$])", r"\\\1", text)


def short_day(value: str) -> str:
    day = date.fromisoformat(value)
    return f"{day:%a}, {day:%b} {day.day}"


def source_label(task: dict) -> str:
    if task["source_subject"] == "Manual entry":
        return "Added in chat"
    if task["source_id"].startswith("gmail:"):
        return "Gmail"
    if task["source_url"]:
        return "Course schedule"
    return "Email"


def relative_due(value: str) -> str:
    """How far the deadline is from today, in words."""
    days = (date.fromisoformat(value) - DEMO_DATE).days
    if days == 0:
        return "due today"
    if days == 1:
        return "due tomorrow"
    if days > 1:
        return f"in {days} days"
    return f"{-days} day{'s' if days < -1 else ''} overdue"


def task_section(task: dict) -> str:
    if task["completed"]:
        return "Done"
    if not task["due"]:
        return "Needs a date"
    if task["due"] < DEMO_DATE.isoformat():
        return "Overdue"
    if task["due"] <= (DEMO_DATE + timedelta(days=7)).isoformat():
        return "Next 7 days"
    return "Later"


# Section order and colors in the task list.
SECTIONS = {
    "Overdue": "#E03131",
    "Next 7 days": "#3B5BDB",
    "Later": "#5C7CFA",
    "Needs a date": "#E8590C",
    "Done": "#2B8A3E",
}


def source_link(task: dict) -> tuple[str, str] | None:
    """(button label, URL) for the task's original source, or None for sample emails and chat tasks."""
    if task["source_id"].startswith("gmail:"):
        # Built from the message ID, so tasks imported before links were stored also get one.
        message_id = task["source_id"].split(":")[1]
        return "Open email in Gmail", gmail_link(message_id, st.session_state.get("gmail_account"))
    if task["source_url"]:
        return "Open source", task["source_url"]
    return None


def gmail_account() -> str | None:
    """The signed-in Gmail address, or None. An expired token counts as signed out."""
    credentials = st.session_state.get("gmail_credentials")
    if credentials is None:
        return None
    if not credentials.valid:
        forget_gmail()
        log("Gmail · session expired · sign in again")
        return None
    return st.session_state.get("gmail_account")


def forget_gmail() -> None:
    st.session_state.pop("gmail_credentials", None)
    st.session_state.pop("gmail_account", None)


def sign_in_gmail() -> None:
    config = client_config()
    if config is None:
        st.session_state["gmail_setup_missing"] = True
        log("Gmail · sign-in unavailable · the app's OAuth client file is missing")
        return
    try:
        with st.spinner("Finish signing in with Google in the browser tab that just opened…"):
            credentials, email = sign_in(config)
    except Exception as error:  # UI boundary: a canceled or failed sign-in leaves the app usable.
        log(f"Gmail sign-in failed · {type(error).__name__}")
        st.toast("Google sign-in did not finish. Try again.", icon=":material/error:")
        return
    st.session_state["gmail_credentials"] = credentials
    st.session_state["gmail_account"] = email
    st.session_state.pop("gmail_setup_missing", None)
    log(f"Gmail · signed in as {email} · read-only")
    start_gmail_check(email)  # Signing in checks for new mail right away.


def sign_out_gmail() -> None:
    credentials = st.session_state.get("gmail_credentials")
    revoked = credentials is not None and revoke(credentials)
    log(f"Gmail · signed out{' · access revoked' if revoked else ''}")
    forget_gmail()


def ago(seconds: int) -> str:
    if seconds < 90:
        return "just now"
    if seconds < 5400:
        return f"{round(seconds / 60)} min ago"
    if seconds < 2 * 86400:
        return f"{round(seconds / 3600)} h ago"
    return f"{round(seconds / 86400)} days ago"


def start_gmail_check(account: str) -> None:
    """Check from the last check (or 14 days back the first time). After a gap of more than a week,
    ask the student how far back to read instead of reading."""
    kind, after = check_window(last_gmail_check(database, account), int(time.time()))
    if kind == "ask":
        st.session_state["gmail_ask_since"] = after
        log(f"Gmail · last check {ago(int(time.time()) - after)} · asking how far back to read")
        return
    run_gmail_check(account, after)


def run_gmail_check(account: str, after: int) -> None:
    st.session_state.pop("gmail_ask_since", None)
    try:
        with st.spinner("Checking Gmail for new course emails…"):
            report = check_gmail(st.session_state["gmail_credentials"], database, account, after=after, now=int(time.time()))
    except Exception as error:  # UI boundary: keep saved tasks usable whatever Google returns.
        log(f"Gmail check failed · {type(error).__name__} · saved tasks are still available")
        st.toast("Gmail could not be read. Sign in again and retry.", icon=":material/error:")
        return
    st.session_state["gmail_report"] = report
    summary = gmail_summary(report)
    log(f"Gmail check · {summary}")
    st.toast(summary, icon=":material/inbox:" if report["messages"] else ":material/check:")


def gmail_summary(report: dict) -> str:
    count = len(report["messages"])
    if not count:
        return "No new emails"
    parts = [f"{count} new email{'s' if count != 1 else ''}"]
    if report["added"]:
        parts.append(f"{report['added']} task{'s' if report['added'] != 1 else ''} added")
    if report["updated"]:
        parts.append(f"{report['updated']} date{'s' if report['updated'] != 1 else ''} updated")
    if report["no_deadline"]:
        parts.append(f"{report['no_deadline']} with no deadline found")
    return " · ".join(parts)


RESULT_TEXT = {
    "added": ":green[New task]",
    "updated": ":blue[Date updated]",
    "known": ":gray[Already saved]",
    "no_deadline": ":orange[No deadline found · check it yourself]",
}


def queue_suggestion() -> None:
    st.session_state["queued"] = st.session_state.get("suggestion")
    st.session_state["suggestion"] = None


def ask_delete(source_id: str | None) -> None:
    st.session_state["confirm_delete"] = source_id


def remove_task(task: dict) -> None:
    st.session_state["confirm_delete"] = None
    if delete_task(database, task["source_id"]):
        log(f"Deleted · {task['title']}")
        st.toast(f"Deleted “{task['title']}”.", icon=":material/delete:")


def toggle_task(task: dict) -> None:
    done = st.session_state[f"done-{task['source_id']}"]
    set_task_completion(database, task["source_id"], done)
    log(f"{'Marked complete' if done else 'Reopened'} · {task['title']}")
    if done and task["actual_minutes"] is None and task["category"] == "assignment":
        st.toast("Add how long it took in the task's menu, so future estimates learn from it.", icon=":material/timer:")


def toggle_step(task: dict, step: dict) -> None:
    done = st.session_state[f"step-{step['id']}"]
    if set_step_done(database, step["id"], done):
        log(f"All steps done · {task['title']} marked complete")
    else:
        log(f"Step {'done' if done else 'reopened'} · {task['title']} · {step['title']}")


def fill_suggested_steps(task: dict, minutes: int) -> None:
    st.session_state[f"steps-text-{task['source_id']}"] = "\n".join(
        f"{title} | {length}" for title, length in suggest_steps(task["title"], minutes)
    )


def run_chat(question: str) -> tuple[str, str]:
    """Send one message through the agent and return the reply and its activity line."""
    trace = []
    st.session_state["latest_tool_trace"] = trace
    try:
        reply = answer_question(
            question,
            database,
            pending_title=st.session_state.get("pending_title"),
            pending_plan=st.session_state.get("pending_plan", False),
            trace=trace,
        )
    except ModelHTTPError as error:
        log("Model error · saved tasks are still available")
        if error.status_code == 429:
            return "The model's free-tier limit is busy. Try again in a minute.", "Model unavailable"
        return "The model is unavailable. Your tasks are still in the Tasks panel.", "Model unavailable"
    except ValueError as error:
        message = str(error)
        if message != "A Gemini free-tier API key is required to use chat.":
            message = "The model is unavailable. Your tasks are still in the Tasks panel."
        log("Model error · saved tasks are still available")
        return message, "Model unavailable"
    except (AgentRunError, OSError):
        log("Model error · saved tasks are still available")
        return "The model is unavailable. Your tasks are still in the Tasks panel.", "Model unavailable"

    steps = []
    if reply.lookup is not None:
        lookup = reply.lookup
        detail = f"{len(lookup['dated'])} dated, {len(lookup['needs_review'])} to review"
        steps.append(f"find_tasks({lookup['period']}) · {detail}")
    if reply.creation is not None:
        status = reply.creation["status"]
        tool = "create_task" if any(name == "create_task" for name, _ in trace) else "Saved date reply"
        steps.append(f"{tool} · {status.replace('_', ' ')}")
        if status == "needs_date":
            st.session_state["pending_title"] = reply.creation["title"]
        else:
            st.session_state.pop("pending_title", None)
    if reply.planning is not None:
        status = reply.planning["status"]
        st.session_state["pending_plan"] = status in ("needs_availability", "invalid_availability")
        tool = "Availability reply" if any(name == "availability_reply" for name, _ in trace) else "propose_plan"
        step = f"{tool} · {status.replace('_', ' ')}"
        if reply.planning.get("reason") and status == "invalid_availability":
            step += f" · {reply.planning['reason']}"
        steps.append(step)
        if status == "draft":
            st.session_state["panel"] = "Plan"
    checks = {
        "passed": "Output check passed",
        "replaced": "Output check replaced the answer with saved data",
        "blocked": "Output check blocked unverified dates",
    }
    if reply.check in checks:
        steps.append(checks[reply.check])
    if not steps:
        steps.append("Handled by an app rule" if not trace else "No tool needed")
    for step in steps:
        log(step)
    return reply.text, " → ".join(steps)


# Header
head, today = st.columns([3, 1], vertical_alignment="center")
head.html(
    "<div class='ss-hero'>"
    "<div class='ss-logo'></div>"
    "<div><p class='ss-title'>Student Secretary</p>"
    "<p class='ss-sub'>Course deadlines, tasks, and study plans in one place</p></div></div>"
)
with today.container(horizontal=True, horizontal_alignment="right"):
    st.html(
        f"<span class='ss-today'><span class='ss-dot'></span>Today · "
        f"{DEMO_DATE:%a, %b} {DEMO_DATE.day}, {DEMO_DATE.year}</span>"
    )

# Data sources: Gmail (each student signs in with their own Google account, read-only),
# the public course schedule, and the synthetic sample emails.
with st.container(key="card-sources"):
    st.html("<p class='ss-card-title'>Data sources</p>")
    gmail_col, course_col, sample_col = st.columns([1.6, 1, 1])
    account = gmail_account()
    with gmail_col, st.container(key="tile-gmail"):
        if account is None:
            st.html(
                "<div class='ss-tile-head'><span class='ss-tile-icon' style='background:#FFF0F0'>✉️</span>Gmail</div>"
                "<p class='ss-tile-text'>Not signed in. Sign in with your Google account to import deadlines "
                "from course emails. Read-only: the app can never send or delete mail.</p>"
            )
            if st.button("Sign in with Google", icon=":material/login:", type="primary"):
                sign_in_gmail()
                st.rerun()
        else:
            initial = html.escape(account[:1].upper())
            avatar, who = st.columns([0.12, 0.88], vertical_alignment="center", gap="small")
            avatar.html(f"<div class='ss-avatar'>{initial}</div>")
            who.markdown(f"**Gmail** · :green-badge[Connected]  \nSigned in as {safe(account)} :gray[· read-only]")
            with st.container(horizontal=True):
                if st.button(
                    "Check for new emails", icon=":material/inbox:", type="primary",
                    help="Reads course emails received since the last check. Already-read emails are skipped.",
                ):
                    start_gmail_check(account)
                with st.popover("Read from a date", icon=":material/history:", type="tertiary"):
                    today = date.today()
                    since_day = st.date_input(
                        "Read emails received since", value=today - timedelta(days=14),
                        min_value=today - timedelta(days=MAX_BACKFILL_DAYS), max_value=today, key="gmail-since",
                    )
                    if st.button("Read from this date", key="gmail-since-go", type="primary"):
                        run_gmail_check(account, int(datetime.combine(since_day, datetime.min.time()).timestamp()))
                if st.button("Sign out", icon=":material/logout:", type="tertiary"):
                    sign_out_gmail()
                    st.rerun()
            if (asked := st.session_state.get("gmail_ask_since")) is not None:
                days = round((time.time() - asked) / 86400)
                st.info(f"Your last Gmail check was {days} days ago. Read all {days} days, or only the last {ASK_AFTER_DAYS}?")
                read_all, read_week = st.columns(2)
                if read_all.button(f"Read all {days} days", key="gmail-ask-all", width="stretch"):
                    run_gmail_check(account, asked)
                if read_week.button(f"Only the last {ASK_AFTER_DAYS} days", key="gmail-ask-week", width="stretch"):
                    run_gmail_check(account, int(time.time()) - ASK_AFTER_DAYS * 86400)
            last = last_gmail_check(database, account)
            st.caption(
                (f"Last checked {ago(int(time.time()) - last)}" if last else "Not checked yet")
                + f" · filter: `{gmail_query()}`"
            )
            report = st.session_state.get("gmail_report")
            if report:
                with st.expander(f"Last check · {gmail_summary(report)}", expanded=bool(report["no_deadline"])):
                    if not report["messages"]:
                        st.caption("No emails arrived since the previous check.")
                    for item in report["messages"]:
                        titles = f" · {safe(', '.join(item['tasks']))}" if item["tasks"] else ""
                        link = gmail_link(item["id"], account)
                        st.markdown(f"✉ {safe(item['subject'] or '(no subject)')}  \n{RESULT_TEXT[item['result']]}{titles} · [open]({link})")
                    if report["more"]:
                        st.warning("More emails matched than one check reads. Check again to continue.")
        saved_slots = {"Gmail": st.empty()}
    with course_col, st.container(key="tile-course"):
        st.html(
            "<div class='ss-tile-head'><span class='ss-tile-icon' style='background:#EDF2FF'>🎓</span>Course schedule</div>"
            "<p class='ss-tile-text'>COMS 4995-15 homework and project deadlines from the public schedule.</p>"
        )
        if st.button("Import course schedule", icon=":material/school:"):
            try:
                with st.spinner("Reading the public course schedule…"):
                    count, mode = import_course_schedule(database)
                source = "live course schedule" if mode == "live" else "bundled course snapshot"
                log(f"Course import · {source} · {count} row(s) added or updated")
                st.toast(f"Imported from the {source}.", icon=":material/check:")
            except (OSError, ValueError):
                log("Course import failed · saved tasks are still available")
                st.toast("The course schedule could not be read.", icon=":material/error:")
        saved_slots["Course schedule"] = st.empty()
    with sample_col, st.container(key="tile-sample"):
        st.html(
            "<div class='ss-tile-head'><span class='ss-tile-icon' style='background:#FFF9DB'>📨</span>Sample emails</div>"
            "<p class='ss-tile-text'>Three synthetic course emails, for trying the app without Gmail.</p>"
        )
        if st.button("Load sample emails", icon=":material/mail:"):
            count = import_sample_inbox(database)
            log(f"Sample inbox · {count} task(s) added or updated")
            st.toast(f"{count} task(s) added or updated from sample emails.", icon=":material/check:")
        saved_slots["Email"] = st.empty()
    if st.session_state.get("gmail_setup_missing"):
        st.warning(
            "Gmail sign-in is not set up on this computer yet. Save the app's Google OAuth client "
            "(Desktop app type) as `.local/gmail_client.json`, or set `STUDENT_SECRETARY_GMAIL_CLIENT` "
            "to its path, then click Sign in with Google again. See the README section “Gmail sign-in”.",
            icon=":material/key:",
        )

# At a glance (read after the imports above, so the numbers include them).
all_tasks = list_tasks(database, "all")
open_tasks = [task for task in all_tasks if not task["completed"]]
preferences = load_preferences(database)
finished_history = [task for task in all_tasks if task["completed"] and task["actual_minutes"]]
all_steps = list_steps(database)
for label, slot in saved_slots.items():
    saved = sum(source_label(task) == label for task in all_tasks)
    if saved:
        slot.html(f"<p class='ss-saved'>✓ {saved} task{'s' if saved != 1 else ''} saved</p>")
week = {task["source_id"] for task in list_tasks(database, "this_week", include_completed=False) if task["due"]}
stats = [
    ("Due this week", sum(task["source_id"] in week for task in open_tasks), "#4C6EF5"),
    ("Overdue", sum(bool(task["due"]) and task["due"] < DEMO_DATE.isoformat() for task in open_tasks), "#FA5252"),
    ("Need a date", sum(not task["due"] for task in open_tasks), "#FD7E14"),
    ("Completed", len(all_tasks) - len(open_tasks), "#12B886"),
]
st.html(
    "<div class='ss-stats'>"
    + "".join(
        f"<div class='ss-stat' style='--accent:{color}'><div class='ss-stat-value'>{value}</div>"
        f"<div class='ss-stat-label'>{label}</div></div>"
        for label, value, color in stats
    )
    + "</div>"
)

# In-app reminders: what is overdue, and what is due today or tomorrow (relative to the demo date).
tomorrow = (DEMO_DATE + timedelta(days=1)).isoformat()
overdue = [task for task in open_tasks if task["due"] and task["due"] < DEMO_DATE.isoformat()]
due_soon = [task for task in open_tasks if task["due"] and DEMO_DATE.isoformat() <= task["due"] <= tomorrow]
to_check = [task for task in open_tasks if task["review"] and task["due"]]
if overdue or due_soon or to_check:
    lines = []
    if due_soon:
        soon = [
            f"{html.escape(row['title'])} ({'today' if row['due'] == DEMO_DATE.isoformat() else 'tomorrow'})"
            for row in due_soon
        ]
        lines.append(f"<b>Due soon:</b> {', '.join(soon)}")
    if overdue:
        shown = ", ".join(html.escape(row["title"]) for row in overdue[:3])
        more = f" and {len(overdue) - 3} more" if len(overdue) > 3 else ""
        lines.append(f"<b>Overdue:</b> {shown}{more} · mark them done or set a new date in Tasks")
    if to_check:
        checks = [f"{html.escape(row['title'])} ({html.escape(row['review'])})" for row in to_check[:3]]
        lines.append(f"<b>Check before acting:</b> {'; '.join(checks)}")
    tone = "ss-remind-urgent" if due_soon or to_check else "ss-remind"
    st.html(f"<div class='{tone}'><span class='ss-bell'>⏰</span><div>{'<br>'.join(lines)}</div></div>")

chat_col, side_col = st.columns([1.25, 1], gap="medium")

# Chat
with chat_col, st.container(key="card-chat"):
    st.html("<p class='ss-card-title'>Assistant</p>")
    history = st.container(height=520, border=False)
    suggestions = st.empty()
    placeholder = (
        "Reply with the due date, for example 2026-12-13"
        if st.session_state.get("pending_title")
        else "Ask about deadlines, add a task, or plan study time"
    )
    typed = st.chat_input(placeholder, max_chars=500)
    question = (typed or st.session_state.pop("queued", None) or "").strip()
    if not messages and not question:
        suggestions.pills(
            "Try", SUGGESTIONS, key="suggestion", on_change=queue_suggestion,
            label_visibility="collapsed", wrap=True,
        )

    with history:
        if not messages and not question:
            st.html(
                "<div class='ss-empty'><h4>Hi! I keep track of your course deadlines.</h4>"
                "<div class='ss-step'><span class='ss-step-n'>1</span><span><b>Bring in your deadlines</b> · "
                "sign in to Gmail and import, or use the course schedule or sample emails above.</span></div>"
                "<div class='ss-step'><span class='ss-step-n'>2</span><span><b>Ask me</b> what is due, "
                "or add a task with its due date.</span></div>"
                "<div class='ss-step'><span class='ss-step-n'>3</span><span><b>Plan study time</b> · "
                "ask for a plan, then confirm it in the <b>Plan</b> tab.</span></div>"
                "<div class='ss-note'>Every answer comes from your saved tasks. "
                "Plans are saved only after you confirm them.</div></div>"
            )
        for role, text, meta in messages:
            with st.chat_message(role, avatar=AVATARS[role]):
                st.markdown(text)
                if meta:
                    st.caption(meta)
        if question:
            messages.append(("user", question, None))
            with st.chat_message("user", avatar=AVATARS["user"]):
                st.markdown(question)
            with st.chat_message("assistant", avatar=AVATARS["assistant"]):
                with st.spinner("Working…"):
                    text, meta = run_chat(question)
                st.markdown(text)
                st.caption(meta)
            messages.append(("assistant", text, meta))

# Side panel
with side_col, st.container(key="card-side"):
    tasks_tab, plan_tab, activity_tab = st.tabs(["Tasks", "Plan", "Activity"], key="panel", on_change="rerun")

with tasks_tab:
    view = st.segmented_control(
        "View", list(PERIODS), default="All", key="view", label_visibility="collapsed"
    )
    tasks = list_tasks(database, PERIODS[view or "All"])
    if not tasks:
        st.caption("No tasks yet. Import the course schedule, load the sample emails, or add one in chat.")
    else:
        done = sum(task["completed"] for task in tasks)
        st.progress(done / len(tasks), text=f"{done} of {len(tasks)} complete")
    groups = {name: [task for task in tasks if task_section(task) == name] for name in SECTIONS}
    with st.container(height=540, border=False, key="task-list"):
        for task in (task for name in SECTIONS for task in groups[name]):
            key = task["source_id"]
            section = task_section(task)
            if task is groups[section][0]:
                st.html(
                    f"<div class='ss-section' style='--c:{SECTIONS[section]}'>{section}"
                    f"<span class='ss-count'>{len(groups[section])}</span></div>"
                )
            check, chip, body, menu = st.columns([0.07, 0.14, 0.67, 0.12], vertical_alignment="center")
            check.checkbox(
                "Complete", value=bool(task["completed"]), key=f"done-{key}",
                on_change=toggle_task, args=(task,), label_visibility="collapsed",
            )
            # The section heading says the status; the row says how far away the deadline is.
            title = safe(task["title"])
            if task["completed"]:
                title, colors = f":gray[~~{title}~~]", ("#F1F3F5", "#868E96")
            elif not task["due"]:
                colors = ("#FFF4E6", "#E8590C")
            elif task["due"] < DEMO_DATE.isoformat():
                colors = ("#FFF5F5", "#E03131")
            elif task["due"] <= (DEMO_DATE + timedelta(days=1)).isoformat():
                colors = ("#FFF9DB", "#E67700")
            else:
                colors = ("#EDF2FF", "#3B5BDB")
            if task["due"]:
                day = date.fromisoformat(task["due"])
                month, number = f"{day:%b}", str(day.day)
            else:
                month, number = "date", "?"
            chip.html(
                f"<div class='ss-chip' style='--bg:{colors[0]};--fg:{colors[1]}'>"
                f"<div class='ss-chip-m'>{month}</div><div class='ss-chip-d'>{number}</div></div>"
            )
            if not task["due"]:
                due = ":orange[No due date yet · set it in the menu]"
            elif task["completed"]:
                due = f":gray[Was due {date.fromisoformat(task['due']):%a}]"
            else:
                # The chip on the left shows the date; the row says how far away it is.
                when = relative_due(task["due"])
                tone = "red" if section == "Overdue" else "orange" if when.startswith("due ") else "gray"
                due = f":{tone}[{when[0].upper() + when[1:]}]"
            kind = CATEGORY_BADGES.get(task["category"], "")
            check_badge = ":orange-badge[Check]" if task["review"] and task["due"] and not task["completed"] else ""
            steps = all_steps.get(key, [])
            if task["completed"] and task["actual_minutes"]:
                effort = f" · took {task['actual_minutes']} min"
            elif steps:
                effort = f" · {sum(step['done'] for step in steps)}/{len(steps)} steps"
            elif task["category"] == "assignment" and not task["completed"]:
                minutes, basis = estimate(task, finished_history, preferences)
                effort = f" · ~{minutes} min" + (" (learned)" if basis.startswith("learned") else "")
            else:
                effort = ""
            body.markdown(f"{title} {kind} {check_badge}  \n{due} :gray[· {source_label(task)}{effort}]")
            with menu.popover("", icon=":material/more_horiz:", type="tertiary"):
                assignment = task["category"] == "assignment"
                tabs = st.tabs(["Details", "Time & steps", "Correct"] if assignment else ["Details", "Correct"])
                with tabs[0]:
                    st.caption(task["excerpt"])
                    if task["review"]:
                        st.warning(task["review"], icon=":material/flag:")
                    if task["link"]:
                        if link_problem(task["link"], task["category"]):
                            # Shown as text, never as a button: the student checks it before visiting.
                            st.caption("Link in the email (not opened by the app):")
                            st.code(task["link"], language=None, wrap_lines=True)
                        else:
                            st.link_button("Open link from email", task["link"], icon=":material/link:")
                    if link := source_link(task):
                        st.link_button(link[0], link[1], icon=":material/open_in_new:")
                    new_due = st.date_input("Due date", value=task["due"], key=f"due-{key}")
                    if st.button("Save date", key=f"save-{key}", type="primary", disabled=new_due is None):
                        if update_task_due(database, task, new_due):
                            log(f"Deadline updated · {task['title']} · {new_due}")
                            st.rerun()
                        st.warning("The task changed or would duplicate an existing task.")
                    st.divider()
                    # Two steps, so one stray click never removes a task.
                    if st.session_state.get("confirm_delete") != key:
                        st.button(
                            "Delete task", key=f"delete-{key}", icon=":material/delete:", type="tertiary",
                            on_click=ask_delete, args=(key,),
                        )
                    else:
                        st.caption("Delete this task? A later re-import will not bring it back.")
                        yes, no = st.columns(2)
                        yes.button(
                            "Delete", key=f"delete-yes-{key}", type="primary", width="stretch",
                            on_click=remove_task, args=(task,),
                        )
                        no.button("Keep", key=f"delete-no-{key}", width="stretch", on_click=ask_delete, args=(None,))
                if assignment:
                    with tabs[1]:
                        st.markdown("**Time**")
                        guess, basis = estimate(task, finished_history, preferences)
                        left, right = st.columns(2)
                        own = left.number_input(
                            "Estimate (min)", min_value=0, max_value=1440, step=15,
                            value=task["estimate_minutes"] or 0, key=f"estimate-{key}",
                            help=f"0 = automatic (now {guess} min, {basis}).",
                        )
                        took = right.number_input(
                            "It took (min)", min_value=0, max_value=1440, step=15,
                            value=task["actual_minutes"] or 0, key=f"actual-{key}",
                            help="After you finish. Finished tasks teach the planner how long this kind of task takes.",
                        )
                        if st.button("Save time", key=f"time-{key}"):
                            try:
                                set_task_minutes(database, key, estimate=own or None, actual=took or None)
                            except ValueError as error:
                                st.warning(str(error))
                            else:
                                log(f"Time saved · {task['title']} · estimate {own or 'auto'} · took {took or '—'}")
                                st.rerun()

                        st.markdown("**Steps**")
                        steps = all_steps.get(key, [])
                        for step in steps:
                            st.checkbox(
                                f"{step['title']} · {step['minutes']} min", value=bool(step["done"]),
                                key=f"step-{step['id']}", on_change=toggle_step, args=(task, step),
                            )
                        text_key = f"steps-text-{key}"
                        if text_key not in st.session_state:
                            st.session_state[text_key] = "\n".join(f"{step['title']} | {step['minutes']}" for step in steps)
                        st.text_area(
                            "Break it into steps", key=text_key, height=120,
                            placeholder="One step per line, for example:\nOutline | 30\nDraft | 90",
                            help="The planner schedules the open steps in order. Leave empty to plan the task as one piece.",
                        )
                        suggest, save = st.columns(2)
                        suggest.button(
                            "Suggest steps", key=f"suggest-{key}", width="stretch",
                            on_click=fill_suggested_steps, args=(task, guess),
                        )
                        if save.button("Save steps", key=f"save-steps-{key}", type="primary", width="stretch"):
                            try:
                                parsed = parse_steps(st.session_state[text_key], guess)
                                save_steps(database, key, parsed)
                            except ValueError as error:
                                st.warning(str(error))
                            else:
                                log(f"Steps saved · {task['title']} · {len(parsed)} step(s)")
                                st.session_state.pop(text_key, None)
                                st.rerun()
                with tabs[-1]:
                    # Fix the title or category. For imported tasks, later imports of the same notice reuse the fix.
                    new_title = st.text_input("Title", value=task["title"], key=f"title-{key}", max_chars=160)
                    new_category = st.selectbox(
                        "Category", CATEGORIES, index=CATEGORIES.index(task["category"]), key=f"category-{key}",
                        format_func=CATEGORY_NAMES.get,
                    )
                    changed = new_title.strip() != task["title"] or new_category != task["category"]
                    if st.button("Save correction", key=f"correct-{key}", disabled=not changed or not new_title.strip()):
                        if correct_task(database, task, title=new_title, category=new_category):
                            log(f"Corrected · {task['title']} → {new_title.strip()} ({CATEGORY_NAMES[new_category]})")
                            st.rerun()
                        st.warning("The task changed; reopen the menu and try again.")
                    if task["source_subject"] != "Manual entry":
                        st.caption("Future imports of this notice will use your correction.")

with plan_tab:
    plan = latest_plan(database)
    if plan is None:
        st.caption("No study plan yet. Ask in chat: “I have two hours this weekend. Make a study plan.”")
    else:
        label, color = PLAN_STATUS.get(plan["status"], (plan["status"], "gray"))
        st.badge(label, color=color)
        st.html(f"<p class='ss-plan-head'>{short_day(plan['day'])} · from {plan['start']}</p>")
        st.caption(f"{plan['minutes']} min · Eastern time")
        with st.container(border=True):
            if not plan["blocks"]:
                st.caption("No study blocks.")
            for block in plan["blocks"]:
                when, what = st.columns([0.3, 0.7])
                when.html(f"<span class='ss-time'>{block['start']}–{block['end']}</span>")
                detail = f" · {safe(block['detail'])}" if block.get("detail") else ""
                estimate_note = f" · {safe(block['estimate'])}" if block.get("estimate") else ""
                what.markdown(f"{safe(block['title'])}{detail}  \n:gray[due {short_day(block['due'])}{estimate_note}]")
        for window in plan.get("protected", []):
            st.caption(f"🔒 {safe(window['label'])} {window['start']}–{window['end']} kept free")
        if plan["conflicts"]:
            st.caption("Not scheduled")
            for conflict in plan["conflicts"]:
                st.caption(f"{safe(conflict['title'])} · {conflict['reason'].lower()}")

        status = plan["status"]
        if status == "draft":
            st.caption("Earliest deadline first · steps and estimates from your tasks · protected time kept free.")
            if any(saved["day"] == plan["day"] for saved in confirmed_plans(database)):
                st.caption("Confirming replaces the saved plan for this date.")
            confirm, cancel = st.columns(2)
            if confirm.button("Confirm plan", type="primary", key=f"confirm-{plan['id']}", width="stretch"):
                log(f"Plan {resolve_plan(database, plan['id'], approve=True)}")
                st.rerun()
            if cancel.button("Cancel draft", key=f"cancel-{plan['id']}", width="stretch"):
                log(f"Plan {resolve_plan(database, plan['id'], approve=False)}")
                st.rerun()
        elif status == "stale":
            st.warning(f"These tasks changed after the draft was made: {', '.join(plan['changed_tasks'])}.")
            if st.button("Replan this session", type="primary", key=f"replan-{plan['id']}", width="stretch"):
                revised = replan_stale(database, plan["id"])
                log(f"Replan · {revised['status'].replace('_', ' ')}")
                if revised["status"] in ("draft", "plan_changed"):
                    st.rerun()
                st.info(describe_plan(revised, "Replan this session"))

    saved = confirmed_plans(database)
    if saved:
        with st.expander(f"Confirmed sessions ({len(saved)})"):
            for session in reversed(saved):
                st.markdown(f"**{short_day(session['day'])}**")
                for block in session["blocks"]:
                    detail = f" · {safe(block['detail'])}" if block.get("detail") else ""
                    st.markdown(f":gray[{block['start']}–{block['end']}] {safe(block['title'])}{detail}")

    # Study preferences: the planner applies these instead of asking.
    with st.expander("Study preferences"):
        with st.form("preferences"):
            left, right, third = st.columns(3)
            start_pref = left.text_input("Default start", value=preferences["default_start"], help="HH:MM, 24-hour.")
            daily_pref = right.number_input(
                "Daily max (min)", min_value=60, max_value=720, step=30, value=preferences["max_daily_minutes"]
            )
            task_pref = third.number_input(
                "Default task (min)", min_value=15, max_value=480, step=15, value=preferences["default_task_minutes"],
                help="Used until the planner has learned from at least two finished tasks.",
            )
            st.caption("Protected times · the planner never schedules study here (meals, class, sleep, work).")
            protected = st.data_editor(
                pd.DataFrame(preferences["protected"], columns=["label", "start", "end", "days"]),
                num_rows="dynamic", key="protected-editor", width="stretch",
                column_config={
                    "label": st.column_config.TextColumn("Label", max_chars=40),
                    "start": st.column_config.TextColumn("Start", help="HH:MM"),
                    "end": st.column_config.TextColumn("End", help="HH:MM"),
                    "days": st.column_config.SelectboxColumn("Days", options=list(PROTECTED_DAYS), default="every day"),
                },
                column_order=["label", "start", "end", "days"],
            )
            if st.form_submit_button("Save preferences", type="primary"):
                rows = [
                    {field: (str(value).strip() if pd.notna(value) else "") for field, value in row.items()}
                    for row in protected.to_dict("records")
                ]
                rows = [row for row in rows if any(row[field] for field in ("label", "start", "end"))]
                problems = save_preferences(database, {
                    "default_start": start_pref.strip(), "max_daily_minutes": int(daily_pref),
                    "default_task_minutes": int(task_pref), "protected": rows,
                })
                if problems:
                    for problem in problems:
                        st.warning(problem)
                else:
                    log(f"Preferences saved · {len(rows)} protected time(s)")
                    st.rerun()

with activity_tab:
    if not activity:
        st.caption("Imports, tool calls, checks, and plan decisions appear here.")
    with st.container(height=420 if len(activity) > 10 else "content", border=False):
        for stamp, text in activity:
            st.markdown(f":gray[{stamp}]  {safe(text)}")
    trace = st.session_state.get("latest_tool_trace", [])
    if trace:
        with st.expander("Latest tool trace"):
            st.code("\n".join(f"{tool} · {status}" for tool, status in trace), language=None)
