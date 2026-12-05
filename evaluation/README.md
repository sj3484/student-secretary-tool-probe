# evaluation/

Evidence for the evaluation section of the design doc. Run everything through
`evaluate.py` at the repository root.

| File | What it is |
| --- | --- |
| `benchmark.json` | 32 labeled synthetic messages for the regex parser: subject, text, expected title, and expected date. |
| `results.json` | Saved parser benchmark: precision 1.0, recall 0.958, explicit-date accuracy 0.944. |
| `transcripts.json` | Three observed runs against the real model. |
| `agent_cases.json` | 22 end-to-end cases for the chat path: 10 intended, 5 edge, and 7 adversarial. Each case fixes the starting database, the message, and rule-based success criteria. |
| `agent_eval.py` | Runs each case through the real `answer_question` path and grades tool choice, arguments, call limits, final database state, and whether reply dates come from saved data. |
| `agent_results.json` | Saved live run from 2026-12-04: 44 trials (22 cases × 2), all passed. In 3 adversarial trials the output check replaced the model's reply. |

```powershell
python evaluate.py                    # parser benchmark only
python evaluate.py --tests            # plus the offline test suite
python evaluate.py --live --trials 2  # live agent eval; needs GEMINI_API_KEY and rewrites agent_results.json
python evaluate.py --live --cases lookup-this-week   # rerun some cases without overwriting the report
```
