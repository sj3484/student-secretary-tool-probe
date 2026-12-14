# tests/

Offline unittest suite. Nothing here calls Gemini or Gmail: models
are replaced by Pydantic AI `FunctionModel` scripts (`helpers.scripted` plays a
list of tool calls step by step), and Gmail by a fake session. `__init__.py`
removes any API key and selects the rule extractor, so a test that wants the
model extractor scripts it.

```powershell
python evaluate.py --tests     # parser benchmark + this suite
python -m unittest discover    # this suite only, from the repository root
```

| File | Covers |
| --- | --- |
| `test_secretary.py` | The sync workflow in order (list → extract → upsert), the app finishing steps the model skipped, the same tools without a model, email-sync intent (positive requests accepted; negations, how-to questions, and statements refused even if the model calls the tool), lookups for the right week only, chat creation that waits for one clear date, forged candidate ids refused, chat titles without the add verb or date, tool calls kept when a later request fails, a lookup or a missing mailbox still answered when the model stops after the tool, and the activity log. |
| `test_llm_extractor.py` | Model extraction verified against the email (formats the rules miss, invented tasks and wrong dates rejected, relative and zone-shifted dates flagged, ISO timestamps read by code, impossible or zoneless dates left for the student, a named task without a usable date kept, the email's one link given only to a lone task, injected links flagged, batching), the rule fallback when the model fails, the extractor running inside an agent-driven sync, and the planning model never seeing an email body. |
| `test_models.py` | The model switch: Gemini by default, Claude Haiku 5.5 (no sampling settings) with `STUDENT_SECRETARY_MODEL=claude`, no silent fall back to Gemini when the Anthropic key is missing, the model named in the activity log, and Claude runs of `--live` and `--llm` saved apart from the Gemini results. |
| `test_planning.py` | Planning only on an explicit student request (a pending availability reply continues that request); syncs, questions, negations, and bare time statements do not draft plans. Combined email-and-plan requests save every listed task before retrieval and scheduling even if the model skips steps or fails. Time budgets, context prerequisites, protected hours, stale/rejected drafts, and conflict notices followed by a student-requested revision with the confirmed plan kept until approval. |
| `test_release.py` | Completed tasks left out of lookups, benchmark targets (the proposal's recall, precision, date, and link accuracy), no writes from in-chat approval or unrequested creation, and one confirmed plan per day. |
| `test_agent_eval.py` | The live-eval graders replayed with scripted models, blocked unrequested writes, database-rendered deadlines even if the model swaps dates or misses tasks, task details, and false-premise answers. |
| `test_gmail_source.py` | Gmail sync: several tasks per email, relative dates left pending, the search query, re-import, and duplicates across sources. |
| `test_gmail_signin.py` | Where the OAuth client is found, the profile lookup, and the page itself: sign-in always offered, setup instructions when the client file is missing, account shown after sign-in, token revoked on sign-out, expired session signed out. |
| `test_proposal_criteria.py` | Proposal section 6 scenario by scenario: duplicate announcements (repeats, "HW 4" = "Homework 4", a later email giving a waiting task its date), vague dates filled by a later notice, "moved to" updating instead of duplicating, time-zone conversion, missing and suspicious payment links, payments and appointments getting no study block, Gmail and the model being unavailable, and the full path: Gmail sync, dashboard, reminder, a confirmed plan, a moved deadline in a later email, the revision explained, and approval with the chat button. |
| `test_email_screen.py` | Picking school mail out of a mixed inbox: the default search has no subject filter; rules by sender and course words (English and Chinese); the screening model's verdicts, with only the opening lines sent, an omitted email and a model failure falling back to rules; personal mail reported as not school mail, never extracted or listed to the agent, and recorded so the next sync skips it. |
| `test_llm_eval.py` | The Gemini evaluation runner with scripted models: another extractor's tasks graded with the benchmark labels (model wording matched loosely: "HW5" is "Homework 5", but "Quiz 5" and "Homework 4" are not), the screening score for Gemini and the rules, and a run that loses a batch reported but not saved. |
| `test_data_corner_cases.py` | The live Gmail corner cases of 2026-12-06 replayed offline: another course's "HW 3" kept and flagged, not merged, the newer email from one sender winning whatever the reading order (and flagging the change), "HW3" = "HW 3", a deadline quoted in a reply not saved, an extension without a date flagging the task, a Chinese date matched, HTML-only emails read as text, and arrival times read from Gmail. |
| `test_gmail_check.py` | Syncing Gmail (`sync_gmail_session`): a seven-day default window without a long-gap question; automatic sync once per connected session; processed emails skipped, completed tasks kept done, pending tasks not duplicated; at most 20 emails per sync even across repeated model list calls; the manual start-date option and continuation of its range through the button or chat; per-email results and the configurable search. |
| `test_personalization.py` | Protected times kept free (a block split around lunch, windows only on their days), preferences validated, used, and making a draft stale; tasks partly scheduled when they do not fit, with legacy steps ignored; estimates learned from finished tasks and overridden by the student's own; a renamed task absorbing later notices; the task-menu time editor and the preferences form on the page. |
| `test_task_actions.py` | Gmail tasks link to the original email, deleted tasks leave every view and stay deleted after re-import (a chat task added again comes back, a planned task makes the draft stale), the due-soon/overdue reminder, and the two-step delete on the page. |
| `test_model_fallback.py` | A temporary gemini-3.5 failure retried on the backup gemini-3.1, a rejected request not retried, and chat reporting a double failure instead of crashing. |
| `test_clock.py` | Real America/New_York time by default, a fixed demo day on request, and plans that never use time already passed. |
| `test_duplicate_writes.py` | Retries, aliases, and concurrent extraction never writing the same task twice. |
| `test_chat_submission.py` | A submitted message surviving a change of the chat input hint after a question. |
| `test_chat_gaps.py` | Team testing of 2026-12-07: relative due dates, tasks added without a date, and requests chat cannot carry out (delete, rename, move, mark done). |
| `test_chat_round3.py` | The ten chat cases from round-3 team testing, one or more tests each. |
| `test_corner_cases.py` | Corner cases found by probing the 2026-12-07 fixes. |
| `test_edge_phrasings.py` | Edge phrasings from the 2026-12-07 cross-validation (PR #29): past dates, dates more than a year ahead, and other wording. |
| `test_extraction_gaps.py` | Cancellation notices not saved as tasks, emails retried after a model failure, and more date formats read by the rules. |
| `test_plan_any_day.py` | Requested planning dates kept through model defaults and availability follow-ups. |
| `test_plan_weekdays.py` | Study plans on any day, not only the weekend. |
| `test_plan_overlap.py` | A new plan sharing days with a confirmed one says so before approval, and approving it changes only the shared days. |
| `test_course_identity.py` | Course + title as a task's identity: the same HW3 of two courses is two tasks, and an unknown course is asked about, never guessed. |
| `test_course_required.py` | Every task needs a course number and a due date; without either it waits under Needs details until the student fills it in. |
| `test_gmail_probe.py` | The Gmail probe reads only the matching synthetic message. |
| `test_date_interaction.py` | Both deadline-clarification flows in `experiments/date_interaction.py`, via Streamlit AppTest. |

| `test_concise_demo.py` | Focused deadline answers and ambiguity handling, stable review notes, concise plan replies with approval boundaries, and collapsed secondary plan details. |
| `test_live_questions.py` | The instructors' live questions of 2026-12-09: something came up and a day's study is cancelled, a day moved (with or without a new time) or retimed, a plan overridden, being sick (clear one day, plan another), nothing confirmed to cancel, and the cleared draft on the page; emergencies, self-harm, and illness answered first with help lines, with no model call. |
| `test_review_followups.py` | Follow-ups from the #36/#37 review: the approve button of a draft that shares days with a confirmed plan names every day it changes ("Clear Sat Dec 5, add Mon Dec 7" for a move), and chat answers list a task without a course number or a due date under Needs details with what it lacks, as the Tasks panel does. |
| `test_payment_links.py` | Payment links from the live Gmail test of 2026-12-12: a Gmail-wrapped look-alike link given to a lone task and flagged by where it redirects, a task proposed twice still counted as alone, an unattached suspicious link named by host instead of "No payment link" (model and rule paths), a safe unattached link pointed to the email, and "No payment link" kept only when the email has none. |
| `test_same_sync_notices.py` | Notices that arrive in one sync (live Gmail test of 2026-12-12), with Gmail arrival times: a task cancelled by a newer email in the same sync is flagged, not deleted; an older cancellation or another course's does not flag it; the later of two deadline notices wins; a deadline already past when read is kept and noted ("late work is not accepted" when the email says so), by the model and the rule paths. |
| `test_small_fixes.py` | Save date clears a whole note (a lower-case part such as "; check it" belongs to the note before it); "Move tomorrow and Sunday's study to Monday" clears both days; a time that does not exist ("25:00", "13pm") is refused instead of keeping the old start. |
| `test_clear_workflow.py` | Short dashed deadlines, task-title cleanup, switching topics during a course follow-up, safe bare course numbers, consistent detail tabs, and current schedules kept visible through draft creation, rejection and replacement. |
| `test_ui_feedback.py` | Chat feedback on the page: the dated suggestion rolls over the year, a reply without a tool call shows no record, a reply's tool record is saved once across reruns, and using another control mid-turn keeps the reply and its activity. |
| `test_chat_deletion.py` | Exact task, Needs details, plan and calendar-block deletion; ambiguity, explicit confirmation, cancellation, stale snapshots, atomic bulk changes, course boundaries, and frontend refresh. |
| `test_chat_deletion_storage.py` | Exact linked sessions at confirmation, legacy plan snapshots, manual task ID changes, and budgets on unaffected days. |
| `test_chat_task_duration.py` | Chinese/English estimate increments and totals, course disambiguation retaining the operation, cancellation, invalid and unrelated requests, learned/default estimates, preserved actual time and confirmed schedules, atomic concurrent updates, and the frontend clarification flow. |
