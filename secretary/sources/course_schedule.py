"""Layer 1 · Source: download the public COMS 4995-15 schedule page, or load the bundled snapshot."""

import json
from pathlib import Path
from urllib.request import urlopen

URL = "https://designing-agents.github.io/index.html#schedule"
FETCH_URL = URL.split("#", 1)[0]
SUBJECT = "COMS 4995-15 · Public course schedule"
SNAPSHOT = Path(__file__).parent / "data" / "course_snapshot.json"
RESPONSE_LIMIT = 256_000


def fetch_schedule_html() -> str:
    """Return the schedule page's HTML. Raises on a redirect or an oversized page."""
    with urlopen(FETCH_URL, timeout=6) as response:
        if response.geturl().split("#", 1)[0] != FETCH_URL:
            raise ValueError("Unexpected source URL.")
        content = response.read(RESPONSE_LIMIT + 1)
    if len(content) > RESPONSE_LIMIT:
        raise ValueError("Schedule page is larger than expected.")
    return content.decode("utf-8")


def load_snapshot() -> list[dict]:
    """Task records saved from an earlier successful parse, for offline demos."""
    return json.loads(SNAPSHOT.read_text())["tasks"]
