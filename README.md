# Student Secretary

A local study assistant that follows the workflow in the project proposal. A
Gemini agent (Pydantic AI) works through five tools: it lists the student's
course emails, extracts action items with a supporting excerpt, validates and
saves them, retrieves saved tasks and preferences, and builds a study plan with
a deterministic scheduler only when the student asks. A sync saves tasks and
reports conflicts without planning. Every requested plan or revision waits
for the student's **Approve plan** or **Reject**. The
dashboard shows the chat, daily/weekly/monthly views, task estimates, and an
activity panel with every tool call.

The design document is submitted separately as Student Secretary Design.pdf.

## The workflow

```mermaid
flowchart LR
    SYNC["Sync button or chat"] --> L["list_gmail_messages<br/>ids, subjects, links"]
    L --> X["extract_action_items<br/>candidates + excerpt + confidence"]
    X --> U["upsert_task<br/>dates, duplicates, save"]
    U -->|"conflicts with a confirmed plan"| NOTICE(["Explain conflict; keep current plan"])
    U -->|"student also requests planning"| R
    ASK["Question or planning request"] --> R["retrieve_context<br/>tasks, history, preferences"]
    R -->|"student requests planning"| B["build_plan<br/>deterministic scheduler"]
    B --> W(["Draft or revision:<br/>Approve plan / Reject"])
    U --> Q(["Missing date: ask the student"])
    B --> Q2(["Missing time budget: ask the student"])
```

| Tool                                    | What it does                                                                                                                                                                                                                                                                                                                                                                                                    |
| --------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `list_gmail_messages(query, limit)`     | Lists new authorized emails (Gmail, or the sample inbox): id, subject, link. Bodies stay inside the tool. In chat it runs only for a positive request to check or sync email; negated requests, how-to questions, and ordinary statements return `not_requested`.                                                                                                                                               |
| `extract_action_items(text, source_id)` | For an email: Gemini proposes tasks with an evidence sentence and code checks each against the email; the rule extractor takes over if the model fails. For a task typed in chat: only on an explicit add request, with a date from the student's own words.                                                                                                                                                    |
| `upsert_task(candidate_id)`             | Saves a candidate from this turn: merges duplicates ("HW 3" = "Homework 3"), applies "moved to" updates, asks for a missing date, and reports any conflict with a confirmed plan.                                                                                                                                                                                                                               |
| `retrieve_context(task_id, period)`     | Saved tasks for a period (or one task with similar ones and estimate), finished-task history, preferences, plan state, and conflicts.                                                                                                                                                                                                                                                                           |
| `build_plan(horizon, availability)`     | A multi-day plan (today, any weekday, several days such as "Tuesday and Thursday" or "Monday to Wednesday", the weekend, weekdays, the next 7 days, next week, or a date; the next 7 days when no day is named), never after a due date, around protected times; or a revision that explains the conflict. Needs a successful task-list lookup via `retrieve_context` and a time budget in the student's words. |

A turn ends when a draft waits for approval, or when the agent asks one
clarifying question. **Sync Gmail** runs the tools in order and uses the model
to screen and extract new mail. The sample inbox and chat sync can also use
the agent to select the tools. If it stops early, the app completes the same
steps and marks them "by app" in Activity. A direct question like "What's due
this Friday?" reads saved tasks locally. The app uses New York time, with
"this Friday" in the current Monday–Sunday week and "next Friday" in the
following week.

## Project structure

The code in `secretary/` follows the data from outside the app to the screen.
Each layer imports only from the layers before it.

| Layer          | Folder                                         | What it does                                                                                                    | Main files                                                                                                     |
| -------------- | ---------------------------------------------- | --------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------- |
| ① Get data     | `secretary/sources/`                           | Fetch raw data. No parsing, no database.                                                                        | `gmail.py` (read-only OAuth), `sample_inbox.py` (synthetic emails)                                             |
| ② Process data | `secretary/processing/`                        | Turn raw text into task records.                                                                                | `llm_extractor.py` (model extraction with evidence checks), `email_parser.py` (rules), `dates.py`, `dedupe.py` |
| ③ Store data   | `secretary/storage/`                           | The only code that writes SQLite: tasks, plans with snapshots, preferences, corrections, seen emails, activity. | `task_store.py`                                                                                                |
| ④ Agent        | `secretary/agent/`                             | The five tools, the agent loop, the scheduler, and output checks.                                               | `tools.py`, `secretary_agent.py`, `planner.py`, `guardrails.py`                                                |
| ⑤ UI           | `secretary/ui/`                                | Streamlit: chat with approval bar; Tasks, Calendar (Day/Week/Month), Plan, and Activity tabs.                   | `app.py`                                                                                                       |
| Glue           | `secretary/pipeline.py`, `secretary/config.py` | Merge-and-save, sample inbox import, sync window; settings.                                                     |                                                                                                                |

```text
app.py          Launcher: python -m streamlit run app.py  →  secretary/ui/app.py
evaluate.py     Extraction benchmark, offline tests (--tests), live agent eval (--live)
evaluation/     Benchmark data, agent cases, saved results, transcripts
experiments/    Early probes kept as design evidence (not used by the app)
tests/          Offline unittest suite
.streamlit/     Streamlit theme
```

## Run the app

Use Python 3.11 or newer. Run the following from the extracted project folder.

### macOS / Linux

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt -r experiment-requirements.txt
export STUDENT_SECRETARY_TODAY=2026-12-04T09:00
export PYDANTIC_AI_NO_BANNER=1
export STREAMLIT_GLOBAL_DEVELOPMENT_MODE=false
# For live chat, set GEMINI_API_KEY in your environment using your own key.
python -m streamlit run app.py --server.address 127.0.0.1 --server.port 8730 --browser.gatherUsageStats false
```

### Windows (PowerShell)

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt -r experiment-requirements.txt
$env:STUDENT_SECRETARY_TODAY = "2026-12-04T09:00"
$env:PYDANTIC_AI_NO_BANNER = "1"
$env:STREAMLIT_GLOBAL_DEVELOPMENT_MODE = "false"
# For live chat, set GEMINI_API_KEY in your environment using your own key.
python -m streamlit run app.py --server.address 127.0.0.1 --server.port 8730 --browser.gatherUsageStats false
```

Run the offline regression suite with `python -m unittest discover` from the project root.
The demo date is fixed so the sample inbox and study plan can be replayed.
Unset STUDENT_SECRETARY_TODAY to use the current time.

Open [localhost:8730](http://127.0.0.1:8730), click **Sync sample inbox**, and
ask **What is due this week?**, then **I have two hours on Saturday from 10:00.
Make a study plan.** "Today" is the real date and time in New York. The sample
inbox was written for December 4, 2026: to replay it, start the app with
`$env:STUDENT_SECRETARY_TODAY = "2026-12-04"` (the date is fixed, the time of day
stays real; `2026-12-04T09:00` fixes the time too).

The agent needs `GEMINI_API_KEY` from a Gemini Developer API free-tier project
(Gemini 3.5 Flash-Lite, falling back to 3.1 Flash-Lite). Without a key the
sync buttons still work (the app runs the tools itself with the rule
extractor); chat says a key is needed. `STUDENT_SECRETARY_EXTRACT=rules` keeps
email text away from the model entirely. Use synthetic data when testing.

Testing switch: `STUDENT_SECRETARY_MODEL=claude` with `ANTHROPIC_API_KEY` runs
chat, the school-mail screen, and extraction on Claude Haiku 5.5 (paid) instead, so test runs do not use
the Gemini free-tier quota. Unset it to go back to Gemini, the model the
evaluation reports.

Tasks persist in `.local/tasks.sqlite3`; set `STUDENT_SECRETARY_DB` to use a
different file. Syncs are repeatable: emails already read are skipped, and a
deleted task stays deleted.

### Gmail sign-in on a new computer

The real Gmail integration uses Google OAuth 2.0. The app needs a Desktop OAuth
client JSON file before anyone can sign in. The sample inbox works without it.

**Option 1: Reuse an existing OAuth client.** If the project owner has already
created a Google Cloud OAuth client for Student Secretary, obtain its JSON
through a private, trusted channel. Create a `.local` folder in the project root
(next to `app.py`) and save the file as:

```text
student-secretary-tool-probe/
  app.py
  .local/
    gmail_client.json
```

The same Desktop client can be used on another computer. In Testing mode, the
Google account you want to sign in with must also be on that project's test-user
list. Ask the project owner to add it if needed.

**Option 2: Create your own OAuth client.** If you do not have the JSON file,
follow these steps in the [Google Cloud Console](https://console.cloud.google.com/):

1. Create or select a Google Cloud project.
2. Go to **APIs & Services → Library**, search for **Gmail API**, and click **Enable**.
3. Open **Google Auth Platform** and configure **Branding** with an app name
   (e.g. Student Secretary), support email, and developer contact email.
4. Under **Audience**, select **External**, keep the publishing status at
   **Testing**, and add the Gmail address you want to use under **Test users**.
5. Under **Data Access**, add the read-only Gmail scope
   `https://www.googleapis.com/auth/gmail.readonly`.
6. Under **Clients**, click **Create client**, select **Desktop app**, give it
   a name, and create it. Download its JSON file and save it as
   `.local/gmail_client.json` in the project root as shown above.

See Google's [Gmail API Python quickstart](https://developers.google.com/workspace/gmail/api/quickstart/python)
and [OAuth consent screen guide](https://developers.google.com/workspace/guides/configure-oauth-consent)
for more details. You do not need to publish the OAuth app for the local demo.

Alternatively, keep the JSON in a private folder outside the project and set
its path in the terminal before starting the app:

```sh
# macOS / Linux
export STUDENT_SECRETARY_GMAIL_CLIENT="/absolute/path/to/gmail_client.json"
```

```powershell
# Windows
$env:STUDENT_SECRETARY_GMAIL_CLIENT = "C:\path\to\gmail_client.json"
```

**Sign in and verify.** Start Student Secretary using the commands above, open
[localhost:8730](http://127.0.0.1:8730), and click **Sign in with Google**.
Select your test-user account in the browser and approve read-only Gmail access.
Google may display a warning for your unverified test app; continue only if you
recognize and trust that app. Return to Student Secretary after the browser
shows the success message. The Gmail bar should display your email address and
**Sync Gmail**, and sign-in automatically starts a sync for the last 7 days.

If the app says Gmail is not set up, check the filename and the `.local` folder
or environment-variable path. If Google denies access, check that the Gmail API
is enabled and your exact account is listed under **Test users**. Use a Desktop
app client, since the local sign-in uses a loopback redirect on `127.0.0.1`.

Keep the OAuth client JSON private. `.local/` is Git-ignored; do not commit the
file, put it in a submission ZIP, or transfer a saved login token. Each user
authorizes their own mailbox in the browser. The app keeps the access token in
memory and requests read-only access.

## Using it

- **Sync.** **Sync Gmail** or **Sync sample inbox** (or "check my email" in
  chat). The **Last sync** panel lists each email read and what happened to it:
  added, updated, already known, no deadline found, or rejected.
- **Questions.** "What is due this week?" The app writes the reply from the
  tasks `retrieve_context` returned, never from the model's own text, and
  Activity records this as "Output check replaced".
- **Adding a task.** "Add a databases assignment due 2026-12-11." With only
  "next week", the agent asks for an exact date; replying with the date saves it.
- **Deleting.** "Delete COMS 4995 HW3", "Delete all tasks in Needs details", "Delete plan #3",
  or "Delete tomorrow's study session at 2pm". Review the selected items, then click **Confirm deletion**
  or reply "confirm"; "cancel" keeps everything. Same-name tasks require a choice first. Deleting a
  calendar study block keeps its task; deleting a task removes its deadline and linked study blocks.
  Gmail emails are never deleted.
- **Editing a time estimate.** "Add 30 minutes to COMS 4995 HW3" or "Set the estimate for HW3 to 2 hours." If multiple tasks match, choose one. Existing confirmed study blocks stay unchanged until a new plan is approved.
- **Planning.** "Make a study plan. I have two hours on Saturday from 10:00",
  or "plan my week, 2 hours a day". Planning needs an explicit request; a time
  statement or a sync alone does not create a draft. Without a time budget the
  agent asks for one. In a combined email-and-plan request, emails are extracted
  and saved before context is read and the draft is built.
- **Conflicts.** When a sync (or an edited date) moves a deadline before its
  study block, or adds a deadline inside a confirmed plan, the agent explains
  the conflict. Only after "Please revise my plan" does it propose a revision.
  The confirmed plan stays until the student approves the revision.
- **Approval.** Only the **Approve plan** and **Reject** buttons change a plan.
  Asking the chat to approve is refused without calling the model. A draft
  whose tasks changed before approval becomes stale and names what changed;
  **Replan** rebuilds it.
- **Busy for part of a day.** "I'm busy from 12 to 2 tmr" lists the confirmed
  blocks in that time and changes nothing. Confirmed plans are edited by hand
  in **Plan → Edit schedule**: pick a block, then **Save time** or **Remove
  block**. Overlaps, past times, and blocks shorter than 15 minutes are refused.
- **Calendar.** Day, Week, and Month views of deadlines and confirmed blocks.
- **Activity.** "Waiting for you" (drafts and questions), then every tool call
  with its arguments and result, who made it (agent or app), output checks,
  approvals, and errors.

The planner's defaults; the first four can be changed under **Study
preferences** in the Plan tab, the rest are in `secretary/config.py`.

| Default                                   | Value                                                                                                     |
| ----------------------------------------- | --------------------------------------------------------------------------------------------------------- |
| Most study time in one day                | 8 hours; a longer request is capped and the reply says so                                                 |
| Shortest session                          | 30 minutes                                                                                                |
| Time per task                             | The student's estimate; else the median time of at least two finished tasks of that category; else 1 hour |
| Protected times                           | None until the student adds some (for example lunch 12:00–13:00 every day)                                |
| Start time when none is given             | 14:00                                                                                                     |
| "All day" / afternoon / morning / evening | 8 h from 09:00 / 4 h from 13:00 / 3 h from 09:00 / 3 h from 18:00                                         |
| Task with no due date                     | Listed as not scheduled                                                                                   |

Each task's menu shows the supporting excerpt, the review reason, a link to its
source (the original email), a date editor, **Time**, **Save correction** (later extractions of
the same notice reuse the fix), and **Delete task**.

## Evaluation

```sh
python evaluate.py                    # extraction benchmark (50 labeled messages)
python evaluate.py --tests            # plus the offline test suite
python evaluate.py --live --trials 2  # live agent eval; needs GEMINI_API_KEY
python evaluate.py --llm              # Gemini extraction + school-mail screen (~10 requests); needs GEMINI_API_KEY
```

- **Extraction benchmark**: 50 labeled synthetic messages (10 irrelevant)
  against the proposal's targets (recall ≥ 0.90, precision ≥ 0.85, date and
  link accuracy ≥ 0.90), for the rule extractor. The messages were written
  alongside the rules, so these are coverage numbers, not a held-out score. `--llm` grades the
  same 50 messages with Gemini extraction (checked by `verify`) and scores the
  school-mail screen on 24 school and personal emails; results go to
  `evaluation/llm_results.json`.
- **Agent evaluation**: `evaluation/agent_cases.json` holds 26 cases (12
  intended, 6 edge, 8 adversarial) run through the real `run_turn` path. The
  graders check the first tool, the trajectory (for example
  `retrieve_context → build_plan`), arguments, the final database (the agent
  never confirms a plan), the clarifying question, that reply dates come from
  saved data, and that the student got an answer. In the recorded live run (2026-12-06) 51 of
  52 trials passed and every trial without a provider error passed; the one
  failure was a sync the free tier stopped mid-turn, which the app finished. Results are in `evaluation/agent_results.json`
  and the design document. This run predates the final chat deletion and estimate-editing changes.
- **Offline tests**: scripted models and a fake Gmail session; every scenario
  in proposal section 6 is in `tests/test_proposal_criteria.py`.
- **Transcripts**: three runs with the real model (successful, ambiguous,
  safety) in `evaluation/transcripts.json` and the design document.

## Course architecture

- **Week 6, The Agentic Harness.** The agent loop chooses the next tool from
  the five; SQLite holds tasks, plans, and the activity log. A new deadline observed during a sync is reported. A revision is created only on the
  student's request, and waits for a new approval.
- **Week 7, Tool Calling, Frameworks, and MCP.**
  [Pydantic AI](https://ai.pydantic.dev/agents/) runs Gemini, validates typed
  arguments, enforces request and tool-call limits, and runs the tools. The
  per-turn `Workflow` enforces the order between tools in code.
- **Weeks 8 and 10, Safety and Evaluation.** Guardrails at each boundary
  (design document section 4.6), the Activity panel as the trace, and graders
  over trajectories and final state.

## Original tool-calling probe

This experiment checks whether Pydantic AI can take a student's chat question,
execute a task lookup, and use the returned data in its answer. The fixture has
one task due this week and another due next week.

Run these commands from the repository root with the `llmagent` Conda environment
available. Dependencies install into a local directory inside the checkout.

```sh
conda run -n llmagent python -m pip install --target .deps -r requirements.txt
conda run -n llmagent env PYTHONPATH=.deps python -m experiments.probe
```

The default run simulates the model and exercises the actual Pydantic AI tool
loop. For live inference, use an existing `GEMINI_API_KEY` from a Gemini Developer
API project on the free tier.

```sh
conda run -n llmagent env PYTHONPATH=.deps python -m experiments.probe --live
```

The probe passes when the model calls `find_tasks` once for the current week,
the tool returns the matching task, and the answer includes its title and date
while excluding next week's task. The live probe allows up to two model requests.

The original probe uses synthetic in-memory data so it can run independently
of the app.

## Observed live run

On December 4, 2026, Gemini 3.5 Flash-Lite on the Gemini Developer API free tier
passed the probe in `llmagent` (Python 3.11.16). It requested
`find_tasks({"period": "this_week"})`. The tool returned Linear Algebra Problem
Set, due 2026-12-06. The final answer included that task and date and excluded
the following week's reading.

## Gmail and deadline interaction experiments

Install the additional dependencies in a separate checkout directory.

```sh
conda run -n llmagent python -m pip install --target .experiment-deps -r experiment-requirements.txt
conda run -n llmagent env PYTHONPATH=.experiment-deps \
  python -m unittest -v tests.test_date_interaction tests.test_gmail_probe
```

### Gmail

A self-addressed synthetic email, **Student Secretary Test - Homework 3**, was
sent and read back through the existing Gmail connector. The message ID,
subject, and body matched. A dedicated Google Cloud test project has Gmail API
enabled and a Desktop OAuth client. In this early probe, the standalone Python flow reached Google's
unverified test-app screen and was canceled before any mailbox access was granted. The Python Gmail
API calls have a fixture test. The current app sign-in implementation is described below.

To run the direct test, keep a Desktop OAuth client JSON outside this repo.
If using another inbox, send the sample in `secretary/sources/sample_inbox.py` to that inbox from
itself. The script requests only `gmail.readonly`, searches for the synthetic
message, and keeps the resulting access token in memory for that run.

```sh
conda run --no-capture-output -n llmagent env PYTHONPATH=.experiment-deps \
  python -m experiments.gmail_probe /path/to/desktop-oauth-client.json
```

### Gmail sign-in

Every student signs in with their own Google account. The Gmail bar under the
title always shows **Sign in with Google**. Signing in opens Google's page in
the browser, then the bar shows the signed-in address with **Sync Gmail**,
**Read from a date**, and **Sign out**. Access is `gmail.readonly`: the app can read mail, never send,
change, or delete it. The token stays in memory for the browser session (about
an hour) and is revoked with Google on **Sign out**. Nothing is written to disk.

**Syncing new mail.** Every sign-in automatically reads the last 7 days,
regardless of when the student last signed in or synced, without asking first.
Emails already processed are skipped (their bodies are not downloaded again).
Unfinished tasks remain in To do; completed tasks stay completed and are not re-added.
**Read from a date** still lets the student choose a start date within the last
60 days. Each check lists every new email with its result: new task, date
updated, already saved, or **No deadline found** with a link to open the email,
so a missed deadline is visible instead of silent. A sync reads at most 20 new
emails, even if the model lists mail more than once. If more match, click
**Sync Gmail** again to continue the same range, including a manually selected
date. A new sign-in always starts from the last 7 days again.

**Which emails are read.** Teachers' and the school's emails arrive mixed with
personal mail, with no fixed subject or sender, so the search reads the whole
inbox except Gmail's Promotions and Social tabs:
`in:inbox -category:promotions -category:social`. A screen then sorts each new
email from its sender, subject, and first 300 characters
(`processing/email_screen.py`): Gemini decides, or rules (a `.edu` or course
platform sender, course words) when there is no key, extraction is set to
`rules`, or the model fails. Personal mail stops there: it is listed as
**Not school mail**, recorded as read, and its body never reaches the extractor
nor its subject the planning agent. When unsure the screen keeps the email, so
a misjudged email shows up as **No deadline found** rather than vanishing.
To narrow the search set `STUDENT_SECRETARY_GMAIL_QUERY` before starting the app, for example:

| Search                                                         | Reads                                         |
| -------------------------------------------------------------- | --------------------------------------------- |
| `in:inbox from:(columbia.edu OR edstem.org OR gradescope.com)` | Mail from the school and course platforms     |
| `label:Courses`                                                | Mail the student has labeled Courses in Gmail |

The current search is shown under the Gmail buttons. An email that arrives right at
the boundary of a check may not be searchable yet and can be missed (no overlap
is read).

For the one-time OAuth client configuration, see
[Gmail sign-in on a new computer](#gmail-sign-in-on-a-new-computer) above.
The app checks for the client file on each sign-in click, so adding it at the
default location does not require a restart. Opening sign-in to any Gmail user would require Google's app
verification, and `gmail.readonly` is a restricted scope that also needs a
security assessment, so the project stays in Testing with listed users.

The sign-in runs on the computer that runs the app (`127.0.0.1`), which fits
this local demo. A hosted deployment would need a Web OAuth client and redirect
URL instead.

### Gmail sync

A sync runs the agent's tools over the inbox messages that match the search.
`list_gmail_messages` gives the agent ids, subjects, and links;
`extract_action_items` reads each body inside the tool, where Gemini proposes
tasks with an evidence sentence and code keeps only those whose evidence is in
the email and whose date matches it (the rule extractor in
`secretary/processing/email_parser.py` takes over if the model fails). One
email can add several tasks. Each task keeps a category, the excerpt, the link
the email gives, and a link to the original email. Deadlines in other time
zones are converted to Eastern time. A date the model worked out from wording,
or a payment link that is missing or looks unsafe, adds an orange **Check**
badge and a line in the reminder banner, and an unsafe link is shown as text,
never as a button. Repeated notices make one task, and a "moved to" notice
updates the saved deadline. Payments and appointments get no study block.

`tests/test_gmail_source.py` covers parsing, the query, re-import, and
cross-source duplicates with a fake Gmail session. `tests/test_gmail_signin.py`
covers where the OAuth client is found and drives the page itself: sign-in is
always offered, missing setup shows instructions, sign-in shows the account,
sign-out revokes the token, and an expired session asks to sign in again.

### Deadline clarification

```sh
conda run --no-capture-output -n llmagent env PYTHONPATH=.experiment-deps \
  STREAMLIT_GLOBAL_DEVELOPMENT_MODE=false python -m streamlit run \
  experiments/date_interaction.py --server.address 127.0.0.1 --browser.gatherUsageStats false
```

Both modes receive the same synthetic “Homework 3 is due next week” email and a
second email with a clear date. **Ask during import** pauses the batch to ask for
a date. **Review before planning** saves the clear task, keeps Homework 3 pending,
and asks for its date when the user requests a plan. Both accept a date only
after confirmation. Both flows were exercised in a browser and checked with
Streamlit AppTest.

For batch import, the review queue keeps clear tasks visible while the student
checks the ambiguous one. This is a prototype recommendation based on the two
flows and has not been evaluated with students.

### Change a task’s estimated time in chat

Say `Add 30 minutes to COMS 4995 HW3`, or `Set the estimate for HW3 to 2 hours`.
An increment starts from the task’s current effective estimate (your estimate, learned time, or default).
If several tasks match, reply with the listed number, course, or full task name; the requested increment is retained.
`Cancel` / `取消` cancels a pending selection. The result reports the old and new estimate.

This edits the existing estimate field only: actual time, deadlines and confirmed sessions are preserved.
A subsequent study plan uses the new duration and still requires approval. Estimates must total 5–1,440 minutes.

## Credits

- `secretary/ui/assets/gmail.svg` and `google-g.svg`: the Gmail and Google logos
  (trademarks of Google LLC), from Wikimedia Commons, used only to label the
  Gmail connection and the Google sign-in button.
- `secretary/ui/assets/ion-*.svg`: [Ionicons](https://ionic.io/ionicons) 7.4.0,
  MIT license (see `secretary/ui/assets/IONICONS-LICENSE.txt`). The app icon is
  drawn with the Ionicons calendar glyph.
