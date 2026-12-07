"""Compare two ways to ask for a missing due date."""

import sys
from pathlib import Path

import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # streamlit run puts only this folder on the path

from secretary.config import DEMO_DATE
from secretary.sources.sample_inbox import AMBIGUOUS_EXCERPT, BODY, SUBJECT

st.set_page_config(page_title="Student Secretary · Deadline Lab", layout="centered")
st.title("Deadline clarification")
mode = st.radio("Interaction", ["Ask during import", "Review before planning"], horizontal=True)
review_first = mode == "Review before planning"

st.subheader("Sample emails")
st.write(SUBJECT)
st.info(BODY)
st.write("Reading reminder")
st.info("Read Section 4 by 2026-12-09.")

state = st.session_state
if st.button("Import sample emails", key=f"import-{mode}", type="primary"):
    state[f"imported-{mode}"] = True
if not state.get(f"imported-{mode}"):
    st.stop()

due = state.get(f"due-{mode}")
planning = state.get(f"planning-{mode}", False)

if review_first or due:
    st.subheader("Saved tasks")
    st.write("Read Section 4 · December 9, 2026")
    if due:
        st.write(f"Homework 3 · {due:%B %d, %Y}")

if not due:
    if review_first:
        st.subheader("Needs review")
        st.warning("Homework 3 · due date unconfirmed")
        st.caption(f"Source: “{AMBIGUOUS_EXCERPT}”")
        if st.button("Build plan", key=f"plan-{mode}"):
            state[f"planning-{mode}"] = True
            planning = True

    if not review_first or planning:
        with st.chat_message("assistant"):
            st.write("Which day is Homework 3 due?")
            if not review_first:
                st.caption(f"Source: “{AMBIGUOUS_EXCERPT}”")
        with st.form(f"date-form-{mode}"):
            selected = st.date_input("Confirm the due date", value=None, min_value=DEMO_DATE)
            if st.form_submit_button("Confirm date"):
                if selected:
                    state[f"due-{mode}"] = selected
                    st.rerun()
                st.error("Choose a date first.")

if planning and due:
    st.subheader("Plan preview")
    st.success("Both tasks have dates and are ready to plan.")
    st.write(f"Homework 3 · {due:%B %d, %Y}")
    st.write("Read Section 4 · December 9, 2026")
