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
   event, the output check line in Activity, and the tool trace. The fallback
   source label is visible if offline. Mark **HW 1**, **HW 2**, **HW 3**, and
   **Project Proposal** complete, since they were already submitted. Ask
   **What is still open this month?** to show that the memory write changes
   what retrieval returns. This also keeps the overdue course items out of the
   study plan below.
2. Click **Load sample emails**. Point out that "Homework 3 is due next week"
   did not create a second task: it is the same task as the schedule's **HW 3**
   (repeated notices make one task, proposal section 6). Ask **I have two hours
   this weekend. Can you plan a study session?** The unconfirmed plan appears in
   the Plan tab. Show the two planned blocks and **Final Project** listed as not
   fitting.
3. With the draft still open, change **Linear Algebra Problem Set** to
   December 10, 2026. Click **Confirm plan**. Show the stale message and the
   changed task. Click **Replan this session**, show that the time window stays
   the same, then confirm the revised draft and refresh to verify it.
4. With Gmail signed in, click **Import from Gmail**. Open a Gmail task's menu
   and click **Open email in Gmail** to show the source link. If the test
   mailbox holds a payment notice with a look-alike link, show the orange
   **Check** badge, the reminder line, and that the link is shown as text, not a
   button.
5. If time permits, ask **Add an algorithms reflection due next week.** The
   app asks for an exact date. Reply **2026-12-13** and show its Manual entry
   source.

The saved transcripts in `evaluation/transcripts.json` came from a real
tool run with the same public and synthetic sources. Use them and
`evaluation/agent_results.json` to explain the observed results if the hosted
model is unavailable in class. The import, deadline edit, completion, confirm,
stale, and replan steps do not call the model. Creating a plan draft does.
