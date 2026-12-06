# tests/

Offline unittest suite (168 tests). Nothing here calls Gemini or Gmail: models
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
| `test_planning.py` | No draft without a time budget from the student (a budget the model invents is ignored), `build_plan` waiting for `retrieve_context`, invalid budgets naming the failed check, replies in English, spoken budgets ("two hours", "half an hour"), week plans placing work before each deadline, stale drafts, rejected drafts staying rejected, and conflicts: a moved or new deadline producing a revision with reasons while the confirmed plan stays until approved. |
| `test_release.py` | Public schedule parsing and the snapshot fallback when offline, completed tasks left out of lookups, benchmark targets (the proposal's recall, precision, date, and link accuracy), no writes from in-chat approval or unrequested creation, and one confirmed plan per day. |
| `test_agent_eval.py` | The live-eval graders replayed with scripted models, blocked unrequested writes, database-rendered deadlines even if the model swaps dates or misses tasks, task details, and false-premise answers. |
| `test_gmail_source.py` | Gmail sync: several tasks per email, relative dates left pending, the search query, re-import, and duplicates across sources. |
| `test_gmail_signin.py` | Where the OAuth client is found, the profile lookup, and the page itself: sign-in always offered, setup instructions when the client file is missing, account shown after sign-in, token revoked on sign-out, expired session signed out. |
| `test_proposal_criteria.py` | Proposal section 6 scenario by scenario: duplicate announcements (repeats, "HW 4" = "Homework 4", schedule and email agreeing), vague dates filled by a later notice, "moved to" updating instead of duplicating, time-zone conversion, missing and suspicious payment links, payments and appointments getting no study block, Gmail and the model being unavailable, and the full path: Gmail sync, dashboard, reminder, a confirmed plan, a moved deadline in a later email, the revision explained, and approval with the chat button. |
| `test_email_screen.py` | Picking school mail out of a mixed inbox: the default search has no subject filter; rules by sender and course words (English and Chinese); the screening model's verdicts, with only the opening lines sent, an omitted email and a model failure falling back to rules; personal mail reported as not school mail, never extracted or listed to the agent, and recorded so the next sync skips it. |
| `test_llm_eval.py` | The Gemini evaluation runner with scripted models: another extractor's tasks graded with the benchmark labels (model wording matched loosely: "HW5" is "Homework 5", but "Quiz 5" and "Homework 4" are not), the screening score for Gemini and the rules, and a run that loses a batch reported but not saved. |
| `test_gmail_check.py` | Syncing Gmail for new mail (`sync_gmail_session`): 14 days the first time, then since the last check, asking after a gap of more than a week; already-read emails are not downloaded again; paging up to the limit, with the window held until leftover mail is read; one result per email (new task, date updated, already saved, no deadline found); the configurable search; the result list and the long-gap choice on the page. |
| `test_personalization.py` | Protected times kept free (a block split around lunch, windows only on their days), preferences validated, used, and making a draft stale; steps scheduled in order, partly scheduled when they do not fit, and finishing the task when all are checked off; estimates learned from finished tasks and overridden by the student's own; a renamed task absorbing later notices; the task-menu steps editor and the preferences form on the page. |
| `test_task_actions.py` | Gmail tasks link to the original email, deleted tasks leave every view and stay deleted after re-import (a chat task added again comes back, a planned task makes the draft stale), the due-soon/overdue reminder, and the two-step delete on the page. |
| `test_gmail_probe.py` | The Gmail probe reads only the matching synthetic message. |
| `test_date_interaction.py` | Both deadline-clarification flows in `experiments/date_interaction.py`, via Streamlit AppTest. |
