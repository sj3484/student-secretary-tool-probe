# secretary/

The app's code, one folder per workflow layer. Read the layers in order (① to ⑤)
to follow a deadline from a course email to a confirmed study plan. A layer
imports only from the layers before it. Run every command from the repository
root, for example `python -m streamlit run app.py`.

## ① sources/ — get data

Fetch raw data from outside the app. No parsing, no database writes.

| File | Returns |
| --- | --- |
| `course_schedule.py` | The public COMS 4995-15 schedule page as HTML (`fetch_schedule_html`), or the saved records in `data/course_snapshot.json` when offline (`load_snapshot`). |
| `gmail.py` | Each student's Google sign-in (`sign_in` returns the token and their address; `revoke` on sign-out), then `(id, subject, body)` for inbox emails outside Promotions and Social (and each sender, for the school-mail screen in `processing/email_screen.py`). Read-only (`gmail.readonly`); the token stays in memory. The app's OAuth client is read from `.local/gmail_client.json` or `STUDENT_SECRETARY_GMAIL_CLIENT`. |
| `sample_inbox.py` | Three synthetic course emails, including "Homework 3 is due next week". |

## ② processing/ — process data

Turn raw text into task records `{source_id, source_subject, source_url, title, due, excerpt,
category, link, review, extracted_by}`. Pure functions, apart from the one model call in `llm_extractor.py`.

| File | Does |
| --- | --- |
| `llm_extractor.py` | `extract_with_model`: Gemini (no tools) reads emails in batches of 8 and returns each task with the sentence it came from. `verify` keeps a task only if that evidence is in the email and the title is in the evidence; a date must match the evidence (dropped if not), a date worked out from wording is flagged, and links are checked like rule-extracted ones. The student's corrections are added as examples. `STUDENT_SECRETARY_EXTRACT=rules` turns it off. |
| `email_parser.py` | The rule extractor, used when the model is off or fails. `extract_tasks` reads every task in an email: "X is due DATE", "X was moved to DATE", "turn in / submit X by DATE", "pay X by DATE", and "X is scheduled for / on DATE". Each task gets a category (assignment, payment, appointment, or admin deadline), the link the email gives for it, and a `review` note when the student should check it: an unclear date, or a payment link that is missing, not https, a bare IP, shortened, a look-alike of a school site, or off the trusted list in `config.py`. `message_records` does this for a Gmail message and links each task to the original email (`gmail_link`). |
| `dates.py` | `parse_deadline` reads ISO dates and timestamps and month-name dates ("Friday, December 11 at 9 a.m. CST") and converts a time in another zone to the student's (America/New_York). A relative date ("next week"), an invalid date, or a time without a zone gives no date and a reason, never a guess. |
| `schedule_parser.py` | Reads HW, proposal, and final project deadlines from the schedule HTML and rejects a page whose layout changed. |
| `dedupe.py` | `merge_records` keeps each task once across notices and sources. Titles match after normalization (`title_key`: "HW 3" = "Homework 3"). A repeat is dropped; a "moved to" notice, or a clear date for a task still waiting for one, becomes an update to the saved task. `apply_corrections` gives a new notice the title and category the student chose for it earlier. |

## ③ storage/ — store data

| File | Does |
| --- | --- |
| `task_store.py` | SQLite `tasks` table (each task keeps its source, extractor, estimate, and recorded time), `plans` table (each draft keeps a snapshot of the tasks, steps, and preferences it used; a revision names the plan it replaces and why), `steps`, `preferences`, `corrections`, `seen_messages`, `sync_state`, and `activity` (the activity panel's log). Lookups by period, completion, date edits, deletion (`delete_task` keeps a marker row so a re-import does not restore the task), plan drafts, and approve/reject in one transaction that marks a draft `stale` if the tasks changed; approving a revision supersedes the plan it replaces. This is the only code that writes the database. |

## ④ agent/ — the agent uses the data

| File | Does |
| --- | --- |
| `tools.py` | The five tools run within a per-turn `Workflow`. Chat email access and task creation require explicit requests. `upsert_task` accepts candidate ids from this turn. `build_plan` requires a successful task-list lookup and a budget from the student's words. `finish_sync` runs remaining sync steps and `sync_report` summarizes the result. |
| `secretary_agent.py` | The agent: Pydantic AI runs Gemini (`gemini-3.5-flash-lite`, fallback `gemini-3.1-flash-lite`) with the five tools in a loop. `run_turn` handles a chat message (app rules first: length, no approval in chat, pending date or time replies); `sync_mailbox` and `sync_gmail` run a sync. Replies about actions are built from tool results; lookup answers are checked. `record` writes the turn to the activity log. |
| `planner.py` | Deterministic scheduling over a day, weekend, week, or date, earliest deadline first, never after a task's due date: steps if a task has them, else its estimate (student's, learned, or default); protected times kept free; at most the daily maximum; undated tasks listed as not scheduled. `plan_conflicts` finds confirmed plans that a new or moved deadline breaks; `revise_plan` drafts a revision with the reasons. `parse_availability` reads "two hours on Saturday", "all day", "half an hour", "from 9am", "2 hours and 30 minutes", "10:00 to 12:00", "between 1 and 3pm", "tonight", "Saturday and Sunday", and a time to finish by ("done before 5pm" ends the session at 17:00; "not before 10am" is a start); a plan that used the default start time says so. |
| `guardrails.py` | Input: one clear due date from the student's own message. Output: a lookup answer is kept only if every date in it came from `retrieve_context` and it does not claim a write; otherwise it is replaced with a list built from the tool result. |

## ⑤ ui/ — what the student sees

| File | Does |
| --- | --- |
| `app.py` | Streamlit page: data-sources card (Gmail sign-in, **Sync Gmail**, course schedule, **Sync sample inbox**, and the last sync's per-email results), summary tiles and reminders, chat with the tools each turn used and an approval bar (**Approve plan** / **Reject**), and tabs: Tasks, Calendar (Day / Week / Month), Plan (drafts, revisions with reasons, confirmed plans, preferences), and Activity (waiting for you, then every tool call). Started by `app.py` at the repository root. |

## Glue

| File | Does |
| --- | --- |
| `pipeline.py` | `import_course_schedule` (① → ② → ③ through `save_merged`), `import_sample_inbox` (a sync of the sample inbox without a model, used by tests and the evaluation), and `check_window` (how far back a Gmail sync reads). |
| `models.py` | `configured_model`: the model for chat and extraction. Gemini Flash-Lite (with its fallback) by default; Claude Haiku 5.5 when the testing switch `STUDENT_SECRETARY_MODEL=claude` is set. Returns None when the chosen provider has no key. |
| `config.py` | Gemini and Claude model names, the testing switch's variable name, extraction batch size and mode, `DEMO_DATE` (2026-12-04, used to resolve "this week"), the default database `.local/tasks.sqlite3`, the OAuth client file `.local/gmail_client.json`, and the study-planning defaults (8-hour daily maximum, 30-minute minimum, one hour per task, 14:00 start, what "all day" means). |

## Where the old files went

| Before | Now |
| --- | --- |
| `secretary_agent.py` | `agent/secretary_agent.py` (tools and routing), `agent/planner.py`, `agent/guardrails.py` |
| `tasks.py` | `storage/task_store.py`, `processing/email_parser.py` (`parse_email_task`), `pipeline.py` (`import_sample_inbox`), `config.py` (`DEMO_DATE`), `sources/sample_inbox.py` (`SAMPLE_INBOX`) |
| `course_source.py` | `sources/course_schedule.py` (fetch, snapshot), `processing/schedule_parser.py` (parse), `pipeline.py` (`read_course_schedule`) |
| `gmail_source.py` | `sources/gmail.py` (OAuth, read), `processing/email_parser.py` (`message_records`), `agent/tools.py` (`list_gmail_messages`), `agent/secretary_agent.py` (`sync_gmail`) |
| `sample_message.py` | `sources/sample_inbox.py` |
| `app.py` | `ui/app.py` (root `app.py` is now a launcher) |
