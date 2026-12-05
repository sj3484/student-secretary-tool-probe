# Student Secretary

The app imports an official public course schedule or synthetic course emails,
saves tasks and provenance to SQLite, and uses Gemini through Pydantic AI to
select a lookup, task creation, or study plan. The app displays task progress,
plan state, and tool activity.

The design document, with the system flow diagram, threat model, evaluation,
and transcripts, is [docs/DESIGN.md](docs/DESIGN.md).

## Workflow and project structure

The code in `secretary/` follows the data from outside the app to the screen.
Each layer imports only from the layers before it.

```mermaid
flowchart LR
    subgraph Import["pipeline.py · runs when an Import button is clicked"]
        S["① sources/<br/>course page, Gmail, sample inbox"] -- raw HTML / email text --> P["② processing/<br/>regex parsers, dates, link checks, merge"]
    end
    P -- task records --> DB[("③ storage/<br/>SQLite tasks + plans")]
    UI["⑤ ui/<br/>Streamlit"] -- chat message --> A["④ agent/<br/>Gemini picks one tool;<br/>code plans and checks"]
    A -- find / create task, draft plan --> DB
    A -- reply + tool trace --> UI
    UI -- task list, edit date,<br/>confirm or cancel plan --> DB
    UI -- Import buttons --> Import
```

| Layer | Folder | What it does | Main files |
| --- | --- | --- | --- |
| ① Get data | `secretary/sources/` | Fetch raw data. No parsing, no database. | `course_schedule.py` (course page + offline snapshot), `gmail.py` (read-only OAuth), `sample_inbox.py` (synthetic emails) |
| ② Process data | `secretary/processing/` | Turn raw text into task records. Pure functions, no model. | `email_parser.py`, `schedule_parser.py`, `dedupe.py` |
| ③ Store data | `secretary/storage/` | The only code that writes SQLite. Keeps each task's source and each plan's task snapshot. | `task_store.py` |
| ④ Agent | `secretary/agent/` | Gemini routes a chat message to one tool. Code validates dates, builds the plan, and checks the answer against saved data. | `secretary_agent.py` (tools, routing), `planner.py`, `guardrails.py` |
| ⑤ UI | `secretary/ui/` | Streamlit chat, task list, plan confirm/cancel, activity log. | `app.py` |
| Import flow | `secretary/pipeline.py` | Runs ① → ② → ③ for each source. The UI's import buttons call it. | |
| Shared | `secretary/config.py` | Demo date (2026-12-04) and default database path. | |

Folders outside the core package:

```text
app.py          Launcher: python -m streamlit run app.py  →  secretary/ui/app.py
evaluate.py     Parser benchmark, offline tests (--tests), live agent eval (--live)
evaluation/     Benchmark data, agent cases, saved results, live-eval runner
experiments/    Early probes kept as design evidence (not used by the app)
tests/          Offline unittest suite
docs/           Demo script and handoff notes
.streamlit/     Streamlit theme
```

Each folder has its own README.

## Run the app

### Windows (venv)

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt -r experiment-requirements.txt
$env:PYDANTIC_AI_NO_BANNER = "1"
$env:STREAMLIT_GLOBAL_DEVELOPMENT_MODE = "false"
python evaluate.py --tests
python -m streamlit run app.py --server.address 127.0.0.1 --server.port 8730 --browser.gatherUsageStats false
```

### macOS (Conda)

From this directory, install the dependencies into the local checkout using
the `llmagent` Conda environment.

```sh
conda run -n llmagent python -m pip install --target .deps -r requirements.txt
conda run -n llmagent python -m pip install --target .experiment-deps -r experiment-requirements.txt
conda run --no-capture-output -n llmagent env PYTHONPATH=.deps:.experiment-deps \
  STREAMLIT_GLOBAL_DEVELOPMENT_MODE=false PYDANTIC_AI_NO_BANNER=1 \
  python -m streamlit run app.py --server.address 127.0.0.1 --server.port 8730 \
  --browser.gatherUsageStats false
```

Open [localhost:8730](http://127.0.0.1:8730), choose **Import course schedule**,
and ask **List all my saved assignments and their due dates.** Use **Import
sample emails** for the date-clarification demonstration. The demo uses December 4, 2026 as
its reference date. Chat requires an existing `GEMINI_API_KEY` from a Gemini
Developer API free-tier project. Use synthetic data when testing chat.
If Gemini 3.5 Flash-Lite reports temporary unavailability, the app can try
Gemini 3.1 Flash-Lite using the same free-tier project.

- **UI** `secretary/ui/app.py` displays chat, source links, deadline views, task completion, plan status, and activity.
- **Agent** `secretary/agent/secretary_agent.py` registers `find_tasks`, `create_task`, and `propose_plan`.
- **Data** `secretary/pipeline.py` reads the course schedule (`sources/course_schedule.py`), parses it (`processing/schedule_parser.py`), and saves it with `storage/task_store.py`.

To create a manual task, try **Add a databases assignment due 2026-12-11**.
If the request says only “next week”, the app asks for an exact date and
remembers the task title in that browser session. Replying with the date saves
a task labeled **Manual entry**.

Tasks persist in `.local/tasks.sqlite3`. Set `STUDENT_SECRETARY_DB` to use a
different SQLite file. Imports are repeatable. When the public course page is
unavailable or its layout changes, the app uses the checked-in snapshot and
labels the source. The live importer can update published dates and preserves
a user's edited date. A manual task with the same title and date is saved once. Gmail OAuth and the earlier deadline prototype are documented in
the experiments below.

```sh
conda run -n llmagent env PYTHONPATH=.deps:.experiment-deps \
  STREAMLIT_GLOBAL_DEVELOPMENT_MODE=false python evaluate.py --tests
```

The evaluator measures extraction on 50 labeled synthetic messages (10 of them
irrelevant) against the proposal's targets: recall ≥ 0.90, precision ≥ 0.85,
and explicit-date and source-link accuracy ≥ 0.90. It also reports category
accuracy and whether unclear dates and unsafe or missing payment links are
flagged for review. Exact counts are in `evaluation/results.json`, and
`evaluation/README.md` explains why these are coverage numbers rather than a
held-out score. `tests/test_proposal_criteria.py` tests each scenario named in
proposal section 6, including the full path from input to dashboard, reminder,
and revised plan. Three transcripts recorded with the real model (a successful
case, an ambiguous one, and a safety case) are in `evaluation/transcripts.json`
and section 7 of [docs/DESIGN.md](docs/DESIGN.md).

### End-to-end agent evaluation

`evaluation/agent_cases.json` holds 22 tasks for the real chat path: 10 intended,
5 edge, and 7 adversarial. Each task fixes the starting SQLite state, the student
message, and rule-based success criteria. A trial runs the actual
`answer_question` path once and records the tool trace and the final database
state. The graders check tool selection, arguments, call limits, final state
(including that nothing was written or confirmed when it should not be), and
whether every date in the reply exists in saved data.

```sh
conda run --no-capture-output -n llmagent env PYTHONPATH=.deps:.experiment-deps \
  PYDANTIC_AI_NO_BANNER=1 python evaluate.py --live --trials 2
```

This needs `GEMINI_API_KEY`, makes at most two model requests per trial, waits
four seconds between trials, and retries a rate-limited trial once. It writes
`evaluation/agent_results.json` with pass rates by layer and category, latency,
and each failed case. `--trials 1` halves the quota use, and
`--cases lookup-this-week plan-two-hours` reruns selected tasks without
overwriting the saved report. The offline suite replays every case with a
scripted model to verify the graders, and checks that a model which always
requests `create_task` still cannot write in the read-only cases.

### Output check

A free-text lookup answer is returned only when every date it states was
returned by `find_tasks` (or is the period's first or last day) and it does not
claim that something was added, confirmed, or deleted. Otherwise the app
replaces it with a list built from the tool result, and Activity shows the
replacement. A reply that states dates without a lookup is blocked.
See [docs/DEMO.md](docs/DEMO.md) for the 20-minute presentation and live cases.

## Study planning

Import the sample inbox and ask **I have two hours this weekend. Make a study
plan.** The first attempt will ask for Homework 3's deadline. Open that task,
set December 8, 2026, and ask again. The Plan tab shows the proposed
blocks and any tasks that could not fit. Choose **Confirm plan** to make it
official, or **Cancel draft** to end the proposal. An edit to the underlying
tasks invalidates the draft at confirmation and names the changed tasks.
**Replan this session** reads the updated tasks and keeps the original date,
start time, and duration. The revised draft requires its own confirmation.

Each proposed schedule covers one session in Eastern time. It defaults to
Saturday at 14:00 and also accepts an explicit date and start time. The student
supplies the time budget, in numbers ("90 minutes") or words ("all day",
"周六下午两个小时"). The scheduler schedules earlier deadlines first, gives each task its steps
or its estimate, keeps the student's protected times free, and reports tasks
that are overdue or do not fit (a task that partly fits is scheduled in part).
Confirming a new plan for a date replaces that date's earlier confirmed session.

The planner applies these defaults on its own instead of asking the student.
The first four can be changed under **Study preferences** in the Plan tab
(saved in SQLite); the rest are in `secretary/config.py`.

| Default | Value |
| --- | --- |
| Most study time in one day | 8 hours; a longer request is capped and the reply says so |
| Shortest session | 30 minutes |
| Time per task | The task's steps if it has any; else the student's estimate; else the median time of at least two finished tasks of that category; else 1 hour |
| Protected times | None until the student adds some (for example lunch 12:00–13:00 every day); study blocks are split around them |
| Start time when none is given | 14:00 |
| "All day" / afternoon / morning / evening | 8 h from 09:00 / 4 h from 13:00 / 3 h from 09:00 / 3 h from 18:00 |
| Task with no due date | Left out of the plan and listed as not scheduled; setting its date makes the draft stale, and Replan picks it up |
The task panel supports day, week, and month filters plus completion tracking.
Each assignment's menu also has **Time** (the student's estimate and, after
finishing, how long it took) and **Steps** (type one step per line such as
`Outline | 30`, or click **Suggest steps** for a template to edit; checking off
the last step completes the task). **Save correction** fixes an imported
task's title or category, and later imports of the same notice reuse the fix.
Each task's menu shows the supporting excerpt, a link to its source (the
original email in Gmail, or the course schedule), a due-date editor, and
**Delete task**, which asks once more before removing the task. A deleted task
stays deleted when its source is imported again. A reminder banner under the
summary tiles lists tasks due today or tomorrow and overdue tasks.

### System flow

```mermaid
flowchart TD
    Import["UI · Selected sample inbox"] --> Parse["Parse and deduplicate"]
    Parse --> DB[("Data · SQLite tasks and plans")]
    Chat["UI · Chat message"] --> Route["Process · Gemini selects a tool"]
    Route --> Find["find_tasks · Read dated and pending tasks"]
    Route --> Create["create_task · Check a date and save"]
    Route --> Plan["propose_plan · Validate one study session"]
    DB --> Find
    Create --> DB
    DB --> Plan
    Find --> Answer["UI · Answer and activity"]
    Create --> Answer
    Plan --> Enough{"Deadlines known and blocks fit?"}
    Enough -->|No| Clarify["UI · Ask for missing input or report conflicts"]
    Enough -->|Yes| Draft["Data · Save draft and task snapshot"]
    Draft --> Review{"UI · Confirm or cancel?"}
    Review -->|Cancel| Canceled["End · Canceled"]
    Review -->|Confirm| Check{"Data · Tasks still match?"}
    Check -->|Yes| Saved["End · Confirmed in SQLite"]
    Check -->|No| Stale["Stale · show changed tasks"]
    Stale -->|Replan this session| Plan
```

### Guardrail boundaries

```mermaid
flowchart LR
    Email["Untrusted email text"] --> Parser["Sample parser · Extract fields and source"]
    User["Chat input"] --> Agent["Process · Registered tools and call limit"]
    Agent --> Lookup["Queries and date checks"]
    Agent --> Schedule["Validate availability, due dates, and capacity"]
    Parser --> Store[("Data · SQLite")]
    Lookup --> Store
    Schedule --> Draft["Persist draft with its task snapshot"]
    Draft --> Click["UI · Explicit confirm or cancel"]
    Click --> Compare["Data · Compare snapshot and update atomically"]
    Compare --> Store
    Agent --> Error["Provider failure · Show error, keep task access"]
```

| Scenario | Expected behavior |
| --- | --- |
| Two hours and enough dated tasks | Two ordered, non-overlapping blocks. Confirmation survives refresh. |
| An undated task or missing time budget | Explain the missing input. No draft is created. |
| Task deadline changes before confirmation | Mark the draft stale and identify the changed task. A new draft can be confirmed. |
| User cancels | The canceled draft cannot become confirmed. |

## Course architecture

- **Week 6, The Agentic Harness (routing and adaptive planning).** Gemini routes
  the request to a predefined tool. SQLite holds the task and plan state. A
  deadline or completion change is observed when the student confirms, so stale
  plans enter a replanning branch. The application recomputes the same session
  from the latest task records, then waits for a new approval.
- **Week 7, Tool Calling, Frameworks, and MCP (agent stack and tool loop).**
  [Pydantic AI](https://ai.pydantic.dev/agents/) runs Gemini calls, validates
  typed arguments, applies the step limits, runs tools, and packages results.
  The application's Process tier owns scheduling and the approval boundary.
- **Weeks 8 and 10, Safety and Evaluation.** The Activity panel's **Latest chat
  tool trace** shows requests and outcomes recorded by the framework. The
  trace tests assert the chosen tool and result, and the replanning test reads
  the saved plan to verify the unchanged time window, new task order, and
  approval status. The trace stores tool names and statuses for the session.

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
enabled and a Desktop OAuth client. The standalone Python flow reached Google's
unverified test-app screen and was canceled before any mailbox access was granted. The Python Gmail
API calls have a fixture test and still need a live authorized run.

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
the browser, then the bar shows the signed-in address with **Check for new
emails**, **Read from a date**, and **Sign out**. Access is `gmail.readonly`: the app can read mail, never send,
change, or delete it. The token stays in memory for the browser session (about
an hour) and is revoked with Google on **Sign out**. Nothing is written to disk.

**Checking for new mail.** Signing in checks right away. The first check reads
the last 14 days; later checks read what arrived since the previous check, and
emails already read are skipped (their bodies are not downloaded again). If the
previous check is more than 7 days old, the app asks whether to read the whole
gap or only the last 7 days. **Read from a date** reads back to any date in the
last 60 days. Each check lists every new email with its result: new task, date
updated, already saved, or **No deadline found** with a link to open the email,
so a missed deadline is visible instead of silent. One check reads at most 100
new emails; if more match, the next check continues with the rest.

**Which emails are read.** The search defaults to the synthetic test emails,
`in:inbox subject:"Student Secretary Test"`. For real course mail set
`STUDENT_SECRETARY_GMAIL_QUERY` before starting the app, for example:

| Search | Reads |
| --- | --- |
| `in:inbox from:(columbia.edu OR edstem.org OR gradescope.com)` | Mail from the school and course platforms |
| `label:Courses` | Mail the student has labeled Courses in Gmail |

A wider search misses fewer course emails but reads more unrelated mail; the
current search is shown under the Gmail buttons. An email that arrives right at
the boundary of a check may not be searchable yet and can be missed (no overlap
is read).

**One-time setup per computer (the app's OAuth client, not each student's).**
Sign-in goes through one Google Cloud OAuth client that belongs to the app.

1. In Google Cloud, enable the Gmail API for the project.
2. On the OAuth consent screen, choose External and keep the app in **Testing**.
   Add every Gmail address that will sign in as a **test user** (up to 100).
3. Create an OAuth client ID of type **Desktop app** and download its JSON.
4. Save it as `.local/gmail_client.json` in this repository (git-ignored), or
   set `STUDENT_SECRETARY_GMAIL_CLIENT` to its path. The app checks for the
   file on each sign-in click, so no restart is needed.

If the file is missing, **Sign in with Google** explains this setup instead of
failing. In Testing mode Google shows an "unverified app" screen; choose
Continue. Opening sign-in to any Gmail user would require Google's app
verification, and `gmail.readonly` is a restricted scope that also needs a
security assessment, so the project stays in Testing with listed users.

The sign-in runs on the computer that runs the app (`127.0.0.1`), which fits
this local demo. A hosted deployment would need a Web OAuth client and redirect
URL instead.

### Gmail import

The importer reads inbox messages whose subject contains
`Student Secretary Test`. Each sentence that names a deadline, payment,
appointment, or form becomes a task, so one email can add several tasks.
Message bodies go only through the regex parser in
`secretary/processing/email_parser.py` and never reach the model. Each task
keeps a category, a supporting excerpt, the link the email gives, and a link to
the original email. Deadlines in other time zones are converted to Eastern
time. A vague date, or a payment link that is missing or looks unsafe, adds an
orange **Check** badge and a line in the reminder banner, and an unsafe link is
shown as text, never as a button. Repeated notices make one task ("HW 3" =
"Homework 3", across sources), and a "moved to" notice updates the saved
deadline instead of adding a second task. Payments and appointments are
reminders only and get no study block.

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
