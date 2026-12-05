"""Layer 5 · UI: chat, saved tasks, the study plan, and agent activity.

Started through app.py at the repository root. Imports go through
secretary.pipeline; chat goes through the agent layer; the task and plan panels
read and update the storage layer directly.
"""

import os
import re
from datetime import date, datetime
from pathlib import Path

import streamlit as st
from pydantic_ai.exceptions import AgentRunError, ModelHTTPError

from secretary.agent.planner import describe_plan, replan_stale
from secretary.agent.secretary_agent import answer_question
from secretary.config import DEFAULT_DATABASE, DEMO_DATE
from secretary.pipeline import import_course_schedule, import_gmail, import_sample_inbox
from secretary.sources.gmail import client_config, revoke, sign_in
from secretary.storage.task_store import (
    confirmed_plans,
    latest_plan,
    list_tasks,
    resolve_plan,
    set_task_completion,
    update_task_due,
)

st.set_page_config(page_title="Student Secretary", page_icon=":material/event_note:", layout="wide")
st.html(
    """
    <style>
      .block-container { max-width: 1240px; padding-top: 2.4rem; padding-bottom: 1.5rem; }
      .ss-title { font-size: 1.5rem; font-weight: 650; letter-spacing: -0.015em; margin: 0; }
      .ss-sub { color: #6B7280; font-size: 0.9rem; margin-top: 0.1rem; }
      .ss-empty { color: #6B7280; font-size: 0.92rem; line-height: 1.6; }
      .ss-empty b { color: #1F2328; font-weight: 600; }
      .ss-time { font-variant-numeric: tabular-nums; color: #6B7280; font-size: 0.88rem; }
      [data-testid="stChatMessage"] { background: transparent; padding: 0.4rem 0.25rem; }
      [data-testid="stCaptionContainer"] { color: #6B7280; }
      .st-key-task-list [data-testid="stHorizontalBlock"] { padding: 0.3rem 0 0.6rem; border-bottom: 1px solid #F0F1F3; }
      .st-key-task-list [data-testid="stMarkdownContainer"] p { margin-bottom: 0; line-height: 1.45; }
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
    if task["source_url"]:
        return "Course schedule"
    if task["source_id"].startswith("gmail:"):
        return "Gmail"
    return "Email"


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


def sign_out_gmail() -> None:
    credentials = st.session_state.get("gmail_credentials")
    revoked = credentials is not None and revoke(credentials)
    log(f"Gmail · signed out{' · access revoked' if revoked else ''}")
    forget_gmail()


def run_gmail_import() -> None:
    try:
        with st.spinner("Reading course emails from Gmail…"):
            count, scanned = import_gmail(st.session_state["gmail_credentials"], database)
        log(f"Gmail import · {scanned} email(s) read · {count} new task(s)")
        st.toast(f"Imported {count} new task(s) from {scanned} Gmail message(s).", icon=":material/check:")
    except Exception as error:  # UI boundary: keep saved tasks usable whatever Google returns.
        log(f"Gmail import failed · {type(error).__name__} · saved tasks are still available")
        st.toast("Gmail could not be read. Sign in again and retry.", icon=":material/error:")


def queue_suggestion() -> None:
    st.session_state["queued"] = st.session_state.get("suggestion")
    st.session_state["suggestion"] = None


def toggle_task(task: dict) -> None:
    done = st.session_state[f"done-{task['source_id']}"]
    set_task_completion(database, task["source_id"], done)
    log(f"{'Marked complete' if done else 'Reopened'} · {task['title']}")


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
        steps.append(f"propose_plan · {status.replace('_', ' ')}")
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
head, actions = st.columns([3, 2], vertical_alignment="bottom")
head.html(
    "<p class='ss-title'>Student Secretary</p>"
    f"<p class='ss-sub'>Course deadlines, tasks, and study plans · Demo date {DEMO_DATE:%a, %b} {DEMO_DATE.day}, {DEMO_DATE.year}</p>"
)
with actions.container(horizontal=True, horizontal_alignment="right"):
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
    if st.button("Load sample emails", icon=":material/mail:"):
        count = import_sample_inbox(database)
        log(f"Sample inbox · {count} new task(s)")
        st.toast(f"Loaded {count} new task(s) from sample emails.", icon=":material/check:")

# Gmail account: every student signs in with their own Google account (read-only).
with st.container(border=True):
    status, buttons = st.columns([3, 2], vertical_alignment="center")
    account = gmail_account()
    if account is None:
        status.markdown(
            ":material/mail: **Gmail** · Not signed in. Sign in to import deadlines from your course emails. "
            ":gray[Read-only: the app can read mail, never send or delete it.]"
        )
        with buttons.container(horizontal=True, horizontal_alignment="right"):
            if st.button("Sign in with Google", icon=":material/login:", type="primary"):
                sign_in_gmail()
                st.rerun()
    else:
        status.markdown(f":material/mark_email_read: **Gmail** · Signed in as **{safe(account)}** :gray[· read-only]")
        with buttons.container(horizontal=True, horizontal_alignment="right"):
            if st.button(
                "Import from Gmail", icon=":material/inbox:", type="primary",
                help="Imports inbox emails whose subject contains “Student Secretary Test”.",
            ):
                run_gmail_import()
            if st.button("Sign out", icon=":material/logout:"):
                sign_out_gmail()
                st.rerun()
    if st.session_state.get("gmail_setup_missing"):
        st.warning(
            "Gmail sign-in is not set up on this computer yet. Save the app's Google OAuth client "
            "(Desktop app type) as `.local/gmail_client.json`, or set `STUDENT_SECRETARY_GMAIL_CLIENT` "
            "to its path, then click Sign in with Google again. See the README section “Gmail sign-in”.",
            icon=":material/key:",
        )

st.write("")
chat_col, side_col = st.columns([1.25, 1], gap="large")

# Chat
with chat_col:
    history = st.container(height=560, border=True)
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
                "<div class='ss-empty'>"
                "<p><b>Keep every course deadline in one place.</b></p>"
                "<p>1. Sign in with Gmail and import, or import the course schedule or sample emails (top).<br>"
                "2. Ask what is due, or add a task with its due date.<br>"
                "3. Ask for a study plan, then confirm it in the <b>Plan</b> tab.</p>"
                "<p>Every answer comes from your saved tasks. Plans are saved only after you confirm them.</p>"
                "</div>"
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
with side_col:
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
    with st.container(height=440, border=False, key="task-list"):
        for task in tasks:
            key = task["source_id"]
            check, body, menu = st.columns([0.08, 0.8, 0.12], vertical_alignment="center")
            check.checkbox(
                "Complete", value=bool(task["completed"]), key=f"done-{key}",
                on_change=toggle_task, args=(task,), label_visibility="collapsed",
            )
            title = safe(task["title"])
            if task["completed"]:
                title, status = f":gray[~~{title}~~]", ":green-badge[Done]"
            elif not task["due"]:
                status = ":orange-badge[Needs date]"
            elif task["due"] < DEMO_DATE.isoformat():
                status = ":red-badge[Overdue]"
            else:
                status = ""
            due = short_day(task["due"]) if task["due"] else "No due date"
            body.markdown(f"{title} {status}  \n:gray[{due} · {source_label(task)}]")
            with menu.popover("", icon=":material/more_horiz:", type="tertiary"):
                st.caption(task["excerpt"])
                if task["source_url"]:
                    st.link_button("Open source", task["source_url"], icon=":material/open_in_new:")
                new_due = st.date_input("Due date", value=task["due"], key=f"due-{key}")
                if st.button("Save date", key=f"save-{key}", type="primary", disabled=new_due is None):
                    if update_task_due(database, task, new_due):
                        log(f"Deadline updated · {task['title']} · {new_due}")
                        st.rerun()
                    st.warning("The task changed or would duplicate an existing task.")

with plan_tab:
    plan = latest_plan(database)
    if plan is None:
        st.caption("No study plan yet. Ask in chat: “I have two hours this weekend. Make a study plan.”")
    else:
        label, color = PLAN_STATUS.get(plan["status"], (plan["status"], "gray"))
        st.badge(label, color=color)
        st.markdown(f"**{short_day(plan['day'])}** · starts {plan['start']} · {plan['minutes']} min · Eastern time")
        with st.container(border=True):
            if not plan["blocks"]:
                st.caption("No study blocks.")
            for block in plan["blocks"]:
                when, what = st.columns([0.3, 0.7])
                when.html(f"<span class='ss-time'>{block['start']}–{block['end']}</span>")
                what.markdown(f"{safe(block['title'])}  \n:gray[due {short_day(block['due'])}]")
        if plan["conflicts"]:
            st.caption("Not scheduled")
            for conflict in plan["conflicts"]:
                st.caption(f"{safe(conflict['title'])} · {conflict['reason'].lower()}")

        status = plan["status"]
        if status == "draft":
            st.caption("Earliest deadline first · one hour per task.")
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
                    st.markdown(f":gray[{block['start']}–{block['end']}] {safe(block['title'])}")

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
