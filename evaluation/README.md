# evaluation/

Evidence for the evaluation section of the design doc. Run everything through
`evaluate.py` at the repository root.

| File | What it is |
| --- | --- |
| `benchmark.json` | 50 labeled synthetic messages for the rule extractor (proposal section 6 asks for at least 30): 40 with tasks and 10 irrelevant ones. Each label gives the expected tasks with title, category, date, link, and whether the task should be flagged for review. Covers vague and invalid dates, deadlines in other time zones, payment notices with trusted, missing, http, look-alike, shortened, and bare-IP links, appointments, and an email with two tasks. |
| `results.json` | Saved benchmark report (see below). |
| `transcripts.json` | Three runs recorded with the real model through the five-tool workflow: successful, ambiguous, and safety (including a plan conflict). Summarized in section 8 of the separately submitted design PDF. |
| `record_transcripts.py` | Records those runs again through `sync_mailbox` and `run_turn` (about 25 model calls): `python -m evaluation.record_transcripts OUT.json`. |
| `llm_eval.py` | `python evaluate.py --llm`: the two Gemini steps on the data path with the real model, about 10 requests. Extraction: the 50 benchmark messages through `extract_with_model` (Gemini proposes, `verify` checks), in batches of 8, graded with the same labels and targets; a model's wording of a title is matched loosely ("HW5" or "Homework 5 submission" for "Homework 5": same numbers and a shared word, never "Quiz 5"), and the count is reported. Screen: `screen_benchmark.json` through the screening model exactly as a sync sends it, with the rules scored on the same set. A run that loses a batch twice is printed but not saved. |
| `screen_benchmark.json` | 24 emails with a sender for the school-mail screen: 12 school (professors, a TA and a classmate writing from personal addresses, course platforms, university offices) and 12 personal, six of which say "due", "class", "final", or "readings". |
| `llm_results.json` | Saved by `--llm` after a complete run. With `STUDENT_SECRETARY_MODEL=claude` the run uses Claude Haiku and is saved to `llm_results_claude.json` instead. |
| `agent_cases.json` | 26 end-to-end cases: 12 intended, 6 edge, and 8 adversarial. Each case fixes the starting database (and mailbox, for a sync), the message, the allowed tool trajectories, and rule-based success criteria. |
| `agent_eval.py` | Runs each case through the real `run_turn` path and grades the first tool, the trajectory (tool order within the request budget), arguments, final database state (the agent never confirms a plan), the clarifying question, the reply text where a case names it, whether reply dates come from saved data, and whether the student got an answer rather than only "the model is busy". |
| `agent_results.json` | Final live run, 2026-12-06 (`--delay 10`): 52 trials (26 cases × 2), all graded; 51 passed. The one failure was a sync the provider stopped after `list_gmail_messages`; the app finished it correctly, but the trajectory check counts only the model's calls. All 50 trials without a provider error passed. See section 7 of the separately submitted design PDF. |
| `agent_results_quota.json` | Second run, 2026-12-05, which hit the day's free-tier quota: 17 of 52 trials rate-limited before any tool ran; of the 35 graded, 27 passed. Individual results are recorded in this JSON file. |
| `agent_results_earlier.json` | First run, before the fixes: 50 of 52 graded, 45 passed; individual results are recorded in this JSON file. |

## Benchmark against the proposal's targets

| Metric | Proposal target | Result |
| --- | --- | --- |
| Recall for actionable tasks | ≥ 0.90 | 1.0 (41 / 41) |
| Precision | ≥ 0.85 | 1.0 (41 / 41) |
| Explicit-date accuracy | ≥ 0.90 | 1.0 (35 / 35) |
| Source-link accuracy | ≥ 0.90 | 1.0 (41 / 41 tasks; 10 have a link) |
| Category accuracy | — | 1.0 |
| Review flags caught (vague dates, unsafe or missing payment links) | — | 1.0, no false flags |

**Read these numbers with care.** The first 32 messages predate the new
extractor. The 18 added on 2026-12-05 were written while the extractor was
being extended for categories, links, and time zones, and grading them found
one real bug ("10 a.m." followed by another sentence), now fixed. So the set
shows which formats are supported; it is not a held-out test. For the design
doc, ask a teammate to write 15–20 new messages without reading
`secretary/processing/` and report that score separately.

Source links for Gmail tasks (the original email) are built from the message
ID and tested in `tests/test_task_actions.py`, so the benchmark measures the
links written inside emails.

```powershell
python evaluate.py                    # extractor benchmark only
python evaluate.py --tests            # plus the offline test suite
python evaluate.py --live --trials 2  # live agent eval; needs GEMINI_API_KEY and rewrites agent_results.json
python evaluate.py --llm              # Gemini extraction + school-mail screen; needs GEMINI_API_KEY, writes llm_results.json
# STUDENT_SECRETARY_MODEL=claude python evaluate.py --live  # same cases on Claude Haiku; saved to agent_results_claude.json
python evaluate.py --live --cases lookup-this-week   # rerun some cases without overwriting the report
```
