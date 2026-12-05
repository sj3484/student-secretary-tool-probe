"""Layer 2 · Processing: extract task records from email text with a regex. Email text never reaches the model."""

import re
from datetime import date, datetime
from zoneinfo import ZoneInfo


def parse_email_task(source_id: str, subject: str, body: str) -> dict | None:
    """Convert one sample-course announcement to a pending or dated task."""
    text = " ".join(body.split())
    match = re.search(
        r"(?:^|(?<=[.!?]) )(?P<title>[^.?!]{1,160}?) (?:is due|was moved to) "
        r"(?P<deadline>[^.?!]{1,80})(?=[.!?](?: |$)|$)",
        text,
        flags=re.IGNORECASE,
    )
    if match is None:
        return None
    value = match["deadline"].strip()
    if not re.match(r"\d|(?:this|next) (?:week|month)\b|(?:soon|tomorrow|TBD)\b", value, re.I):
        return None
    try:
        try:
            deadline = date.fromisoformat(value)
        except ValueError:
            timestamp = datetime.fromisoformat(value)
            if timestamp.tzinfo is None:
                raise ValueError("An exact timestamp requires an offset.")
            deadline = timestamp.astimezone(ZoneInfo("America/New_York")).date()
    except ValueError:
        deadline = None
    return {
        "source_id": source_id,
        "source_subject": subject,
        "source_url": None,
        "title": match["title"].strip(),
        "due": deadline.isoformat() if deadline else None,
        "excerpt": f"{match['title'].strip()} {match[0].split(match['title'], 1)[-1].strip()}.",
    }


def message_records(message_id: str, subject: str, body: str) -> list[dict]:
    """Parse every sentence that names a deadline. One email can hold several tasks."""
    text = " ".join(body.split())
    records = []
    for index, sentence in enumerate(re.split(r"(?<=[.!?]) ", text)):
        record = parse_email_task(f"gmail:{message_id}:{index}", subject, sentence)
        if record is not None:
            records.append(record)
    return records
