"""Run the sample inbox and student secretary chat."""

import os
from pathlib import Path

import streamlit as st
from pydantic_ai.exceptions import AgentRunError, ModelHTTPError

from secretary_agent import answer_question
from tasks import (
    DEMO_DATE,
    import_sample_inbox,
    latest_plan,
    list_tasks,
    resolve_plan,
    update_task_due,
)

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
        "Ask about tasks, add one, or plan study time", max_chars=500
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
                            cleaned,
                            database,
                            pending_title=st.session_state.get("pending_title"),
                            pending_plan=st.session_state.get("pending_plan", False),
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
                        if reply.planning is not None:
                            planning_status = reply.planning["status"]
                            st.session_state["pending_plan"] = planning_status in (
                                "needs_availability", "invalid_availability"
                            )
                            activity.insert(0, f"propose_plan · {planning_status.replace('_', ' ')}")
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
            due = st.date_input(
                "Deadline", value=task["due"], key=f"due-{task['source_id']}"
            )
            if st.button("Save deadline", key=f"save-{task['source_id']}", disabled=due is None):
                if update_task_due(database, task, due):
                    activity.insert(0, f"Deadline updated · {task['title']} · {due}")
                    st.rerun()
                st.warning("The task changed or would duplicate an existing task.")

with inbox:
    st.subheader("Study plan")
    plan = latest_plan(database)
    if plan is None:
        st.caption("Ask in chat, for example: Plan two hours this weekend.")
    else:
        st.caption(f"{plan['day']} · {plan['start']} · {plan['minutes']} minutes · Eastern time")
        for block in plan["blocks"]:
            st.write(f"{block['start']}–{block['end']} · {block['title']} (due {block['due']})")
        for conflict in plan["conflicts"]:
            st.caption(f"{conflict['title']} · {conflict['reason']}")

        status = plan["status"]
        if status == "draft":
            st.info("Draft · earliest deadlines first · one hour per task")
            confirm, cancel = st.columns(2)
            if confirm.button("Confirm plan", type="primary", key=f"confirm-{plan['id']}"):
                status = resolve_plan(database, plan["id"], approve=True)
                activity.insert(0, f"Plan {status}")
                st.rerun()
            if cancel.button("Cancel draft", key=f"cancel-{plan['id']}"):
                status = resolve_plan(database, plan["id"], approve=False)
                activity.insert(0, f"Plan {status}")
                st.rerun()
        elif status == "stale":
            changes = ", ".join(plan["changed_tasks"])
            st.warning(f"Tasks changed: {changes}. Ask for a new draft.")
        elif status == "confirmed":
            st.success("Plan confirmed")
        elif status == "canceled":
            st.caption("Draft canceled")

with inbox:
    st.subheader("Activity")
    if not activity:
        st.caption("Task and plan activity appears here.")
    for event in activity:
        st.text(event)
