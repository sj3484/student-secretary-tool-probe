# secretary/

Core package. `app.py` and `evaluate.py` import from here. Run commands from
the repository root, for example `python -m streamlit run app.py`.

| File | Tier | Role |
| --- | --- | --- |
| `secretary_agent.py` | Process | Pydantic AI agent on Gemini (`gemini-3.5-flash-lite`, fallback `gemini-3.1-flash-lite`). Registers `find_tasks`, `create_task`, and `propose_plan`. Allows at most one tool call and two model requests per turn. Also holds the deterministic planner (one hour per task, earliest deadline first) and the output check that replaces lookup answers whose dates are not in saved data. |
| `tasks.py` | Data | SQLite store with `tasks` and `plans` tables, keeping source provenance and plan snapshots. Holds the regex email parser (`parse_email_task`) and the fixed demo date, 2026-12-04. |
| `course_source.py` | Data | Fetches and parses the public course schedule. Falls back to `data/course_snapshot.json` when the page is unavailable. |
| `gmail_source.py` | Data | Read-only Gmail importer (`gmail.readonly`, token kept in memory). Message bodies go only to the regex parser, never to the model. |
| `sample_message.py` | Data | The synthetic "Homework 3 is due next week" email used by the sample inbox, the tests, and the experiments. |
| `data/course_snapshot.json` | Data | Checked-in copy of the course schedule for offline demos. |

Email text and course pages are untrusted input. They reach SQLite only through
the parsers, and every task keeps its source.
