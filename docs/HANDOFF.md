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
  - Email ingestion finishes before planning context is read. A plan or revision requires the student's explicit request (or an availability reply to a pending planning question). Syncing alone only reports conflicts; it does not draft or change a plan. A requested revision keeps the confirmed plan until **Approve plan**.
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

## Course labels and duplicate cleanup

- Tasks have an optional `course` column, added automatically when an older SQLite database is opened. Existing task IDs and rows are retained. The model may copy a course from an email; code validates that it occurs in the email. Rule extraction also reads explicit course codes, subject tags and course prefixes. Unknown courses stay unknown.
- The task list, calendar, lookup context and new plan drafts include course labels. In a task menu, **Correct → Course → Save course** lets the student correct or fill one in. A lookup for a shared name such as HW3 asks which task instead of choosing the first.
- Different known courses stay separate even when task names and deadlines match. Existing same-course, same-assignment, same-date copies are consolidated; completion and steps are retained. A task explicitly marked **Different task** is kept separate.
- Unknown courses or conflicting dates require confirmation. **Details → Same assignment? Choose the task to keep → Merge and remove duplicate** keeps the selected task's date and removes the other entry from views. The removed source remains as a hidden import marker. Ambiguous entries receive a Check explanation; unrelated date/link Check reasons still apply.
- `HW3`, `HW 3` and `Homework 3` share an assignment key only within the course/source checks. Chat dates such as `12.9` are parsed as dates rather than left in the title. This change does not alter the project's reference clock or scheduling rules.
- Offline tests cover migration, different courses, unknown-course ambiguity, explicit separation, completed tasks/steps, re-imports, lookup labels and actual course-save/merge UI actions. These are automated checks, not additional live Gmail/model evidence.

## Architecture at a glance

- **UI** `secretary/ui/app.py`: chat with the approval bar; Tasks, Calendar, Plan, and Activity tabs.
- **Agent** `secretary/agent/`: `tools.py` (the five tools), `secretary_agent.py` (loop, app rules, sync, replies), `planner.py` (deterministic scheduling, conflict detection, revisions), `guardrails.py` (output checks). Pydantic AI with Gemini (`gemini-3.5-flash-lite`, fallback `gemini-3.1-flash-lite`). Per chat turn at most 8 requests, 30 tool calls, 60 seconds; per sync 10, 80, 120 seconds.
- **Data** `secretary/sources/` → `secretary/processing/` → `secretary/storage/task_store.py` (SQLite: tasks, plans, steps, preferences, corrections, seen_messages, sync_state, activity).
- Scheduling: earliest deadline first, over a day, the weekend, or a week; a block is never placed after its due date; steps or an estimate (the student's own > median of finished tasks in the same category > 60 minutes); protected times kept free; at most 8 hours a day.
- The demo reference date is fixed at 2026-12-04.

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

- **Done**: the five tools and the multi-step workflow; read-only Gmail; extraction with a source excerpt and a confidence (high / needs review, with the reason); date and duplicate checks; retrieval before answering; reading tasks and preferences before planning; explaining conflicts and waiting for approval; turns that end in approve/reject or a clarifying question; chat plus daily/weekly/monthly views, steps, and an Activity panel (tool calls, what was extracted and saved, what is waiting for approval); the section 6 scenarios (duplicates, vague or changed dates, time zones, missing or suspicious payment links, plan conflicts, unavailable connections).
- **Done differently**: no Canvas or course-page import; email (Gmail or the sample inbox) is the only data source (the course-schedule scraper was removed on 12/6); `upsert_task` takes a candidate id instead of the candidate's fields; confidence is two levels with a reason, not a number; learning from corrections is a correction table plus examples given to the extraction model.
- **Not done**: Google Calendar export (a stretch goal).

## Known limitations (say these in the presentation)

- The demo date is fixed at 12/4; relative dates resolve against it.
- Bodies of matching emails are sent to Gemini for extraction (the planning agent never sees them); a date the model infers from wording is saved but flagged Check.
- One sample sync takes about 4 model requests, so the free tier often returns 429; the app then finishes the sync itself.
- The check for free-text replies without a lookup recognizes ISO, month-name, and slash dates.
- The Gmail OAuth app is in testing mode: only listed test users can sign in, and sign-in happens on the computer running the app.
