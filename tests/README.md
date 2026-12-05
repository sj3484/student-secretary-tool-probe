# tests/

Offline unittest suite. Nothing here calls Gemini or Gmail: models are replaced
by Pydantic AI `FunctionModel` scripts, and Gmail by a fake session.

```powershell
python evaluate.py --tests     # parser benchmark + this suite
python -m unittest discover    # this suite only, from the repository root
```

| File | Covers |
| --- | --- |
| `test_secretary.py` | Repeatable import that keeps uncertain dates pending, lookups that read the database for the right week only, and task creation that waits for one clear date. |
| `test_planning.py` | No draft without the needed input, an invalid time budget naming the check it failed (in English and Chinese), ordered blocks with capacity conflicts reported, a changed deadline making a draft stale, and canceled drafts staying canceled. |
| `test_release.py` | Public schedule parsing and the snapshot fallback when offline, completed tasks left out of lookups, benchmark targets, no writes from in-chat approval or unrequested creation, and one confirmed session per day. |
| `test_agent_eval.py` | The live-eval graders replayed with scripted models, blocked unrequested writes, and the output check replacing or blocking unsupported dates. |
| `test_gmail_source.py` | Gmail import: several tasks per email, relative dates left pending, the search query, re-import, and duplicates across sources. |
| `test_gmail_signin.py` | Where the OAuth client is found, the profile lookup, and the page itself: sign-in always offered, setup instructions when the client file is missing, account shown after sign-in, token revoked on sign-out, expired session signed out. |
| `test_gmail_probe.py` | The Gmail probe reads only the matching synthetic message. |
| `test_date_interaction.py` | Both deadline-clarification flows in `experiments/date_interaction.py`, via Streamlit AppTest. |
