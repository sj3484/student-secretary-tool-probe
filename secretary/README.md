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
| `gmail.py` | Each student's Google sign-in (`sign_in` returns the token and their address; `revoke` on sign-out), then `(id, subject, body)` for inbox emails whose subject contains `Student Secretary Test`. Read-only (`gmail.readonly`); the token stays in memory. The app's OAuth client is read from `.local/gmail_client.json` or `STUDENT_SECRETARY_GMAIL_CLIENT`. |
| `sample_inbox.py` | Three synthetic course emails, including "Homework 3 is due next week". |

## ② processing/ — process data

Turn raw text into task records `{source_id, source_subject, source_url, title, due, excerpt,
category, link, review}`. Pure functions. Email text is parsed with regexes and never sent to the model.

| File | Does |
| --- | --- |
| `email_parser.py` | `extract_tasks` reads every task in an email: "X is due DATE", "X was moved to DATE", "turn in / submit X by DATE", "pay X by DATE", and "X is scheduled for / on DATE". Each task gets a category (assignment, payment, appointment, or admin deadline), the link the email gives for it, and a `review` note when the student should check it: an unclear date, or a payment link that is missing, not https, a bare IP, shortened, a look-alike of a school site, or off the trusted list in `config.py`. `message_records` does this for a Gmail message and links each task to the original email (`gmail_link`). |
| `dates.py` | `parse_deadline` reads ISO dates and timestamps and month-name dates ("Friday, December 11 at 9 a.m. CST") and converts a time in another zone to the student's (America/New_York). A relative date ("next week"), an invalid date, or a time without a zone gives no date and a reason, never a guess. |
| `schedule_parser.py` | Reads HW, proposal, and final project deadlines from the schedule HTML and rejects a page whose layout changed. |
| `dedupe.py` | `merge_records` keeps each task once across notices and sources. Titles match after normalization (`title_key`: "HW 3" = "Homework 3"). A repeat is dropped; a "moved to" notice, or a clear date for a task still waiting for one, becomes an update to the saved task. `apply_corrections` gives a new notice the title and category the student chose for it earlier. |

## ③ storage/ — store data

| File | Does |
| --- | --- |
| `task_store.py` | SQLite `tasks` table (each task keeps its source, estimate, and recorded time), `plans` table (each draft keeps a snapshot of the tasks, steps, and preferences it used), `steps`, `preferences`, and `corrections`. Lookups by period, completion, date edits, deletion (`delete_task` keeps a marker row so a re-import does not restore the task), plan drafts, and confirm/cancel in one transaction that marks a draft `stale` if the tasks changed. This is the only code that writes the database. |

## ④ agent/ — the agent uses the data

| File | Does |
| --- | --- |
| `secretary_agent.py` | `answer_question`: Pydantic AI runs Gemini (`gemini-3.5-flash-lite`, fallback `gemini-3.1-flash-lite`) with three tools, `find_tasks`, `create_task`, and `propose_plan`, and allows at most one tool call and two model requests per turn. Rules answer plan confirmations and pending-date replies before the model is called. |
| `planner.py` | Deterministic scheduling, earliest deadline first: steps if a task has them, else its estimate (student's, learned from finished tasks, or the default); protected times are kept free and blocks are split around them; at most the daily maximum; undated tasks listed as not scheduled. `suggest_steps` and `parse_steps` draft and read steps. `parse_availability` reads replies such as "all day" or "两个小时". Saves a draft; `replan_stale` rebuilds a stale draft for the same time window. |
| `guardrails.py` | Input: reads one clear due date from the student's own message. Output: a lookup answer is kept only if every date in it came from `find_tasks` and it does not claim a write; otherwise it is replaced with a list built from the tool result. |

## ⑤ ui/ — what the student sees

| File | Does |
| --- | --- |
| `app.py` | Streamlit page: data-sources card (Gmail sign in/import/sign out, course schedule, sample emails, all through `pipeline.py`), summary tiles and a due-soon/overdue reminder banner, chat (through the agent), task list (source link, date edit, delete), plan confirm/cancel/replan, and the activity log with the latest tool trace. Started by `app.py` at the repository root. |

## Glue

| File | Does |
| --- | --- |
| `pipeline.py` | One function per source that runs ① → ② → ③: `import_course_schedule`, `import_sample_inbox`, and `check_gmail` (reads only mail since the last check, skips messages already read, and returns one result per email; `check_window` decides how far back to read). All of them go through `save_merged`, which applies `merge_records` and saves new tasks and deadline updates. A deadline update marks any draft that used the task stale. |
| `config.py` | `DEMO_DATE` (2026-12-04, used to resolve "this week"), the default database `.local/tasks.sqlite3`, the OAuth client file `.local/gmail_client.json`, and the study-planning defaults (8-hour daily maximum, 30-minute minimum, one hour per task, 14:00 start, what "all day" means). |

## Where the old files went

| Before | Now |
| --- | --- |
| `secretary_agent.py` | `agent/secretary_agent.py` (tools and routing), `agent/planner.py`, `agent/guardrails.py` |
| `tasks.py` | `storage/task_store.py`, `processing/email_parser.py` (`parse_email_task`), `pipeline.py` (`import_sample_inbox`), `config.py` (`DEMO_DATE`), `sources/sample_inbox.py` (`SAMPLE_INBOX`) |
| `course_source.py` | `sources/course_schedule.py` (fetch, snapshot), `processing/schedule_parser.py` (parse), `pipeline.py` (`read_course_schedule`) |
| `gmail_source.py` | `sources/gmail.py` (OAuth, read), `processing/email_parser.py` (`message_records`), `pipeline.py` (`gmail_records`, `check_gmail`) |
| `sample_message.py` | `sources/sample_inbox.py` |
| `app.py` | `ui/app.py` (root `app.py` is now a launcher) |
