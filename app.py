"""Run the sample inbox and student secretary chat."""

import os
from pathlib import Path

import streamlit as st
from pydantic_ai.exceptions import AgentRunError, ModelHTTPError

from secretary_agent import answer_question
from tasks import DEMO_DATE, import_sample_inbox, list_tasks

st.set_page_config(page_title="Student Secretary", layout="wide")
st.title("Student Secretary")
st.caption(f"Sample inbox · Demo date {DEMO_DATE:%B %d, %Y}")

database = Path(
    os.environ.get("STUDENT_SECRETARY_DB", Path(__file__).parent / ".local" / "tasks.sqlite3")
)
messages = st.session_state.setdefault("messages", [])
activity = st.session_state.setdefault("activity", [])
chat, inbox = st.columns([3, 2], gap="large")

with inbox:
    st.subheader("Tasks")
    if st.button("Import sample emails", type="primary"):
        count = import_sample_inbox(database)
        activity.insert(0, f"Imported {count} new task(s) from the sample inbox.")

    task_panel = st.container()

with chat:
    st.subheader("Chat")
    for role, text in messages:
        with st.chat_message(role):
            st.write(text)
    if question := st.chat_input(
        "Ask about tasks or add one with a date", max_chars=500
    ):
        cleaned = question.strip()
        if cleaned:
            messages.append(("user", cleaned))
            with st.chat_message("user"):
                st.write(cleaned)
            with st.chat_message("assistant"):
                with st.spinner("Checking your question…"):
                    try:
                        reply = answer_question(
                            cleaned, database, pending_title=st.session_state.get("pending_title")
                        )
                        text = reply.text
                        if reply.lookup is not None:
                            lookup = reply.lookup
                            dated = len(lookup["dated"])
                            pending = len(lookup["needs_review"])
                            activity.insert(
                                0,
                                f"find_tasks({lookup['period']}) · {dated} dated, {pending} to review",
                            )
                        if reply.creation is not None:
                            creation = reply.creation
                            status = creation["status"]
                            if status == "needs_date":
                                st.session_state["pending_title"] = creation["title"]
                                activity.insert(0, "create_task · due date needed")
                            elif status in ("created", "already_exists"):
                                st.session_state.pop("pending_title", None)
                                label = "Task created" if status == "created" else "Task already saved"
                                activity.insert(0, f"{label} · {creation['title']}")
                            elif status == "needs_title":
                                st.session_state.pop("pending_title", None)
                    except ModelHTTPError as error:
                        text = (
                            "The model's free-tier limit is busy. Try again later."
                            if error.status_code == 429
                            else "The model is unavailable. Your tasks are in the Tasks panel."
                        )
                    except ValueError as error:
                        text = (
                            str(error)
                            if str(error) == "A Gemini free-tier API key is required to use chat."
                            else "The model is unavailable. Your tasks are in the Tasks panel."
                        )
                    except (AgentRunError, OSError):
                        text = "The model is unavailable. Your tasks are in the Tasks panel."
                st.write(text)
            messages.append(("assistant", text))

with task_panel:
    tasks = list_tasks(database)
    if not tasks:
        st.info("Import sample emails or add a task in chat.")
    for task in tasks:
        date_label = task["due"] or "Date needs confirmation"
        with st.expander(f"{task['title']} · {date_label}"):
            st.write(task["source_subject"])
            st.text(task["excerpt"])

with inbox:
    st.subheader("Activity")
    if not activity:
        st.caption("Imports, lookups, and new tasks appear here.")
    for event in activity:
        st.text(event)
