"""Read assignment deadlines from the public Columbia COMS 4995-15 schedule."""

import json
import re
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

URL = "https://designing-agents.github.io/index.html#schedule"
FETCH_URL = URL.split("#", 1)[0]
SUBJECT = "COMS 4995-15 · Public course schedule"
COURSE_YEAR = 2026
SNAPSHOT = Path(__file__).parent / "data" / "course_snapshot.json"
RESPONSE_LIMIT = 256_000


class ScheduleParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows = []
        self.cells = None
        self.cell = None
        self.due_text = None
        self.deadlines = []

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.cells = []
            self.deadlines = []
        if tag == "td" and self.cells is not None:
            self.cell = []
        if tag == "span" and self.cell is not None:
            if "hw-due" in (dict(attrs).get("class") or "").split():
                self.due_text = []

    def handle_data(self, text):
        if self.cell is not None:
            self.cell.append(text)
        if self.due_text is not None:
            self.due_text.append(text)

    def handle_endtag(self, tag):
        if tag == "span" and self.due_text is not None:
            self.deadlines.append(" ".join("".join(self.due_text).split()))
            self.due_text = None
        if tag == "td" and self.cell is not None:
            self.cells.append(" ".join("".join(self.cell).split()))
            self.cell = None
        if tag == "tr" and self.cells is not None:
            if len(self.cells) == 4 and self.deadlines:
                self.rows.append((self.cells[1], self.deadlines))
            self.cells = None


def parse_course_schedule(html: str) -> list[dict]:
    parser = ScheduleParser()
    parser.feed(html)
    tasks = {}
    for date_text, deadlines in parser.rows:
        try:
            due = datetime.strptime(f"{date_text} {COURSE_YEAR}", "%b %d %Y").date()
        except ValueError:
            continue
        for deadline in deadlines:
            if not re.fullmatch(r"(?:HW \d+|Project Proposal|Final Project) Due", deadline):
                continue
            title = deadline.removesuffix(" Due")
            source_id = "coms4995-2026:" + title.lower().replace(" ", "-")
            tasks[source_id] = {
                "source_id": source_id,
                "source_subject": SUBJECT,
                "source_url": URL,
                "title": title,
                "due": due.isoformat(),
                "excerpt": f"{date_text} · {deadline}",
            }
    if "coms4995-2026:final-project" not in tasks or len(tasks) < 4:
        raise ValueError("The source no longer matches the Fall 2026 schedule layout.")
    if tasks["coms4995-2026:final-project"]["due"] != "2026-12-14":
        raise ValueError("The public schedule does not match the Fall 2026 offering.")
    return list(tasks.values())


def read_course_schedule() -> tuple[list[dict], str]:
    try:
        with urlopen(FETCH_URL, timeout=6) as response:
            if response.geturl().split("#", 1)[0] != FETCH_URL:
                raise ValueError("Unexpected source URL.")
            content = response.read(RESPONSE_LIMIT + 1)
        if len(content) > RESPONSE_LIMIT:
            raise ValueError("Schedule page is larger than expected.")
        return parse_course_schedule(content.decode("utf-8")), "live"
    except (URLError, OSError, ValueError):
        return json.loads(SNAPSHOT.read_text())["tasks"], "snapshot"
