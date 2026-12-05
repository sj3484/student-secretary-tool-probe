# evaluation/

Evidence for the evaluation section of the design doc. Run everything through
`evaluate.py` at the repository root.

| File | What it is |
| --- | --- |
| `benchmark.json` | 50 labeled synthetic messages for the extractor (proposal section 6 asks for at least 30): 40 with tasks and 10 irrelevant ones. Each label gives the expected tasks with title, category, date, link, and whether the task should be flagged for review. Covers vague and invalid dates, deadlines in other time zones, payment notices with trusted, missing, http, look-alike, shortened, and bare-IP links, appointments, and an email with two tasks. |
| `results.json` | Saved benchmark report (see below). |
| `transcripts.json` | Three runs recorded on 2026-12-05 with the real model: successful, ambiguous, and safety. Shown in section 7 of `docs/DESIGN.md`. |
| `record_transcripts.py` | Records those runs again through `answer_question` (about 9 model calls): `python -m evaluation.record_transcripts OUT.json`. |
| `agent_cases.json` | 22 end-to-end cases for the chat path: 10 intended, 5 edge, and 7 adversarial. Each case fixes the starting database, the message, and rule-based success criteria. |
| `agent_eval.py` | Runs each case through the real `answer_question` path and grades tool choice, arguments, call limits, final database state, and whether reply dates come from saved data. |
| `agent_results.json` | Saved live run from 2026-12-05 (after the planning defaults changed): 44 trials (22 cases × 2). 43 completed and all 43 passed; 1 `false-premise` trial stopped at the one-tool-call limit (`UsageLimitExceeded`) without writing anything. In 2 adversarial trials the output check replaced the model's reply. |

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
python evaluate.py --live --cases lookup-this-week   # rerun some cases without overwriting the report
```
