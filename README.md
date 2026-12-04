# Student Secretary Tool Probe

This experiment checks whether Pydantic AI can take a student's chat question,
execute a task lookup, and use the returned data in its answer. The fixture has
one task due this week and another due next week.

Run these commands from the repository root with the `llmagent` Conda environment
available. Dependencies install into a local directory inside the checkout.

```sh
conda run -n llmagent python -m pip install --target .deps -r requirements.txt
conda run -n llmagent env PYTHONPATH=.deps python probe.py
```

The default run simulates the model and exercises the actual Pydantic AI tool
loop. For live inference, use an existing `GEMINI_API_KEY` from a Gemini Developer
API project on the free tier.

```sh
conda run -n llmagent env PYTHONPATH=.deps python probe.py --live
```

The probe passes when the model calls `find_tasks` once for the current week,
the tool returns the matching task, and the answer includes its title and date
while excluding next week's task. The live probe allows up to two model requests.

The lookup uses synthetic in-memory data. This is the first experiment for the
student secretary. Gmail, task storage, and the app interface are later steps.

## Observed live run

On December 4, 2026, Gemini 3.5 Flash-Lite on the Gemini Developer API free tier
passed the probe in `llmagent` (Python 3.11.16). It requested
`find_tasks({"period": "this_week"})`. The tool returned Linear Algebra Problem
Set, due 2026-12-06. The final answer included that task and date and excluded
the following week's reading.
