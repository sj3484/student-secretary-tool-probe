# experiments/

Early probes kept as design evidence. The app does not import them. Run them
from the repository root so they can import `secretary`.

| File | Question it answered | Run |
| --- | --- | --- |
| `probe.py` | Can Pydantic AI take a chat question, call a lookup tool once, and answer only from what the tool returned? Defaults to a scripted model; `--live` uses Gemini. | `python -m experiments.probe [--live]` |
| `gmail_probe.py` | Can a Desktop OAuth client with only `gmail.readonly` read the synthetic self-addressed email back? | `python -m experiments.gmail_probe C:\path\outside\repo\client_secret.json` |
| `date_interaction.py` | For an email with no exact date, should the app ask during import or before planning? Streamlit prototype of both flows. | `python -m streamlit run experiments/date_interaction.py` |

`gmail_probe.py` searches for mail the inbox sent to itself. To read course
mail sent from another address, use the app's **Check for new emails** button
(`secretary/sources/gmail.py`, run through `secretary/pipeline.py`).
