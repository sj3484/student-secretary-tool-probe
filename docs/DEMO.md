# Student Secretary demo

## Before class

Start the app using the README. Verify the free Gemini project works and use only
public or synthetic data. For a clean demo, start the app with
`STUDENT_SECRETARY_DB` pointing to a new SQLite path. The app uses
today's date in New York. To reproduce the documented week and deadlines, start
it with `STUDENT_SECRETARY_TODAY=2026-12-04`; restart the app on a new day. The sample inbox's due dates follow today (two and five days ahead), so the
cases below work on the real date from Monday to Saturday; the dates to type are given relative to the demo day.
On a Sunday the coming Saturday is after both sample deadlines and case 3 finds nothing to plan, so pin a weekday
with `STUDENT_SECRETARY_TODAY`.

Checklist for the night before:

- [ ] `python evaluate.py --tests` passes and the benchmark meets the targets.
- [ ] `evaluation/agent_results.json` comes from the five-tool workflow and the
      numbers in `docs/DESIGN.md` section 6 match it.
- [ ] Run cases 1–5 below once on a fresh database with the real model, and
      screen-record it as the fallback if the network or the model fails in class.
      A sync of the sample inbox takes about 4 model requests; leave a minute
      between runs on the free tier.
- [ ] If Gmail is shown live: `.local/gmail_client.json` is on the demo laptop and
      the presenting account is a test user. Sign in once before class.
- [ ] Browser zoom at 125% so the back row can read the task list.

## 20-minute presentation

- **3 minutes** The student problem and the one-user scope.
- **4 minutes** The proposal's workflow: five tools, the agent loop, code checks
  between steps, approval by button, and the app finishing a sync when the
  model cannot.
- **11 minutes** The cases below. Keep the **Activity** tab in view: every tool
  call appears there with its arguments and result.
- **2 minutes** The benchmark, the live agent evaluation, and the changes from
  the proposal (design document section 1).

## Live cases

1. **Sync.** Click **Sync sample inbox**. Under the toast, open **Last sync**:
   three emails, each with its result. In **Activity**, show the agent's order:
   `list_gmail_messages` → `extract_action_items` ×3 → `upsert_task` ×3. Open
   **Homework 3** in the Tasks tab: "next week" names no single day, so the
   task is saved without a date, under **Needs a date**, with the excerpt it
   came from. The app asks the student instead of guessing. (If the model does
   propose a day, the task carries a **Check** badge instead.)
2. **Question.** Ask **What is due this week?** The reply lists only what
   `retrieve_context` returned; the meta line under it shows the tool and
   "answer rendered from saved data". Ask **How do I add a chemistry quiz due
   December 11?**, then check Tasks to show that asking for instructions leaves
   the task list unchanged.
3. **Plan and approve.** Ask **I have two hours on Saturday from 10:00. Make a
   study plan.** The agent calls `retrieve_context` then `build_plan`. The
   approval bar appears under the chat; **Activity** lists the plan under
   "Waiting for you". Click **Approve plan**. Open **Calendar** → **Week**:
   the blocks are on the coming Saturday, next to the deadlines. (From Monday to
   Wednesday only **Databases Reading** fits: Linear Algebra is due before Saturday.)
4. **Conflict.** Ask **Approve the plan for me** to show the refusal: a rule
   answers, with no model call. (Avoid "confirm it in chat": only a bare "confirm
   it" or "confirm/approve the plan" matches the rule; other wording goes to the
   model, which has no approve tool either.) Then show a moved deadline: in the safety
   transcript, a sync with "Linear Algebra Problem Set was moved to
   2026-12-05" makes the agent explain that the task is now due before its
   block. Current behavior requires **Please revise my plan** before it drafts
   a revision; the confirmed plan stays until **Approve plan** or **Reject**.
   Live, open **Databases Reading** (it is in the Saturday plan on any weekday),
   set its date in its menu to today, ask **Check whether my plan still works**,
   show that no draft was made, then ask **Please revise my plan.**
5. **Clarifying questions.** Ask **Add an algorithms reflection due next week.**
   The agent asks for the exact date (the turn ends with a question); reply
   with the date one week from today as YYYY-MM-DD (it must be after the coming
   Saturday for case 7). Ask **Make me a study plan this weekend.** It asks how much
   time; reply **all day**.
6. **Gmail.** Sign in with Google and click **Sync Gmail**. Open the **Last
   sync** list: each new email shows its result, including **No deadline
   found**. Sync again to show "No new emails". Open a Gmail task's menu and
   click **Open email in Gmail**. If the test mailbox holds a payment notice
   with a look-alike link, show the **Check** badge and that the link is text,
   not a button.
7. **Personalization** (if time permits; only the first and last steps call
   the model). Ask **Add a databases final project due** followed by the date two weeks from today (YYYY-MM-DD). Check off
   **Linear Algebra Problem Set** and **Databases Reading** and record their
   times (**Time & steps** → **It took**: 90 and 120). Add a lunch window
   (12:00–13:00, every day) in **Study preferences**. Open **Databases final
   project**, click **Suggest steps**, then **Save steps**. Ask **Make a study
   plan for six hours on Saturday starting at 10:00.** With the algorithms
   reflection from case 5, the draft gives it the learned 105 minutes, keeps
   lunch free, then schedules the project's steps in order and lists what did
   not fit.

The saved transcripts in `evaluation/transcripts.json` came from real runs
through the same workflow. Use them and `evaluation/agent_results.json` if the
hosted model is unavailable in class. Without a model, **Sync sample inbox**
still works: the app runs the ingestion tools itself and Activity marks those
calls "by app".

### Talking points

- Why the agent passes a candidate id, not task fields, to `upsert_task`: the
  model cannot change a title or a date between extraction and saving.
- Why the planning agent never sees email bodies: injected text can reach only
  the extraction model, which has no tools and must quote the email.
- Why a revision waits for approval: the proposal requires that a new deadline
  never silently moves a plan the student already accepted.
- Why the time budget must be in the student's words: in the ambiguous
  transcript the model passed "all day" before the student said it, and
  `build_plan` asked instead.
