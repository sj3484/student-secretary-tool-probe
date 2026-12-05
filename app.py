"""Run the sample inbox and student secretary chat."""

import os
from pathlib import Path

import streamlit as st
from pydantic_ai.exceptions import AgentRunError, ModelHTTPError

from course_source import read_course_schedule
from secretary_agent import answer_question, describe_plan, replan_stale
from tasks import (
    DEMO_DATE,
    confirmed_plans,
    import_records,
    import_sample_inbox,
    latest_plan,
    list_tasks,
    resolve_plan,
    set_task_completion,
    update_task_due,
)

st.set_page_config(page_title="Student Secretary", layout="wide")
st.title("Student Secretary")
st.caption(f"Course tasks · Demo date {DEMO_DATE:%B %d, %Y}")

database = Path(
    os.environ.get("STUDENT_SECRETARY_DB", Path(__file__).parent / ".local" / "tasks.sqlite3")
)
messages = st.session_state.setdefault("messages", [])
activity = st.session_state.setdefault("activity", [])
chat, inbox = st.columns([3, 2], gap="large")

with inbox:
    st.subheader("Tasks")
    imports = st.columns(2)
    if imports[0].button("Import course schedule", type="primary"):
        try:
            with st.spinner("Reading the public course schedule…"):
                records, mode = read_course_schedule()
                count = import_records(database, records, refresh_dates=mode == "live")
            source = "live course schedule" if mode == "live" else "bundled course snapshot"
            activity.insert(0, f"Course import · {source} · {count} row(s) added or updated")
        except (OSError, ValueError):
            activity.insert(0, "Course import failed · saved tasks are still available")
    if imports[1].button("Import sample emails"):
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
            trace = []
            st.session_state["latest_tool_trace"] = trace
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
                            trace=trace,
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
    periods = {"All": "all", "Today": "today", "This week": "this_week", "This month": "this_month"}
    period = st.selectbox("Task view", list(periods))
    tasks = list_tasks(database, periods[period])
    completed = sum(task["completed"] for task in tasks)
    if tasks:
        st.caption(f"{completed} of {len(tasks)} complete in this view")
    if not tasks:
        st.info("Import sample emails or add a task in chat.")
    for task in tasks:
        date_label = task["due"] or "Date needs confirmation"
        if task["completed"]:
            date_label += " · Complete"
        elif task["due"] and task["due"] < DEMO_DATE.isoformat():
            date_label += " · Overdue"
        with st.expander(f"{task['title']} · {date_label}"):
            st.write(task["source_subject"])
            st.text(task["excerpt"])
            if task["source_url"]:
                st.link_button("Open course schedule", task["source_url"])
            action = "Reopen task" if task["completed"] else "Mark complete"
            if st.button(action, key=f"completion-{task['source_id']}"):
                set_task_completion(database, task["source_id"], not task["completed"])
                activity.insert(0, f"{action} · {task['title']}")
                st.rerun()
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
            if any(saved["day"] == plan["day"] for saved in confirmed_plans(database)):
                st.caption("Confirming replaces the saved plan for this date.")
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
            st.warning(f"Tasks changed: {changes}. This draft is stale.")
            if st.button("Replan this session", key=f"replan-{plan['id']}"):
                revised = replan_stale(database, plan["id"])
                activity.insert(0, f"Replan · {revised['status'].replace('_', ' ')}")
                if revised["status"] in ("draft", "plan_changed"):
                    st.rerun()
                st.info(describe_plan(revised, "Replan this session"))
        elif status == "confirmed":
            st.success("Plan confirmed")
        elif status == "canceled":
            st.caption("Draft canceled")

    saved = confirmed_plans(database)
    if saved:
        with st.expander("Confirmed sessions"):
            for session in reversed(saved):
                st.write(f"**{session['day']}**")
                for block in session["blocks"]:
                    st.write(f"{block['start']}–{block['end']} · {block['title']}")

with inbox:
    st.subheader("Activity")
    if not activity:
        st.caption("Task and plan activity appears here.")
    for event in activity:
        st.text(event)
    trace = st.session_state.get("latest_tool_trace", [])
    if trace:
        with st.expander("Latest chat tool trace"):
            for tool, status in trace:
                st.text(f"{tool} · {status}")
