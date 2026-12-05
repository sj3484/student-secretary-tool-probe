# Student Secretary demo

## Before class

Start the app using the README. Verify the free Gemini project works and use only
public or synthetic data. For a clean demo, start the app with
`STUDENT_SECRETARY_DB` pointing to a new SQLite path. The app uses
December 4, 2026 as the reference date so the prompts reproduce the documented
week and deadlines.

Checklist for the night before:

- [ ] `python evaluate.py --tests` passes (79 tests) and the benchmark meets the targets.
- [ ] `python evaluate.py --live --trials 2` was rerun after the 12/5 planner change
      and `evaluation/agent_results.json` is committed; the numbers in
      `docs/DESIGN.md` section 6 match it.
- [ ] Run cases 1–5 below once on a fresh database with the real model, and
      screen-record it as the fallback if the network or the model fails in class.
- [ ] If Gmail is shown live: `.local/gmail_client.json` is on the demo laptop and
      the presenting account is a test user. Sign in once before class.
- [ ] Browser zoom at 125% so the back row can read the task list.

## 20-minute presentation

- **3 minutes** Explain the student problem and the one-user scope.
- **4 minutes** Explain the three tiers, SQL retrieval, registered tools, and
  why the scheduling code and confirmation check are deterministic.
- **11 minutes** Run the cases below in the app (case 4 is new on 12/5).
- **2 minutes** Report the benchmark and the live agent evaluation, and the
  scope changes from the proposal (design document section 1).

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
4. **Personalized planning (about 2½ minutes; no model call until the last step).**
   - *Learned estimates.* Open **HW 1**'s menu → **Time & steps**, set
     **It took** to 90 and **Save time**; set **HW 2** to 120. The open
     assignments now show **~105 min (learned)**: the median of finished work
     replaces the one-hour default.
   - *Corrections are reused.* Open **HW 3** → **Correct**, rename it
     **HW 3: Agent tool calling**, **Save correction**. Click **Load sample
     emails** again. Its "Homework 3 is due next week" notice is recognized as
     the renamed task, so nothing new appears (toast: 0 added). Without the
     stored correction this re-import would create a duplicate "Homework 3"
     (checked in `tests/test_personalization.py`).
   - *Protected time.* Plan tab → **Study preferences** → add a row
     **Lunch | 12:00 | 13:00 | every day** → **Save preferences**.
   - *Steps.* Open **Final Project** → **Time & steps** → **Suggest steps**
     (a template for projects, about six hours in total) → **Save steps**. The
     row shows **0/5 steps**.
   - Ask **Plan six hours on Saturday starting at 10:00.** The draft gives the
     two assignments their learned 105 minutes, leaves 12:00–13:00 free (🔒 line
     and the reply say so), then schedules the project's steps in order; the
     step that runs out of time is marked *part 1* and listed as partly
     scheduled with the minutes still needed. Point out that the model only
     chose `propose_plan(360, saturday, 10:00)`; every block came from code.
5. Sign in with Google; the app checks right away. Open the **Last check** list:
   each new email shows its result, and an email with no deadline is marked
   **No deadline found** with a link to open it. Click **Check for new emails**
   again to show "No new emails". Open a Gmail task's menu
   and click **Open email in Gmail** to show the source link. If the test
   mailbox holds a payment notice with a look-alike link, show the orange
   **Check** badge, the reminder line, and that the link is shown as text, not a
   button.
6. If time permits, ask **Add an algorithms reflection due next week.** The
   app asks for an exact date. Reply **2026-12-13** and show its Manual entry
   source.

The saved transcripts in `evaluation/transcripts.json` came from a real
tool run with the same public and synthetic sources. Use them and
`evaluation/agent_results.json` to explain the observed results if the hosted
model is unavailable in class. The import, deadline edit, completion, confirm,
stale, and replan steps do not call the model, and neither do estimates, steps,
corrections, or preferences in case 4. Creating a plan draft does.

### Talking points for case 4

- Why steps come from a template and not the model: the student edits them
  before anything is saved, and the planner stays deterministic and testable.
- Why the estimate is a median: it is robust to one long night, easy to explain,
  and needs only two finished tasks; the student's own estimate always wins.
- Why corrections are a lookup and not few-shot examples: the extractor is
  regex-based, and keying the fix by the extracted title gives the same effect
  without sending email text to a model.
- A changed preference, estimate, or step marks an open draft stale, exactly
  like a changed deadline.
