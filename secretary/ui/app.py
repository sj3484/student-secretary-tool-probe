"""Layer 5 · UI: a chat panel and a dashboard (proposal section 4).

Started through app.py at the repository root. A sync (Gmail or the sample inbox) and every chat
message go through the agent workflow in secretary.agent. The dashboard shows tasks with their estimates,
daily / weekly / monthly views, the study plan with Approve and Reject, and an activity panel that
logs each tool call and anything waiting for the student.
"""

import html
import os
import re
import time
from datetime import date, datetime, timedelta
from email.utils import parseaddr
from pathlib import Path

import pandas as pd
import streamlit as st

from secretary.agent.planner import days_label, describe_plan, estimate, overlap_notice, plan_conflicts, replan_stale
from secretary.agent.secretary_agent import record, run_turn, sync_gmail, sync_mailbox
from secretary.agent.tools import Mailbox
from secretary.config import DEFAULT_DATABASE, current_date, MAX_CHAT_CHARS
from secretary.models import model_label
from secretary.pipeline import MAX_BACKFILL_DAYS, check_window
from secretary.processing.courses import clean_course, course_key, course_number, display_title, missing_details, task_course
from secretary.processing.dates import day_name, month_name, short_date
from secretary.processing.email_parser import gmail_link, link_problem
from secretary.sources.gmail import client_config, gmail_query, revoke, sign_in
from secretary.storage.task_store import (
    CATEGORIES,
    PROTECTED_DAYS,
    confirmed_plans,
    normalize_task_reviews,
    correct_task,
    set_task_course,
    delete_task,
    forget_sender_answer,
    last_gmail_check,
    get_plan,
    latest_plan,
    plan_overlaps,
    list_tasks,
    load_preferences,
    load_sender_answers,
    log_activity,
    recent_activity,
    record_seen,
    resolve_duplicate,
    resolve_plan,
    set_gmail_check,
    save_preferences,
    set_task_completion,
    set_task_minutes,
    update_task_due,
)

st.set_page_config(page_title="Student Secretary", page_icon=":material/event_note:", layout="wide")
st.html(
    """
    <style>
      :root { --ss-ink: #0F172A; --ss-muted: #64748B; --ss-soft: #475569; --ss-line: #E6E8EC; --ss-line-2: #EEF0F3;
        --ss-brand: #4F46E5; --ss-brand-soft: #EEF0FF; --ss-card: #FFFFFF; }
      .block-container { max-width: 1240px; padding-top: 1.6rem; padding-bottom: 2.5rem; }
      [data-testid="stCaptionContainer"] { color: var(--ss-muted); }

      /* Cards: white panels with a hairline border, no heavy shadow. */
      [class*="st-key-card-"] {
        background: var(--ss-card); border: 1px solid var(--ss-line); border-radius: 16px;
        padding: 1.15rem 1.25rem; box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04);
      }
      .ss-card-title { font-size: 0.72rem; font-weight: 650; letter-spacing: 0.08em; text-transform: uppercase;
        color: var(--ss-muted); margin: 0 0 0.2rem; }

      /* Header */
      .ss-hero { display: flex; align-items: center; gap: 0.85rem; }
      .ss-logo { width: 42px; height: 42px; border-radius: 12px; display: grid; place-items: center;
        background: var(--ss-brand); box-shadow: 0 4px 12px rgba(79, 70, 229, 0.25); }
      .ss-logo::after { content: ""; width: 22px; height: 22px; background: no-repeat center / contain
        url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='white' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'%3E%3Crect x='3' y='4' width='18' height='18' rx='3'/%3E%3Cpath d='M16 2v4M8 2v4M3 10h18M8 15l2.5 2.5L16 13'/%3E%3C/svg%3E"); }
      .ss-title { font-size: 1.45rem; font-weight: 700; letter-spacing: -0.025em; margin: 0; line-height: 1.15; color: var(--ss-ink); }
      .ss-sub { color: var(--ss-muted); font-size: 0.9rem; margin: 0.2rem 0 0; }
      .ss-today { display: inline-flex; align-items: center; gap: 0.45rem; padding: 0.4rem 0.8rem;
        border-radius: 999px; background: var(--ss-card); border: 1px solid var(--ss-line); color: var(--ss-soft);
        font-size: 0.85rem; font-weight: 500; }
      .ss-dot { width: 7px; height: 7px; border-radius: 50%; background: #10B981; display: inline-block;
        box-shadow: 0 0 0 3px rgba(16, 185, 129, 0.15); }

      /* Stats: one quiet row, the colour only in a small dot. */
      .ss-stats { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 0.75rem; }
      .ss-stat { background: var(--ss-card); border: 1px solid var(--ss-line); border-radius: 14px; padding: 0.85rem 1rem;
        box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04); display: flex; flex-direction: column-reverse; gap: 0.15rem; }
      .ss-stat-value { font-size: 1.65rem; font-weight: 700; letter-spacing: -0.03em; line-height: 1.1;
        font-variant-numeric: tabular-nums; color: var(--ss-ink); }
      .ss-stat-label { display: flex; align-items: center; gap: 0.45rem; color: var(--ss-muted); font-weight: 500; font-size: 0.82rem; }
      .ss-stat-label::before { content: ""; width: 8px; height: 8px; border-radius: 50%; background: var(--accent); }

      /* Reminders */
      .ss-remind, .ss-remind-urgent { display: flex; gap: 0.75rem; align-items: flex-start; padding: 0.7rem 1rem;
        border-radius: 14px; font-size: 0.88rem; line-height: 1.6; }
      .ss-remind { background: #FEF2F2; border: 1px solid #FBD5D5; color: #7F1D1D; }
      .ss-remind-urgent { background: #FFFBEB; border: 1px solid #FCE7B2; color: #713F12; }
      .ss-remind b, .ss-remind-urgent b { font-weight: 650; }
      .ss-bell { flex: none; width: 22px; height: 22px; margin-top: 0.05rem; border-radius: 7px; font-size: 0;
        background: currentColor no-repeat center / 14px; opacity: 0.85;
        -webkit-mask: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='2.2' stroke-linecap='round' stroke-linejoin='round'%3E%3Ccircle cx='12' cy='13' r='8'/%3E%3Cpath d='M12 9v4l2 2M5 3 2 6M22 6l-3-3'/%3E%3C/svg%3E") no-repeat center / 16px;
                mask: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='2.2' stroke-linecap='round' stroke-linejoin='round'%3E%3Ccircle cx='12' cy='13' r='8'/%3E%3Cpath d='M12 9v4l2 2M5 3 2 6M22 6l-3-3'/%3E%3C/svg%3E") no-repeat center / 16px; }

      /* Source tiles: part of the card, not a second card inside it. */
      [class*="st-key-tile-"] { background: transparent; border: 0; padding: 0.15rem 0 0; }
      .ss-tile-head { display: flex; align-items: center; gap: 0.6rem; font-weight: 650; color: var(--ss-ink); font-size: 1rem; }
      .ss-tile-icon { width: 30px; height: 30px; border-radius: 9px; display: grid; place-items: center; font-size: 0.95rem;
        background: #FEF2F2 !important; }
      .ss-tile-text { color: var(--ss-muted); font-size: 0.86rem; margin: 0.35rem 0 0.1rem; line-height: 1.5; max-width: 760px; }
      .ss-mail::after { content: ""; width: 16px; height: 16px; background: #DC2626;
        -webkit-mask: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'%3E%3Crect x='3' y='5' width='18' height='14' rx='2'/%3E%3Cpath d='m3 7 9 6 9-6'/%3E%3C/svg%3E") no-repeat center / contain;
                mask: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'%3E%3Crect x='3' y='5' width='18' height='14' rx='2'/%3E%3Cpath d='m3 7 9 6 9-6'/%3E%3C/svg%3E") no-repeat center / contain; }
      .ss-avatar { width: 32px; height: 32px; border-radius: 50%; display: grid; place-items: center; color: #fff;
        font-weight: 700; font-size: 0.85rem; background: #10B981; }
      .ss-saved { display: inline-flex; align-items: center; gap: 0.35rem; margin: 0.35rem 0 0; padding: 0.15rem 0.6rem;
        border-radius: 999px; background: #ECFDF5; color: #047857; font-size: 0.78rem; font-weight: 600; }

      /* Chat */
      [data-testid="stChatMessage"] { background: transparent; padding: 0.4rem 0.2rem; gap: 0.75rem; }
      /* The student's messages (the only ones without a tool caption) sit in a light bubble. */
      [data-testid="stChatMessage"]:not(:has([data-testid="stCaptionContainer"])) { background: #F4F5F8;
        border-radius: 12px; padding: 0.55rem 0.7rem; margin: 0.35rem 0; }
      [data-testid="stChatMessage"] [data-testid="stMarkdownContainer"] li { margin-bottom: 0.1rem; }
      [data-testid="stChatInput"] { border-radius: 14px; }
      .ss-empty { color: var(--ss-soft); font-size: 0.92rem; line-height: 1.6; padding: 0.3rem 0.1rem; }
      .ss-empty h4 { color: var(--ss-ink); font-size: 1.1rem; font-weight: 650; letter-spacing: -0.01em; margin: 0 0 0.7rem; padding: 0; }
      .ss-step { display: flex; gap: 0.75rem; align-items: flex-start; margin: 0.6rem 0; }
      .ss-step-n { flex: none; width: 24px; height: 24px; border-radius: 8px; background: var(--ss-brand-soft); color: var(--ss-brand);
        display: grid; place-items: center; font-size: 0.78rem; font-weight: 700; margin-top: 0.05rem; }
      .ss-step b { color: var(--ss-ink); font-weight: 600; }
      .ss-note { margin-top: 1rem; padding: 0.65rem 0.85rem; border-radius: 10px; background: #F8FAFC;
        border: 1px dashed #D9DEE5; font-size: 0.84rem; color: var(--ss-muted); }

      /* Task rows */
      .st-key-task-list [data-testid="stHorizontalBlock"] { padding: 0.55rem 0.25rem; border-bottom: 1px solid var(--ss-line-2);
        border-radius: 8px; transition: background 0.12s ease; }
      .st-key-task-list [data-testid="stHorizontalBlock"]:hover { background: #F8FAFC; }
      .st-key-task-list [data-testid="stMarkdownContainer"] p { margin-bottom: 0; line-height: 1.45; }
      .ss-chip { width: 44px; border-radius: 10px; text-align: center; padding: 0.25rem 0 0.3rem;
        background: var(--bg); color: var(--fg); line-height: 1.05; }
      .ss-chip-m { font-size: 0.62rem; font-weight: 700; letter-spacing: 0.08em; text-transform: uppercase; }
      .ss-chip-d { font-size: 1.1rem; font-weight: 700; font-variant-numeric: tabular-nums; }
      .ss-section { display: flex; align-items: center; gap: 0.5rem; margin: 1rem 0 0.2rem; font-size: 0.72rem;
        font-weight: 700; letter-spacing: 0.08em; text-transform: uppercase; color: var(--c); }
      .ss-section::before { content: ""; width: 7px; height: 7px; border-radius: 50%; background: var(--c); }
      .ss-count { background: #F1F3F6; color: var(--ss-soft); border-radius: 999px; padding: 0.05rem 0.5rem;
        font-size: 0.7rem; letter-spacing: 0; }

      /* Tabs */
      [data-testid="stTabs"] button[role="tab"] p { font-weight: 550; }

      /* Plan */
      .ss-time { font-variant-numeric: tabular-nums; color: var(--ss-brand); font-weight: 600; font-size: 0.86rem; }
      .ss-plan-head { font-size: 1.05rem; font-weight: 650; color: var(--ss-ink); margin: 0.4rem 0 0.1rem; }
      .ss-day-head { font-size: 0.74rem; font-weight: 700; color: var(--ss-muted); margin: 0.7rem 0 0.15rem;
        text-transform: uppercase; letter-spacing: 0.08em; }

      /* Approval bar under the chat */
      .st-key-approval { background: var(--ss-brand-soft); border: 1px solid #D4D7FB; border-radius: 12px; padding: 0.75rem 0.9rem; }

      /* Calendar views */
      .ss-week { display: grid; grid-template-columns: repeat(7, minmax(0, 1fr)); gap: 0.35rem; }
      .ss-month { display: grid; grid-template-columns: repeat(7, minmax(0, 1fr)); gap: 0.25rem; }
      .ss-cal-dow { font-size: 0.68rem; font-weight: 700; color: var(--ss-muted); text-transform: uppercase;
        letter-spacing: 0.06em; text-align: center; }
      .ss-cal-day { background: #FAFBFC; border: 1px solid var(--ss-line-2); border-radius: 10px; padding: 0.3rem 0.35rem;
        min-height: 5.2rem; font-size: 0.72rem; line-height: 1.3; overflow: hidden; }
      .ss-month .ss-cal-day { min-height: 3.6rem; }
      .ss-cal-day.today { border: 1.5px solid var(--ss-brand); background: #FFFFFF; box-shadow: 0 0 0 3px var(--ss-brand-soft); }
      .ss-cal-day.out { opacity: 0.4; }
      .ss-cal-n { font-weight: 650; color: var(--ss-ink); font-size: 0.76rem; }
      .ss-cal-due { display: block; margin-top: 0.15rem; padding: 0.05rem 0.3rem; border-radius: 5px;
        background: #FEE2E2; color: #991B1B; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
      .ss-cal-due.done { background: #D1FAE5; color: #065F46; text-decoration: line-through; }
      .ss-cal-block { display: block; margin-top: 0.15rem; padding: 0.05rem 0.3rem; border-radius: 5px;
        background: #E0E7FF; color: #3730A3; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }

      /* Activity */
      .ss-act { font-size: 0.83rem; line-height: 1.5; padding: 0.35rem 0; border-bottom: 1px solid var(--ss-line-2); color: var(--ss-soft); }
      .ss-act code { background: var(--ss-brand-soft); color: #3730A3; padding: 0 0.3rem; border-radius: 5px; font-size: 0.78rem; }
      .ss-act-turn { font-weight: 650; color: var(--ss-ink); padding-top: 0.65rem; }
      .ss-act-wait { color: #B45309; font-weight: 600; }
    </style>
    """
)

database = Path(os.environ.get("STUDENT_SECRETARY_DB", DEFAULT_DATABASE))
messages = st.session_state.setdefault("messages", [])
PERIODS = {"All": "all", "Today": "today", "This week": "this_week", "This month": "this_month"}
SUGGESTIONS = [
    "List my assignments and due dates",
    "What is due this week?",
    "Plan 2 hours a day this week",
    "Add COMS 4995 quiz due 2026-12-11",
    "Check my email for new deadlines",
]
CATEGORY_BADGES = {
    "payment": ":violet-badge[Payment]",
    "appointment": ":blue-badge[Appointment]",
    "deadline": ":gray-badge[Admin deadline]",
}
CATEGORY_NAMES = {"assignment": "Assignment", "payment": "Payment", "appointment": "Appointment", "deadline": "Admin deadline"}
AVATARS = {"user": ":material/person:", "assistant": ":material/event_note:"}
PLAN_STATUS = {
    "draft": ("Draft · waiting for your approval", "blue"),
    "stale": ("Stale · tasks changed", "orange"),
    "confirmed": ("Confirmed", "green"),
    "canceled": ("Rejected", "gray"),
    "superseded": ("Replaced by a newer plan", "gray"),
}


TOOL_NAMES = {"list_gmail_messages", "extract_action_items", "upsert_task", "retrieve_context", "build_plan"}


def decision_buttons(plan: dict, prefix: str, *, show_notice: bool = True) -> None:
    """Approve or reject a draft. When it shares days with a confirmed plan, say so first and make the
    choice explicit: replace those days, or keep the confirmed plan."""
    overlaps = plan_overlaps(database, plan)
    if overlaps:
        shared = sorted({day for o in overlaps for day in o["days"]})
        verb = "Clear" if plan.get("cleared") and not plan["blocks"] else "Replace"
        if show_notice:
            done = "cleared" if verb == "Clear" else "replaced"
            st.info(f"Existing sessions on {days_label(shared)} will be {done} only if you approve.")
            with st.expander("Replacement details"):
                st.caption(overlap_notice(overlaps))
        yes = f"{verb} {days_label(shared)}" if len(shared) <= 2 else f"{verb} {len(shared)} days"
        no = "Keep current schedule"
    else:
        yes, no = "Approve plan", "Reject"
    approve, reject = st.columns(2)
    approve.button(yes, type="primary", key=f"{prefix}approve-{plan['id']}", width="stretch",
                   on_click=decide_plan, args=(plan["id"], True))
    reject.button(no, key=f"{prefix}reject-{plan['id']}", width="stretch",
                  on_click=decide_plan, args=(plan["id"], False))


def log(text: str, kind: str = "app") -> None:
    """Add one line to the activity panel (stored in SQLite with the agent's tool calls)."""
    log_activity(database, [(kind, text)])


def safe(text: str) -> str:
    """Show stored titles as plain text in Markdown."""
    return re.sub(r"([\\`*_{}\[\]<>()#+\-.!|~:$])", r"\\\1", text)


def chat_reply(text: str) -> None:
    """Keep old verbose replies from filling the chat after upgrading the app."""
    if len(text) <= 700:
        st.markdown(text)
        return
    preview = text[:320].rsplit(" ", 1)[0].rstrip(" ,;:")
    st.markdown(preview + "…")
    with st.expander("Full response"):
        st.markdown(text)


def short_day(value: str) -> str:
    day = date.fromisoformat(value)
    return short_date(day)


def date_field(label: str, value: date | None, key: str, *, earliest: date | None = None,
               latest: date | None = None) -> date | None:
    """A YYYY-MM-DD text box. st.date_input's calendar follows the browser's language; this stays English."""
    text = st.text_input(label, value=value.isoformat() if value else "", key=key, placeholder="YYYY-MM-DD")
    try:
        chosen = date.fromisoformat(text.strip())
    except ValueError:
        if text.strip():
            st.caption(":red[Enter a date as YYYY-MM-DD, for example 2026-12-11.]")
        return None
    if (earliest and chosen < earliest) or (latest and chosen > latest):
        st.caption(f":red[Choose a date from {earliest or 'any day'} to {latest or 'any day'}.]")
        return None
    return chosen


def source_label(task: dict) -> str:
    if task["source_subject"] == "Manual entry":
        return "Added in chat"
    if task["source_id"].startswith("gmail:"):
        return "Gmail"
    if task["source_id"].startswith("sample-"):
        return "Sample email"
    return "Earlier import"  # e.g. a course-schedule row saved before that source was removed


def relative_due(value: str) -> str:
    """How far the deadline is from today, in words."""
    days = (date.fromisoformat(value) - current_date()).days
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
    if missing_details(task):
        return "Needs details"  # on its own tab, not in the task list
    if task["due"] < current_date().isoformat():
        return "Overdue"
    if task["due"] <= (current_date() + timedelta(days=7)).isoformat():
        return "Next 7 days"
    return "Later"


# Section order and colors in the task list.
SECTIONS = {
    "Overdue": "#E03131",
    "Next 7 days": "#3B5BDB",
    "Later": "#5C7CFA",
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
    st.session_state.pop("gmail_auto_checked", None)
    st.session_state.pop("gmail_continue_from", None)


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
    start_gmail_check(email, automatic=True)  # Every sign-in checks the last seven days.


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


def start_gmail_check(account: str, *, automatic: bool = False) -> None:
    """Sign-in always reads seven days; a manual sync continues an unfinished selected range."""
    # Set before I/O so a failed sync does not retry on every Streamlit widget rerun.
    st.session_state["gmail_auto_checked"] = account
    after = check_window(int(time.time()))
    if not automatic:
        after = st.session_state.get("gmail_continue_from", after)
    run_gmail_check(account, after)


def run_gmail_check(account: str, after: int) -> None:
    """Run the fixed Gmail sync workflow and display the result."""
    try:
        with st.spinner("Syncing Gmail: listing new course emails, extracting tasks, saving…"):
            turn = sync_gmail(st.session_state["gmail_credentials"], database, account, after=after, now=int(time.time()))
    except Exception as error:  # UI boundary: keep saved tasks usable whatever Google returns.
        st.session_state["gmail_continue_from"] = after
        log(f"Gmail sync failed · {type(error).__name__} · saved tasks are still available", "error")
        st.toast("Gmail could not be read. Sign in again and retry.", icon=":material/error:")
        return
    if turn.report["more"]:
        st.session_state["gmail_continue_from"] = after
    else:
        st.session_state.pop("gmail_continue_from", None)
    after_sync(turn, "Sync · Gmail")


def run_sample_sync() -> None:
    with st.spinner("Syncing the sample inbox: listing emails, extracting tasks, saving…"):
        turn = sync_mailbox(database, Mailbox("sample"))
    after_sync(turn, "Sync · sample inbox")


def after_sync(turn, heading: str) -> None:
    """Show what a sync did: the per-email report, the activity log, and any plan revision to approve."""
    st.session_state["gmail_report" if heading.endswith("Gmail") else "sample_report"] = turn.report
    record(database, turn, heading + (" · agent" if turn.model_requests else " · app"))
    if (turn.plan and turn.plan.get("status") == "draft") or (turn.workflow and turn.workflow.conflicts):
        messages.append(("assistant", turn.text, "Sync → " + " → ".join(dict.fromkeys(e["tool"] for e in turn.events))))
        if turn.plan and turn.plan.get("status") == "draft":
            st.session_state["panel"] = "Plan"
    summary = gmail_summary(turn.report)
    st.toast(summary, icon=":material/inbox:" if turn.report["messages"] else ":material/check:")


def gmail_summary(report: dict) -> str:
    count = len(report["messages"])
    if not count:
        return "No new emails"
    fresh = "" if report.get("mailbox") == "sample inbox" else "new "
    parts = [f"{count} {fresh}email{'s' if count != 1 else ''}"]
    if report["added"]:
        parts.append(f"{report['added']} task{'s' if report['added'] != 1 else ''} added")
    if report["updated"]:
        parts.append(f"{report['updated']} date{'s' if report['updated'] != 1 else ''} updated")
    if report["no_deadline"]:
        parts.append(f"{report['no_deadline']} with no deadline found")
    if report.get("personal"):
        parts.append(f"{report['personal']} not school mail")
    return " · ".join(parts)


def extractor_label(extractor: str) -> str:
    if extractor == "model":
        return f"extract_action_items used {model_label()} · every task checked against the email text"
    if extractor == "rules":
        return "extract_action_items used the rule-based parser"
    return f"extract_action_items · {extractor}"


def show_report(report: dict | None, account: str | None) -> None:
    """One line per email the last sync read: what extract_action_items and upsert_task did with it."""
    if not report:
        return
    screen_failed = (report.get("screener") or "").startswith("rules (model failed")
    with st.expander(f"Last sync · {gmail_summary(report)}", expanded=bool(report["no_deadline"]) or screen_failed):
        if screen_failed:
            st.warning("The model was unavailable, so rules sorted school mail from personal mail this time. "
                       "They may have missed a school email: check the ones marked Not school mail.")
        if not report["messages"]:
            st.caption("No unprocessed emails were found in the selected range.")
        else:
            st.caption(extractor_label(report.get("extractor", "rules")))
            if report.get("screener"):
                who = model_label() if report["screener"] == "model" else report["screener"].replace("rules", "the rules", 1)
                st.caption(f"School mail picked out by {who} from the sender, subject, and opening lines")
        for item in report["messages"]:
            titles = f" · {safe(', '.join(item['tasks']))}" if item["tasks"] else ""
            link = f" · [open]({gmail_link(item['id'], account)})" if account else ""
            st.markdown(f"✉ {safe(item['subject'] or '(no subject)')}  \n{RESULT_TEXT[item['result']]}{titles}{link}")
            for reason in item.get("rejected", []):
                st.caption(f"Not saved: {reason}")
            if item.get("retry"):
                st.caption("The model was unavailable, so the rules read this email. The next sync reads it again.")
        if report["more"]:
            st.warning("More emails matched than one sync reads. Sync again to continue.")


RESULT_TEXT = {
    "added": ":green[New task]",
    "updated": ":blue[Date updated]",
    "flagged": ":orange[Saved task flagged · see its note in the task's menu]",
    "known": ":gray[Already saved]",
    "no_deadline": ":orange[No deadline found · check it yourself]",
    "personal": ":gray[Not school mail · not read further]",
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


def settle_duplicate(task: dict, same: bool) -> None:
    """The student's answer to a "Possible duplicate"; remembered for the two senders."""
    result = resolve_duplicate(database, task, same=same)
    if result["status"] == "changed":
        st.toast("The task changed; reopen the menu and try again.", icon=":material/refresh:")
        return
    remembered = " Later emails from these two senders will follow this answer." if result["remembered"] else ""
    if result["status"] == "merged":
        log(f"Merged duplicate · {result['title']} · due {result['due']}")
        st.toast(f"Merged into “{result['title']}”, due {result['due']}.{remembered}", icon=":material/merge:")
    else:
        log(f"Kept as a separate task · {result['title']}")
        st.toast(f"Kept “{result['title']}” as its own task.{remembered}", icon=":material/call_split:")


def toggle_task(task: dict) -> None:
    done = st.session_state[f"done-{task['source_id']}"]
    set_task_completion(database, task["source_id"], done)
    log(f"{'Marked complete' if done else 'Reopened'} · {task['title']}")
    if done and task["actual_minutes"] is None and task["category"] == "assignment":
        st.toast("Add how long it took in the task's menu, so future estimates learn from it.", icon=":material/timer:")


def chat_mailbox(session) -> Mailbox | None:
    """The mailbox a chat turn may sync: the signed-in Gmail account, else none."""
    account = st.session_state.get("gmail_account")
    if session is None or account is None:
        return None
    after = st.session_state.get("gmail_continue_from", check_window(int(time.time())))
    return Mailbox("gmail", session, account, after)


def run_chat(question: str) -> tuple[str, str]:
    """Send one message through the agent workflow and return the reply and the tools it used."""
    credentials = st.session_state.get("gmail_credentials")
    session = None
    if credentials is not None and credentials.valid:
        from google.auth.transport.requests import AuthorizedSession

        session = AuthorizedSession(credentials)
    try:
        turn = run_turn(
            question,
            database,
            mailbox=chat_mailbox(session),
            pending_title=st.session_state.get("pending_title"),
            pending_queue=st.session_state.get("pending_queue"),
            pending_course=st.session_state.get("pending_course"),
            pending_plan=st.session_state.get("pending_plan", False),
            pending_horizon=st.session_state.get("pending_plan_horizon"),
            pending_start=st.session_state.get("pending_plan_start"),
        )
    finally:
        if session is not None:
            session.close()
    if turn.report is not None and turn.workflow.mailbox is not None:
        account, now = turn.workflow.mailbox.account, int(time.time())
        record_seen(database, account, turn.report["messages"], now)
        if not turn.report["more"]:
            set_gmail_check(database, account, now)
            st.session_state.pop("gmail_continue_from", None)
        else:
            st.session_state["gmail_continue_from"] = turn.workflow.mailbox.after
        st.session_state["gmail_report"] = turn.report
    record(database, turn, f"Chat · {question[:80]}")
    # The turn ends with a question (keep it pending) or a draft (show it), or neither.
    clarify = turn.clarify or {}
    if clarify.get("kind") == "due_date":
        st.session_state["pending_title"] = clarify["title"]
        st.session_state["pending_queue"] = clarify.get("queue", [])
    else:
        st.session_state.pop("pending_title", None)
        st.session_state.pop("pending_queue", None)
    st.session_state["pending_course"] = clarify if clarify.get("kind") == "course" else None
    st.session_state["pending_plan"] = clarify.get("kind") == "availability"
    st.session_state["pending_plan_horizon"] = clarify.get("horizon")
    st.session_state["pending_plan_start"] = clarify.get("start_time")
    if turn.plan and turn.plan.get("status") == "draft":
        st.session_state["panel"] = "Plan"
    tools = list(dict.fromkeys(event["tool"] for event in turn.events))
    meta = " → ".join(tools) if tools else "No tool call"
    if any(event["by"] == "app" for event in turn.events):
        meta += " · app rule" if not turn.model_requests else " · finished by app"
    checks = {"replaced": "answer rendered from saved data",
              "blocked": "output check blocked unverified dates",
              "safety": "safety rule: help lines, no model call"}
    if turn.check in checks:
        meta += f" · {checks[turn.check]}"
    if turn.model:
        meta += f" · {turn.model}"
    if turn.error:
        meta += f" · model {turn.error.replace('_', ' ')}"
    return turn.text, meta


def decide_plan(plan_id: int, approve: bool) -> None:
    """Approve or reject the waiting draft; the turn that proposed it ends here."""
    status = resolve_plan(database, plan_id, approve=approve)
    log(f"Plan #{plan_id} {'approved' if approve else 'rejected'} by you · now {status}", "approval")
    if status == "confirmed":
        text = f"Plan #{plan_id} is confirmed. It is in the Calendar tab."
        for change in (get_plan(database, plan_id) or {}).get("replaced_days", []):
            if change["kept"]:
                note = (f"On {days_label(change['days'])}, plan #{plan_id} replaces plan #{change['plan_id']}; "
                        f"plan #{change['plan_id']}'s other days are unchanged.")
            else:
                note = f"Plan #{change['plan_id']} was replaced: plan #{plan_id} covers all its days."
            text += " " + note
            log(note, "approval")
    elif status == "stale":
        text = f"Plan #{plan_id} was not saved: your tasks changed after it was drafted. Use Replan in the Plan tab."
    elif status == "canceled":
        text = f"Plan #{plan_id} was rejected. Nothing was scheduled."
    else:
        text = f"Plan #{plan_id} is {status}."
    messages.append(("assistant", text, "Your decision"))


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
        f"{short_date(current_date())}, {current_date().year}</span>"
    )

# Data source: Gmail (each student signs in with their own Google account, read-only). The synthetic
# sample inbox syncs from the same card, the same way, without a sign-in.
with st.container(key="card-sources"):
    st.html("<p class='ss-card-title'>Data sources</p>")
    account = gmail_account()
    if account is not None and st.session_state.get("gmail_auto_checked") != account:
        start_gmail_check(account, automatic=True)
    with st.container(key="tile-gmail"):
        if account is None:
            st.html(
                "<div class='ss-tile-head'><span class='ss-tile-icon ss-mail'></span>Gmail</div>"
                "<p class='ss-tile-text'>Not signed in. Sign in with your Google account to import deadlines "
                "from course emails, or sync the sample inbox to try it without signing in. "
                "Read-only: the app can never send or delete mail.</p>"
            )
            with st.container(horizontal=True):
                if st.button("Sign in with Google", icon=":material/login:", type="primary"):
                    sign_in_gmail()
                    st.rerun()
                if st.button(
                    "Sync sample inbox", icon=":material/mail:",
                    help="Three synthetic course emails, synced the same way as Gmail. No sign-in needed.",
                ):
                    run_sample_sync()
        else:
            initial = html.escape(account[:1].upper())
            avatar, who = st.columns([0.12, 0.88], vertical_alignment="center", gap="small")
            avatar.html(f"<div class='ss-avatar'>{initial}</div>")
            who.markdown(f"**Gmail** · :green-badge[Connected]  \nSigned in as {safe(account)} :gray[· read-only]")
            with st.container(horizontal=True):
                if st.button(
                    "Sync Gmail", icon=":material/sync:", type="primary",
                    help="Read up to 20 emails from the last 7 days, or continue an unfinished selected range. "
                    "Processed emails are skipped; unfinished tasks stay in To do and completed tasks stay done.",
                ):
                    start_gmail_check(account)
                with st.popover("Read from a date", icon=":material/history:", type="tertiary"):
                    today = date.today()
                    since_day = date_field(
                        "Read emails received since", today - timedelta(days=7), "gmail-since",
                        earliest=today - timedelta(days=MAX_BACKFILL_DAYS), latest=today,
                    )
                    if st.button("Read from this date", key="gmail-since-go", type="primary", disabled=since_day is None):
                        run_gmail_check(account, int(datetime.combine(since_day, datetime.min.time()).timestamp()))
                if st.button(
                    "Sync sample inbox", icon=":material/mail:",
                    help="Three synthetic course emails, synced the same way as Gmail.",
                ):
                    run_sample_sync()
                if st.button("Sign out", icon=":material/logout:", type="tertiary"):
                    sign_out_gmail()
                    st.rerun()
            last = last_gmail_check(database, account)
            st.caption(
                (f"Last checked {ago(int(time.time()) - last)}" if last else "Not checked yet")
                + f" · sign-in: last 7 days · filter: `{gmail_query()}`"
            )
            show_report(st.session_state.get("gmail_report"), account)
        show_report(st.session_state.get("sample_report"), None)
        saved_slots = {"Gmail": st.empty(), "Sample email": st.empty()}
    if st.session_state.get("gmail_setup_missing"):
        st.warning(
            "Gmail sign-in is not set up on this computer yet. Save the app's Google OAuth client "
            "(Desktop app type) as `.local/gmail_client.json`, or set `STUDENT_SECRETARY_GMAIL_CLIENT` "
            "to its path, then click Sign in with Google again. See the README section “Gmail sign-in”.",
            icon=":material/key:",
        )

# Repair legacy duplicated warning fragments once; subsequent reruns leave valid notes unchanged.
normalize_task_reviews(database)
# At a glance (read after the imports above, so the numbers include them).
all_tasks = list_tasks(database, "all")
# A task without a course number or a due date waits on the Needs details tab: it is not in the task list,
# the calendar, the reminders, or the counts until the student fills it in.
uncertain = [task for task in all_tasks if not task["completed"] and missing_details(task)]
all_tasks = [task for task in all_tasks if task["completed"] or not missing_details(task)]
open_tasks = [task for task in all_tasks if not task["completed"]]
preferences = load_preferences(database)
finished_history = [task for task in all_tasks if task["completed"] and task["actual_minutes"]]
for label, slot in saved_slots.items():
    saved = sum(source_label(task) == label for task in all_tasks)
    if saved:
        slot.html(f"<p class='ss-saved'>✓ {saved} task{'s' if saved != 1 else ''} saved from {'the sample inbox' if label == 'Sample email' else label}</p>")
week = {task["source_id"] for task in list_tasks(database, "this_week", include_completed=False) if task["due"]}
stats = [
    ("Due this week", sum(task["source_id"] in week for task in open_tasks), "#4C6EF5"),
    ("Overdue", sum(bool(task["due"]) and task["due"] < current_date().isoformat() for task in open_tasks), "#FA5252"),
    ("Needs details", len(uncertain), "#FD7E14"),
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

# In-app reminders: what is overdue, and what is due today or tomorrow.
# Review notes are not flagged here or on the task rows; each task's menu shows its note.
tomorrow = (current_date() + timedelta(days=1)).isoformat()
overdue = [task for task in open_tasks if task["due"] and task["due"] < current_date().isoformat()]
due_soon = [task for task in open_tasks if task["due"] and current_date().isoformat() <= task["due"] <= tomorrow]
if overdue or due_soon:
    lines = []
    if due_soon:
        soon = [
            f"{html.escape(row['title'])} ({'today' if row['due'] == current_date().isoformat() else 'tomorrow'})"
            for row in due_soon
        ]
        lines.append(f"<b>Due soon:</b> {', '.join(soon)}")
    if overdue:
        shown = ", ".join(html.escape(row["title"]) for row in overdue[:3])
        more = f" and {len(overdue) - 3} more" if len(overdue) > 3 else ""
        lines.append(f"<b>Overdue:</b> {shown}{more} · mark them done or set a new date in Tasks")
    tone = "ss-remind-urgent" if due_soon else "ss-remind"
    st.html(f"<div class='{tone}'><span class='ss-bell'>⏰</span><div>{'<br>'.join(lines)}</div></div>")

chat_col, side_col = st.columns([1, 1.15], gap="medium")

# Chat
with chat_col, st.container(key="card-chat"):
    st.html("<p class='ss-card-title'>Assistant</p>")
    history = st.container(height=520, border=False)
    suggestions = st.empty()
    placeholder = "Ask about deadlines, add a task, or plan study time"
    # The hint changes after a due-date question. Keep the widget identity stable
    # so the next submitted reply is not discarded when Streamlit reruns the page.
    typed = st.chat_input(placeholder, max_chars=MAX_CHAT_CHARS, key="chat-message")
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
                "sync Gmail or the sample inbox. The agent lists the emails, "
                "extracts each task with its source sentence, and saves it without duplicates.</span></div>"
                "<div class='ss-step'><span class='ss-step-n'>2</span><span><b>Ask me</b> what is due, "
                "or add a task with its due date.</span></div>"
                "<div class='ss-step'><span class='ss-step-n'>3</span><span><b>Plan study time</b> · "
                "say how much time you have; I read your tasks and preferences first, then draft blocks.</span></div>"
                "<div class='ss-note'>Every answer comes from your saved tasks. "
                "A plan, or a change to one, takes effect only after you approve it.</div></div>"
            )
        for role, text, meta in messages:
            with st.chat_message(role, avatar=AVATARS[role]):
                if role == "assistant":
                    chat_reply(text)
                else:
                    st.markdown(text)
        if question:
            messages.append(("user", question, None))
            with st.chat_message("user", avatar=AVATARS["user"]):
                st.markdown(question)
            with st.chat_message("assistant", avatar=AVATARS["assistant"]):
                with st.spinner("Working…"):
                    text, meta = run_chat(question)
                chat_reply(text)
            messages.append(("assistant", text, meta))

    waiting = latest_plan(database)
    if waiting is not None and waiting["status"] == "draft":
        with st.container(key="approval"):
            days = waiting.get("days") or [waiting["day"]]
            span = short_day(days[0]) + (f" – {short_day(days[-1])}" if len(days) > 1 else "")
            reason = f" · revises plan #{waiting['replaces_plan_id']}" if waiting.get("replaces_plan_id") else ""
            what = (f"clears study on {', '.join(short_day(day) for day in waiting['cleared'])}"
                    if waiting.get("cleared") and not waiting["blocks"] else f"{len(waiting['blocks'])} block(s), {span}")
            if waiting.get("cleared") and waiting["blocks"]:
                what += f" · clears {', '.join(short_day(day) for day in waiting['cleared'])}"
            st.markdown(f"**Plan #{waiting['id']} is waiting for you** · {what}{reason}")
            st.caption("Your current schedule stays in place until you approve.")
            decision_buttons(waiting, "chat-", show_notice=False)

# Side panel
with side_col, st.container(key="card-side"):
    tasks_tab, needs_tab, calendar_tab, plan_tab, activity_tab = st.tabs(
        ["Tasks", f"Needs details ({len(uncertain)})", "Calendar", "Plan", "Activity"], key="panel", on_change="rerun"
    )

with tasks_tab:
    view = st.segmented_control(
        "View", list(PERIODS), default="All", key="view", label_visibility="collapsed"
    )
    tasks = [task for task in list_tasks(database, PERIODS[view or "All"]) if task["completed"] or not missing_details(task)]
    if uncertain:
        st.caption(f":orange[{len(uncertain)} task{'s' if len(uncertain) != 1 else ''} wait{'s' if len(uncertain) == 1 else ''} "
                   "under Needs details for a course number or a due date.]")
    if not tasks:
        st.caption("No tasks yet. Sync Gmail or the sample inbox, or add one in chat.")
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
            title = safe(display_title(task))
            if task["completed"]:
                title, colors = f":gray[~~{title}~~]", ("#F1F3F5", "#868E96")
            elif not task["due"]:
                colors = ("#FFF4E6", "#E8590C")
            elif task["due"] < current_date().isoformat():
                colors = ("#FFF5F5", "#E03131")
            elif task["due"] <= (current_date() + timedelta(days=1)).isoformat():
                colors = ("#FFF9DB", "#E67700")
            else:
                colors = ("#EDF2FF", "#3B5BDB")
            if task["due"]:
                day = date.fromisoformat(task["due"])
                month, number = month_name(day), str(day.day)
            else:
                month, number = "date", "?"
            chip.html(
                f"<div class='ss-chip' style='--bg:{colors[0]};--fg:{colors[1]}'>"
                f"<div class='ss-chip-m'>{month}</div><div class='ss-chip-d'>{number}</div></div>"
            )
            if not task["due"]:
                due = ":orange[No due date yet · set it in the menu]"
            elif task["completed"]:
                due = f":gray[Was due {day_name(date.fromisoformat(task['due']))}]"
            else:
                # The chip on the left shows the date; the row says how far away it is.
                when = relative_due(task["due"])
                tone = "red" if section == "Overdue" else "orange" if when.startswith("due ") else "gray"
                due = f":{tone}[{when[0].upper() + when[1:]}]"
            kind = CATEGORY_BADGES.get(task["category"], "")
            if task["completed"] and task["actual_minutes"]:
                effort = f" · took {task['actual_minutes']} min"
            elif task["category"] == "assignment" and not task["completed"]:
                minutes, basis = estimate(task, finished_history, preferences)
                effort = f" · ~{minutes} min" + (" (learned)" if basis.startswith("learned") else "")
            else:
                effort = ""
            by_ai = " (AI)" if task.get("extracted_by") == "model" else ""
            body.markdown(f"{title} {kind}  \n{due} :gray[· {source_label(task)}{by_ai}{effort}]")
            with menu.popover("", icon=":material/more_horiz:", type="tertiary"), st.container(width=480):
                assignment = task["category"] == "assignment"
                tabs = st.tabs(["Details", "Time", "Correct"])
                with tabs[0]:
                    current = date.fromisoformat(task["due"]) if task["due"] else None
                    new_due = date_field("Due date", current, f"due-{key}")
                    if st.button("Save date", key=f"save-{key}", type="primary", disabled=new_due is None):
                        if update_task_due(database, task, new_due):
                            log(f"Deadline updated · {task['title']} · {new_due}")
                            st.rerun()
                        st.warning("The task changed or would duplicate an existing task.")
                    with st.expander("Source details"):
                        st.caption(f"Source: {source_label(task)}")
                        if task["source_subject"] != "Manual entry" and task.get("excerpt"):
                            st.caption(task["excerpt"])
                        if task["link"]:
                            if link_problem(task["link"], task["category"]):
                                # Shown as text, never as a button: the student checks it before visiting.
                                st.caption("Link in the email (not opened by the app):")
                                st.code(task["link"], language=None, wrap_lines=True)
                            else:
                                st.link_button("Open link from email", task["link"], icon=":material/link:")
                        if link := source_link(task):
                            st.link_button(link[0], link[1], icon=":material/open_in_new:")
                    if task["review"]:
                        with st.expander("Needs review", expanded=False):
                            st.warning(task["review"], icon=":material/flag:")
                            if task.get("duplicate_of") and "Possible duplicate" in (task["review"] or ""):
                                saved = next((t for t in all_tasks if t["source_id"] == task["duplicate_of"]), {})
                                senders = [parseaddr(t.get("source_sender") or "")[0] or parseaddr(t.get("source_sender") or "")[1]
                                           for t in (saved, task)]
                                if all(senders):
                                    st.caption(f"The saved one is from **{safe(senders[0])}**, this one from **{safe(senders[1])}**.")
                                st.caption("Same assignment? Merge with Same task, or keep both with Different task.")
                                same_col, other_col = st.columns(2)
                                same_col.button(
                                    "Same task", key=f"dup-same-{key}", icon=":material/merge:", width="stretch",
                                    on_click=settle_duplicate, args=(task, True),
                                )
                                other_col.button(
                                    "Different task", key=f"dup-other-{key}", icon=":material/call_split:", width="stretch",
                                    on_click=settle_duplicate, args=(task, False),
                                )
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

                else:
                    with tabs[1]:
                        st.caption("This is a reminder. Study-time estimates apply to assignments.")

                with tabs[-1]:
                    # Fix the title or category. For imported tasks, later imports of the same notice reuse the fix.
                    new_title = st.text_input("Title", value=task["title"], key=f"title-{key}", max_chars=160)
                    # The course tells this task from another course's task of the same name ("HW3").
                    course = task_course(task) or ""
                    new_course = st.text_input("Course", value=course, key=f"course-{key}", max_chars=60,
                                               placeholder="For example COMS 4995 or Algebra",
                                               help="Leave empty if the task has no course.")
                    new_category = st.selectbox(
                        "Category", CATEGORIES, index=CATEGORIES.index(task["category"]), key=f"category-{key}",
                        format_func=CATEGORY_NAMES.get,
                    )
                    details_changed = new_title.strip() != task["title"] or new_category != task["category"]
                    course_changed = course_key(new_course) != course_key(course)
                    if st.button("Save correction", key=f"correct-{key}",
                                 disabled=not (details_changed or course_changed) or not new_title.strip()):
                        saved = True
                        try:
                            if details_changed:
                                saved = correct_task(database, task, title=new_title, category=new_category)
                            if saved and course_changed:
                                saved = set_task_course(database, task, new_course)
                        except ValueError as error:
                            st.warning(str(error))
                        else:
                            if saved:
                                log(f"Corrected · {task['title']} → {new_title.strip()} ({CATEGORY_NAMES[new_category]})"
                                    + (f" · course {clean_course(new_course) or 'none'}" if course_changed else ""))
                                st.rerun()
                            st.warning("The task changed; reopen the menu and try again.")
                    if task["source_subject"] != "Manual entry":
                        st.caption("Future imports of this notice will use your correction.")

def block_lines(blocks: list[dict], default_day: str) -> None:
    """Study blocks grouped under a heading for each day."""
    by_day: dict[str, list[dict]] = {}
    for block in blocks:
        by_day.setdefault(block.get("day", default_day), []).append(block)
    for day, day_blocks in sorted(by_day.items()):
        st.html(f"<p class='ss-day-head'>{short_day(day)}</p>")
        for block in day_blocks:
            when, what = st.columns([0.3, 0.7])
            when.html(f"<span class='ss-time'>{block['start']}–{block['end']}</span>")
            detail = f" · {safe(block['detail'])}" if block.get("detail") else ""
            estimate_note = f" · {safe(block['estimate'])}" if block.get("estimate") else ""
            what.markdown(f"{safe(block['title'])}{detail}  \n:gray[due {short_day(block['due'])}{estimate_note}]")


# Daily / weekly / monthly views: deadlines from Tasks and blocks from confirmed plans.
with needs_tab:
    # Tasks saved without a course number (COMS 4995) or a due date wait here until the student fills them in.
    if not uncertain:
        st.caption("Nothing waiting. A task without a course number or a due date shows up here.")
    for task in uncertain:
        key = task["source_id"]
        with st.container(border=True, key=f"needs-{key}"):
            st.markdown(f"**{safe(display_title(task))}**")
            st.caption(f"{safe(source_label(task))} · needs a {' and a '.join(missing_details(task))}")
            if task.get("excerpt") and task["source_subject"] != "Manual entry":
                st.caption(f"“{safe(task['excerpt'][:200])}”")
            if task["review"]:  # a date question, a suspicious link: read it before filling the task in
                st.warning(task["review"], icon=":material/flag:")
            if task["link"]:  # as text, never a button, until the task is filled in and checked
                st.caption("Link in the email (not opened by the app):")
                st.code(task["link"], language=None, wrap_lines=True)
            number_col, due_col = st.columns(2)
            typed_number = number_col.text_input(
                "Course number", value=course_number(task_course(task)) or "", key=f"needs-course-{key}",
                max_chars=20, placeholder="COMS 4995")
            new_due = date_field("Due date", date.fromisoformat(task["due"]) if task["due"] else None,
                                 key=f"needs-due-{key}", earliest=current_date())
            number = course_number(typed_number)
            if typed_number.strip() and number is None:
                number_col.caption(":red[A course number looks like COMS 4995 or STAT 4001.]")
            save, remove = st.columns(2)
            changed = (number and course_key(number) != course_key(task_course(task))) or (
                new_due and new_due.isoformat() != task["due"])
            if save.button("Save", key=f"needs-save-{key}", type="primary", disabled=not changed, width="stretch"):
                saved = True
                if number and course_key(number) != course_key(task_course(task)):
                    saved = set_task_course(database, task, number)
                    task = {**task, "course": clean_course(number)}
                if saved and new_due and new_due.isoformat() != task["due"]:
                    saved = update_task_due(database, task, new_due)
                if saved:
                    left = missing_details({**task, "due": new_due.isoformat() if new_due else task["due"]})
                    log(f"Needs details · {display_title(task)}" + (f" · still needs a {' and a '.join(left)}" if left
                                                                     else " · moved to Tasks"))
                    st.rerun()
                st.warning("The task changed, or the same task is already saved with that course and date.")
            if remove.button("Delete", key=f"needs-delete-{key}", width="stretch"):
                delete_task(database, key)
                log(f"Deleted from Needs details · {display_title(task)}")
                st.rerun()

with calendar_tab:
    scale = st.segmented_control("Range", ["Day", "Week", "Month"], default="Week", key="cal-scale",
                                 label_visibility="collapsed") or "Week"
    focus = st.session_state.setdefault("cal-focus", current_date())

    def move(step: int) -> None:
        """Previous / Next by one day, week, or month; 0 returns to today."""
        current = st.session_state["cal-focus"]
        if step == 0:
            st.session_state["cal-focus"] = current_date()
        elif scale == "Month":
            month = current.month - 1 + step
            st.session_state["cal-focus"] = date(current.year + month // 12, month % 12 + 1, 1)
        else:
            st.session_state["cal-focus"] = current + timedelta(days=step * (1 if scale == "Day" else 7))

    back, now, forward = st.columns(3)
    back.button("Previous", icon=":material/chevron_left:", key="cal-prev", on_click=move, args=(-1,), width="stretch")
    now.button("Today", key="cal-today", on_click=move, args=(0,), width="stretch")
    forward.button("Next", icon=":material/chevron_right:", key="cal-next", on_click=move, args=(1,), width="stretch")
    confirmed = confirmed_plans(database)
    blocks_on: dict[str, list[dict]] = {}
    for session in confirmed:
        for block in session["blocks"]:
            blocks_on.setdefault(block.get("day", session["day"]), []).append(block)
    due_on: dict[str, list[dict]] = {}
    for task in all_tasks:
        if task["due"]:
            due_on.setdefault(task["due"], []).append(task)

    def cell(day: date, *, out: bool = False, limit: int = 4) -> str:
        key = day.isoformat()
        items = [
            f"<span class='ss-cal-due{' done' if t['completed'] else ''}' title='{html.escape(t['title'])}'>"
            f"⚑ {html.escape(t['title'])}</span>" for t in due_on.get(key, [])
        ] + [
            f"<span class='ss-cal-block' title='{html.escape(b['title'])}'>{b['start']} {html.escape(b['title'])}</span>"
            for b in sorted(blocks_on.get(key, []), key=lambda b: b["start"])
        ]
        more = f"<span style='color:#475467'>+{len(items) - limit} more</span>" if len(items) > limit else ""
        classes = "ss-cal-day" + (" today" if day == current_date() else "") + (" out" if out else "")
        return f"<div class='{classes}'><span class='ss-cal-n'>{day.day}</span>{''.join(items[:limit])}{more}</div>"

    if scale == "Day":
        st.html(f"<p class='ss-plan-head'>{day_name(focus, False)}, {month_name(focus, False)} {focus.day}</p>")
        due_today = due_on.get(focus.isoformat(), [])
        st.caption("Due")
        if not due_today:
            st.caption(":gray[Nothing due.]")
        for task in due_today:
            mark = "~~" if task["completed"] else ""
            st.markdown(f"{mark}{safe(task['title'])}{mark} :gray[· {source_label(task)}]")
        st.caption("Study plan")
        today_blocks = blocks_on.get(focus.isoformat(), [])
        if today_blocks:
            block_lines(today_blocks, focus.isoformat())
        else:
            st.caption(":gray[No confirmed study blocks. Ask in chat to plan this day.]")
    elif scale == "Week":
        monday = focus - timedelta(days=focus.weekday())
        days = [monday + timedelta(days=i) for i in range(7)]
        st.html(f"<p class='ss-plan-head'>Week of {month_name(monday)} {monday.day}</p>")
        st.html(
            "<div class='ss-week'>"
            + "".join(f"<div class='ss-cal-dow'>{day_name(d)}</div>" for d in days)
            + "".join(cell(d, limit=6) for d in days)
            + "</div>"
        )
        minutes = sum(
            (datetime.strptime(b["end"], "%H:%M") - datetime.strptime(b["start"], "%H:%M")).seconds // 60
            for d in days for b in blocks_on.get(d.isoformat(), [])
        )
        st.caption(f"⚑ deadline · blue = confirmed study block · {minutes / 60:g} h of study planned this week")
    else:
        first = focus.replace(day=1)
        grid_start = first - timedelta(days=first.weekday())
        days = [grid_start + timedelta(days=i) for i in range(42)]
        if days[35].month != first.month:
            days = days[:35]
        st.html(f"<p class='ss-plan-head'>{month_name(first, False)} {first.year}</p>")
        st.html(
            "<div class='ss-month'>"
            + "".join(f"<div class='ss-cal-dow'>{day_name(d)}</div>" for d in days[:7])
            + "".join(cell(d, out=d.month != first.month, limit=2) for d in days)
            + "</div>"
        )
        month_due = [t for t in all_tasks if t["due"] and t["due"][:7] == first.isoformat()[:7]]
        st.caption(f"{len(month_due)} deadline(s) in {month_name(first, False)} · {sum(t['completed'] for t in month_due)} done")

with plan_tab:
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

    saved = confirmed_plans(database)
    upcoming = [{**b, "day": b.get("day", session["day"])} for session in saved for b in session["blocks"]
                if b.get("day", session["day"]) >= current_date().isoformat()]
    st.markdown("**Current schedule**")
    if upcoming:
        st.caption("Confirmed sessions · new drafts leave these unchanged until approved.")
        with st.container(height=320 if len(upcoming) > 5 else "content", border=True):
            block_lines(upcoming, current_date().isoformat())
    else:
        st.caption("No upcoming confirmed sessions.")

    plan = latest_plan(database)
    changes = plan.get("because", []) if plan and plan["status"] in ("draft", "stale") else []
    if not changes:
        changes = [f"Plan #{c['plan_id']}: {reason}" for c in plan_conflicts(database) for reason in c["reasons"]]
    if changes:
        with st.expander(f"Task changes ({len(changes)})"):
            for because in changes:
                st.caption(because)
    if plan is None:
        st.caption("No study plan yet. Ask in chat: “I have two hours on Saturday. Make a study plan.”")
    elif plan["status"] in ("draft", "stale"):
        st.markdown("**New draft**")
        label, color = PLAN_STATUS.get(plan["status"], (plan["status"], "gray"))
        st.badge(f"Plan #{plan['id']} · {label}", color=color)
        days = plan.get("days") or [plan["day"]]
        span = short_day(days[0]) + (f" – {short_day(days[-1])}" if len(days) > 1 else "")
        if plan.get("cleared") and not plan["blocks"]:
            head = "No study on " + ", ".join(short_day(day) for day in plan["cleared"])
        else:
            head = f"{span} · {plan['start']}, {plan['minutes']} min a day"
            if plan.get("cleared"):
                head += " · clears " + ", ".join(short_day(day) for day in plan["cleared"])
        st.html(f"<p class='ss-plan-head'>{head}</p>")
        st.caption("Eastern time · earliest deadline first · estimates from your tasks · protected time kept free")
        with st.container(height=320 if len(plan["blocks"]) > 5 else "content", border=True):
            if not plan["blocks"]:
                st.caption("No study blocks. Approving removes the confirmed sessions on these days."
                           if plan.get("cleared") else "No study blocks.")
            block_lines(plan["blocks"], plan["day"])
        windows = sorted({(w["label"], w["start"], w["end"]) for w in plan.get("protected", [])})
        for label_, start_, end_ in windows:
            st.caption(f"🔒 {safe(label_)} {start_}–{end_} kept free")
        if plan["conflicts"]:
            with st.expander(f"Not scheduled ({len(plan['conflicts'])})", expanded=False):
                with st.container(height=220 if len(plan["conflicts"]) > 5 else "content", border=False):
                    for conflict in plan["conflicts"]:
                        st.caption(f"{safe(conflict['title'])} · {conflict['reason'].lower()}")

        status = plan["status"]
        if status == "draft":
            if plan.get("replaces_plan_id"):
                st.caption(f"Approving replaces plan #{plan['replaces_plan_id']}; it stays in force if you reject this.")
            decision_buttons(plan, "")
        elif status == "stale":
            st.warning(f"These tasks changed after the draft was made: {', '.join(plan['changed_tasks'])}.")
            if st.button("Replan", type="primary", key=f"replan-{plan['id']}", width="stretch"):
                revised = replan_stale(database, plan["id"])
                log(f"Replan · build_plan → {revised['status'].replace('_', ' ')}", "build_plan")
                if revised["status"] in ("draft", "plan_changed"):
                    st.rerun()
                st.info(describe_plan(revised))

    past = [{**b, "day": b.get("day", session["day"])} for session in saved for b in session["blocks"]
            if b.get("day", session["day"]) < current_date().isoformat()]
    if past:
        with st.expander(f"Past sessions ({len(past)})"):
            with st.container(height=220 if len(past) > 5 else "content", border=False):
                block_lines(past, current_date().isoformat())

    # Answers to "Possible duplicate", remembered per pair of senders; forgetting one asks again next time.
    answers = load_sender_answers(database)
    if answers:
        with st.expander(f"Remembered senders ({len(answers)})"):
            for (a, b), same in sorted(answers.items()):
                text, forget = st.columns([5, 1], vertical_alignment="center")
                verdict = "same course" if same else "different courses"
                text.markdown(f"{safe(a)} · {safe(b)} :gray[· {verdict}]")
                if forget.button("Forget", key=f"forget-{a}-{b}", type="tertiary"):
                    forget_sender_answer(database, a, b)
                    log(f"Forgot sender answer · {a} · {b}")
                    st.rerun()

# The activity panel: each tool call, what was extracted or saved, and what waits for the student.
with activity_tab:
    waiting = latest_plan(database)
    pending = []
    if waiting is not None and waiting["status"] == "draft":
        pending.append(f"Plan #{waiting['id']} waits for your approval (chat or Plan tab).")
    if st.session_state.get("pending_title"):
        pending.append(f"The assistant asked for the due date of “{st.session_state['pending_title']}”.")
    if st.session_state.get("pending_course"):
        asked = st.session_state["pending_course"]
        pending.append(f"The assistant asked for the course number of “{asked['title']}”." if asked.get("task_id")
                       else f"The assistant asked which course “{asked['title']}” is for.")
    if st.session_state.get("pending_plan"):
        pending.append("The assistant asked how much time you have.")
    if pending:
        st.markdown("**Waiting for you**")
        for line in pending:
            st.markdown(f"- {safe(line)}")
    entries = recent_activity(database)
    if not entries:
        st.caption("Syncs, tool calls (list_gmail_messages, extract_action_items, upsert_task, retrieve_context, "
                   "build_plan), checks, and your decisions appear here.")
    with st.container(height=460 if len(entries) > 12 else "content", border=False):
        for entry in entries:
            text = html.escape(entry["text"])
            if entry["kind"] in TOOL_NAMES:
                text = re.sub(r"^(\w+)\(", r"<code>\1</code>(", text)
            css = {"turn": "ss-act ss-act-turn", "approval": "ss-act ss-act-wait", "question": "ss-act ss-act-wait"}
            st.html(f"<div class='{css.get(entry['kind'], 'ss-act')}'><span style='color:#667085'>{entry['at']}</span> · {text}</div>")
