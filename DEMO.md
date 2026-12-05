# Student Secretary demo

## Before class

Start the app using the README. Verify the free Gemini project works and use only
public or synthetic data. For a clean demo, start the app with
`STUDENT_SECRETARY_DB` pointing to a new SQLite path. The app uses
December 4, 2026 as the reference date so the prompts reproduce the documented
week and deadlines.

## 20-minute presentation

- **3 minutes** Explain the student problem and the one-user scope.
- **5 minutes** Explain the three tiers, SQL retrieval, registered tools, and
  why the scheduling code and confirmation check are deterministic.
- **10 minutes** Run the cases below in the app.
- **2 minutes** Report the benchmark and discuss the supported input formats
  and single-session scheduling assumptions.

## Live cases

1. Click **Import course schedule**. Open **Final Project** and its source link.
   Ask **List all saved assignments and their due dates.** Show the SQL lookup
   event in Activity. The fallback source label is visible if offline.
2. Click **Import sample emails**. Ask **I have two hours this weekend. Can you
   plan a study session?** Show that Homework 3 needs a date. Set its deadline
   to December 8, 2026 and repeat the request. The unconfirmed plan appears in
   the Study plan panel. Show the two planned blocks and visible conflicts.
3. With the draft still open, change **Linear Algebra Problem Set** to
   December 10, 2026. Click **Confirm plan**. Show the stale message and the
   changed task. Click **Replan this session**, show that the time window stays
   the same, then confirm the revised draft and refresh to verify it. Mark a task complete to show that open-task retrieval
   now skips it.
4. If time permits, create a manual task in chat using
   **Add an algorithms reflection due 2026-12-13.** Show its Manual entry source.

The saved transcripts in `evaluation/transcripts.json` came from a real
tool run with the same public and synthetic sources. Use them to explain the
observed results if the hosted model is unavailable in class.
