# HANDOFF · Student Secretary (evening of 2026-12-05)

COMS 4995-15 Designing LLM Agents final project. This file is for whoever (person or agent) picks the work up: where things stand, how to run it on Windows, and what to do next, in order.

## Dates

- **12/7: groups are drawn at random to present in class**; the rest present on 12/14. Prepare as if presenting on Monday.
- Final code and design document are due before 12/14.

## Current state

- Repository: https://github.com/sj3484/student-secretary-tool-probe
- Working branch: `review-fixes`. `main` is fast-forwarded only when asked.
- **On 12/5 the agent was rebuilt around the proposal's workflow** (before, buttons imported mail and the model picked one tool per turn, which did not match the proposal):
  - The agent uses the five tools from proposal section 3 in a multi-step loop: `list_gmail_messages` → `extract_action_items` → `upsert_task` for a sync, and `retrieve_context` → `build_plan` for answers and plans. The tools live in `secretary/agent/tools.py` (one `Workflow` object per turn); the agent loop is in `secretary/agent/secretary_agent.py` (`run_turn`, `sync_mailbox`, `sync_gmail`).
  - Email extraction uses Gemini (`secretary/processing/llm_extractor.py`). The extraction model has no tools and must quote an evidence sentence; code checks that the evidence is in the email, the title is in the evidence, and the date matches the evidence, and otherwise rejects the task or drops its date. If the model fails, the rule extractor takes over.
  - `upsert_task` accepts only candidate ids extracted in the same turn. Chat task creation and email sync require explicit requests. `build_plan` requires a successful task-list lookup and a time budget in the student's own words. Lookup replies are rendered from saved task records.
  - If the model stops early, hits a limit, or is unavailable, `finish_sync` completes the sync with the same tools, and Activity marks those calls "by app".
  - Email ingestion finishes before planning context is read. A plan or revision requires the student's explicit request (or an availability reply to a pending planning question). Syncing alone only reports conflicts; it does not draft or change a plan. A requested revision keeps the confirmed plan until **Approve plan**. A new draft that shares days with a confirmed plan names the conflict first; the student picks **Replace <days>** (the confirmed plan loses only those days) or **Keep plan #N**.
- Chat corner cases (`tests/test_corner_cases.py`): a trailing correction ("no wait, Dec 10", "actually make it 3 hours") is applied before anything else; "never mind, add Quiz …" keeps only the new request; busy days are left out of plans; "not cancelled" and "moved to" emails are not cancellations; more edit requests and "I finished X" get the rule reply pointing to the Tasks tab.
- Edge phrasings ported from Wenyeezy's PR #29 (`tests/test_edge_phrasings.py`): "last Friday" and "yesterday" are past dates and a date more than a year ahead is refused (`too_far`); casual adds ("pls add", "yo add", "can u just add") work and "add-on" is not an add; chat titles drop vague dates ("due soon", "in two weeks"); "give me a study plan", "let's plan Saturday", and "study plan: 2 hours tonight" are planning requests; a bare "approve" or "confirm it" points to the draft buttons, but a quoted title ("Add 'approve plan review'") does not; a model reply claiming "I approved it" is blocked; "Is X still overdue?" is answered first; an email date given as "Dec 11 or Dec 12, we will confirm" is flagged to check; the sample inbox's dates follow today.
- Courses (`tests/test_course_identity.py`, replaces the idea of draft #23 with a smaller change): a chat task is its course + title, so Algebra HW3 and Physics HW3 are two tasks and HW3 twice is one; when one HW3 has a course and the other does not, the chat asks which course instead of guessing. Lookups that match several courses list them and ask. The course is a nullable `tasks.course` column (added on open, no rows rewritten), shown on each task and editable under Correct.
  - A turn ends when a draft is waiting for approval or the agent asks one clarifying question (missing date or missing time budget).
  - UI: an approval bar under the chat (**Approve plan** / **Reject**); a new **Calendar** tab (Day / Week / Month); **Activity** is stored in the database (`activity` table) and lists "Waiting for you" first, then every tool call. The buttons are now **Sync Gmail** and **Sync sample inbox**.
  - The agent is English-only: replies, errors, date and time parsing, evaluation cases, and tests.
  - Every Gmail sign-in automatically reads the last 7 days without asking, regardless of the last check. Manual start dates are still available; each sync reads at most 20 emails and the next sync continues the unfinished selected range. Processed messages are skipped, pending tasks remain open, and completed tasks stay completed.
  - All 213 offline tests pass (`python evaluate.py --tests`).
- Evidence:
  - Extraction benchmark, 50 cases (rule extractor): every metric 1.0, but not held out (see `evaluation/README.md`).
  - Live agent evaluation: 26 cases × 2 trials, in `evaluation/agent_results.json` and design document section 6.
  - Three live transcripts (successful, ambiguous, safety including a plan conflict) in `evaluation/transcripts.json` and design document section 7.
- Docs describe the new workflow: `docs/DESIGN.md`, `README.md`, `docs/DEMO.md`, and each folder's README.

## Planning for a requested day

- A planning request can name today, tomorrow, any weekday (Monday–Sunday, including short forms), or a specific date (ISO, month name, or month/day). Several days ("Tuesday and Thursday", "Monday to Wednesday", "the next 3 days", "next week", "weekdays") are planned as named. With no day named the plan covers the next 7 days, weekdays included, starting today; a day the model passes that the student did not say is ignored.
- When time is missing, the question names that day. The UI retains the resolved date and any stated start time, so a reply such as "2 hours" continues the same request. A new day in the reply overrides it.
- The fallback after a model stops at task lookup uses the same date handling. Plans remain drafts until approved. This fix uses the existing project date provider and adds no database columns or tables.

## Architecture at a glance

- **UI** `secretary/ui/app.py`: chat with the approval bar; Tasks, Calendar, Plan, and Activity tabs.
- **Agent** `secretary/agent/`: `tools.py` (the five tools), `secretary_agent.py` (loop, app rules, sync, replies), `planner.py` (deterministic scheduling, conflict detection, revisions), `guardrails.py` (output checks). Pydantic AI with Gemini (`gemini-3.5-flash-lite`, fallback `gemini-3.1-flash-lite`). Per chat turn at most 8 requests, 30 tool calls, 60 seconds; per sync 10, 80, 120 seconds.
- **Data** `secretary/sources/` → `secretary/processing/` → `secretary/storage/task_store.py` (SQLite: tasks, plans, preferences, corrections, seen_messages, sync_state, activity).
- Scheduling: earliest deadline first, over a day, several named days, the weekend, or a week (the default); a block is never placed after its due date; an estimate (the student's own > median of finished tasks in the same category > 60 minutes); protected times kept free; at most 8 hours a day.
- "Today" is the real New York date and time (`config.current_date()` / `current_time()`); `STUDENT_SECRETARY_TODAY=2026-12-04` fixes the demo day (the tests fix `2026-12-04T08:00`). A plan never starts at a time that has already passed today.

## Running on Windows

```powershell
cd D:\Desktop\4995\student-secretary-tool-probe
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt -r experiment-requirements.txt

$env:PYDANTIC_AI_NO_BANNER = "1"
$env:STREAMLIT_GLOBAL_DEVELOPMENT_MODE = "false"
python evaluate.py --tests

$env:STUDENT_SECRETARY_DB = "$PWD\.local\demo.sqlite3"
python -m streamlit run app.py --server.address 127.0.0.1 --server.port 8730 --browser.gatherUsageStats false
```

Needs `GEMINI_API_KEY` (free-tier project). Without a key the sync buttons still work (the app calls the tools itself with the rule extractor). `STUDENT_SECRETARY_EXTRACT=rules` keeps email text away from the model entirely. `.venv/`, `.local/`, `.env*`, and OAuth credential files are in `.gitignore`.

## Next steps, in order

1. **Walk through `docs/DEMO.md` with the real model** and screen-record it the night before as a fallback. The free tier is rate-limited: one sample sync is about 4 requests, so leave a minute between runs.
2. **Design document**: check that both Mermaid diagrams render on GitHub; export a PDF from the Markdown if one is required.
3. **Held-out extraction test**: have a teammate who has not read `secretary/processing/` write 15–20 new emails, run both the model and the rule extractor on them, and report the scores separately.
4. **Gmail**: on each computer, create a Desktop OAuth client once, save it as `.local/gmail_client.json`, and add every signing-in address as a test user. The test mailbox `4995student@gmail.com` holds three `Student Secretary Test - …` emails. Another email with a look-alike payment link would show the Check badge (ask before sending it).

## Against the proposal

- **Done**: the five tools and the multi-step workflow; read-only Gmail; extraction with a source excerpt and a confidence (high / needs review, with the reason); date and duplicate checks; retrieval before answering; reading tasks and preferences before planning; explaining conflicts and waiting for approval; turns that end in approve/reject or a clarifying question; chat plus daily/weekly/monthly views, time estimates, and an Activity panel (tool calls, what was extracted and saved, what is waiting for approval); the section 6 scenarios (duplicates, vague or changed dates, time zones, missing or suspicious payment links, plan conflicts, unavailable connections).
- **Done differently**: no Canvas or course-page import; email (Gmail or the sample inbox) is the only data source (the course-schedule scraper was removed on 12/6); `upsert_task` takes a candidate id instead of the candidate's fields; confidence is two levels with a reason, not a number; learning from corrections is a correction table plus examples given to the extraction model.
- **Not done**: Google Calendar export (a stretch goal).

## Known limitations (say these in the presentation)

- The demo date is fixed at 12/4; relative dates resolve against it.
- Bodies of matching emails are sent to Gemini for extraction (the planning agent never sees them); a date the model infers from wording is saved but flagged Check.
- One sample sync takes about 4 model requests, so the free tier often returns 429; the app then finishes the sync itself.
- The check for free-text replies without a lookup recognizes ISO, month-name, and slash dates.
- The Gmail OAuth app is in testing mode: only listed test users can sign in, and sign-in happens on the computer running the app.

## Concise replies and plan details

- A task-specific question is matched against saved task names even if the model requests the full task list. Numbered aliases such as HW3/Homework 3 are recognized; multiple matches list only their saved deadlines, while a course-qualified query narrows the result.
- Chat plan replies summarize the date, start time, block count and approval impact. Unscheduled tasks and detailed task-change reasons remain available in collapsed Plan sections, leaving confirmed sessions and study preferences accessible.
- Legacy repeated review fragments are normalized without changing task IDs, deadlines, completion states or duplicate decisions. The duplicate-warning suffix stays attached to its warning so it cannot accumulate on later updates. No database schema changes.

### Clear task follow-ups and current schedule

- Short chat dates such as 12-09 are parsed as month/day and removed from task titles. Partial saves explicitly name Needs details; new questions and email requests can interrupt course-number follow-ups. A bare course number resolves only if saved courses identify one department.
- Plan shows all upcoming confirmed sessions under Current schedule, separately from the newest draft. Preferences stay at the top; long schedules scroll and secondary lists stay collapsed. Replacement requires approval and changes only the shared days; past sessions remain available separately.
- Chat omits technical trace captions (Activity retains them), folds legacy long replies, and avoids appending plan-change warnings to every task edit. All task menus use Details, Time and Correct; reminders explain why study-time estimates do not apply.
- No database schema, task deletion, scheduling algorithm, or automatic plan-approval changes.
