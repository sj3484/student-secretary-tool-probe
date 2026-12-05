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

Turn raw text into task records `{source_id, source_subject, source_url, title, due, excerpt}`.
Pure functions. Email text is parsed with regexes and never sent to the model.

| File | Does |
| --- | --- |
| `email_parser.py` | `parse_email_task` finds "X is due DATE" / "X was moved to DATE". A relative date such as "next week" gives `due = None`, so the task waits for a date. `message_records` applies it to every sentence of an email. |
| `schedule_parser.py` | Reads HW, proposal, and final project deadlines from the schedule HTML and rejects a page whose layout changed. |
| `dedupe.py` | Drops records already saved with the same title and due date, from any source. |

## ③ storage/ — store data

| File | Does |
| --- | --- |
| `task_store.py` | SQLite `tasks` table (each task keeps its source) and `plans` table (each draft keeps a snapshot of the tasks it used). Lookups by period, completion, date edits, plan drafts, and confirm/cancel in one transaction that marks a draft `stale` if the tasks changed. This is the only code that writes the database. |

## ④ agent/ — the agent uses the data

| File | Does |
| --- | --- |
| `secretary_agent.py` | `answer_question`: Pydantic AI runs Gemini (`gemini-3.5-flash-lite`, fallback `gemini-3.1-flash-lite`) with three tools, `find_tasks`, `create_task`, and `propose_plan`, and allows at most one tool call and two model requests per turn. Rules answer plan confirmations and pending-date replies before the model is called. |
| `planner.py` | Deterministic scheduling with the defaults in `config.py`: one hour per task, earliest deadline first, at most 8 hours a day, undated tasks listed as not scheduled. `parse_availability` reads replies such as "all day" or "两个小时". Saves a draft; `replan_stale` rebuilds a stale draft for the same time window. |
| `guardrails.py` | Input: reads one clear due date from the student's own message. Output: a lookup answer is kept only if every date in it came from `find_tasks` and it does not claim a write; otherwise it is replaced with a list built from the tool result. |

## ⑤ ui/ — what the student sees

| File | Does |
| --- | --- |
| `app.py` | Streamlit page: Gmail bar (sign in, signed-in address, import, sign out), import buttons (through `pipeline.py`), chat (through the agent), task list, plan confirm/cancel/replan, and the activity log with the latest tool trace. Started by `app.py` at the repository root. |

## Glue

| File | Does |
| --- | --- |
| `pipeline.py` | One function per source that runs ① → ② → ③: `import_course_schedule`, `import_sample_inbox`, `import_gmail`. |
| `config.py` | `DEMO_DATE` (2026-12-04, used to resolve "this week"), the default database `.local/tasks.sqlite3`, the OAuth client file `.local/gmail_client.json`, and the study-planning defaults (8-hour daily maximum, 30-minute minimum, one hour per task, 14:00 start, what "all day" means). |

## Where the old files went

| Before | Now |
| --- | --- |
| `secretary_agent.py` | `agent/secretary_agent.py` (tools and routing), `agent/planner.py`, `agent/guardrails.py` |
| `tasks.py` | `storage/task_store.py`, `processing/email_parser.py` (`parse_email_task`), `pipeline.py` (`import_sample_inbox`), `config.py` (`DEMO_DATE`), `sources/sample_inbox.py` (`SAMPLE_INBOX`) |
| `course_source.py` | `sources/course_schedule.py` (fetch, snapshot), `processing/schedule_parser.py` (parse), `pipeline.py` (`read_course_schedule`) |
| `gmail_source.py` | `sources/gmail.py` (OAuth, read), `processing/email_parser.py` (`message_records`), `pipeline.py` (`gmail_records`, `import_gmail`) |
| `sample_message.py` | `sources/sample_inbox.py` |
| `app.py` | `ui/app.py` (root `app.py` is now a launcher) |
