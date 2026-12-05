"""Read course emails from Gmail (read-only) and turn them into task records.

Message bodies are parsed only by the regex parser in tasks.py. They are never
sent to the language model. The OAuth token stays in memory for the app session.
"""

import base64
import os
import re
from pathlib import Path

from secretary.tasks import list_tasks, parse_email_task

READ_ONLY = "https://www.googleapis.com/auth/gmail.readonly"
MESSAGES_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages"


def plain_text(part):
    """Return an inline text/plain body from a Gmail MIME tree."""
    value = part.get("body", {}).get("data")
    if part.get("mimeType") == "text/plain" and not part.get("filename") and value:
        payload = value + "=" * (-len(value) % 4)
        return base64.urlsafe_b64decode(payload).decode("utf-8")
    for child in part.get("parts", []):
        body = plain_text(child)
        if body:
            return body
    return ""


CLIENT_ENV = "STUDENT_SECRETARY_GMAIL_CLIENT"
QUERY = 'in:inbox subject:"Student Secretary Test"'
MAX_MESSAGES = 20


def client_config() -> Path | None:
    """Return the Desktop OAuth client JSON path, if one is configured."""
    value = os.environ.get(CLIENT_ENV, "").strip()
    return Path(value) if value else None


def authorize(config: Path):
    """Open the browser for Google sign-in and return read-only credentials."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    flow = InstalledAppFlow.from_client_secrets_file(config, [READ_ONLY])
    if flow.client_type != "installed":
        raise ValueError("Use an OAuth client with the Desktop app application type.")
    credentials = flow.run_local_server(
        host="127.0.0.1",
        port=0,
        open_browser=True,
        timeout_seconds=180,
        authorization_prompt_message=None,
        success_message="Authorization complete. You may close this tab and return to Student Secretary.",
        access_type="online",
        include_granted_scopes="false",
    )
    if set(credentials.granted_scopes or credentials.scopes or []) != {READ_ONLY}:
        raise PermissionError("Unexpected OAuth scopes. No Gmail requests were made.")
    return credentials


def message_records(message_id: str, subject: str, body: str) -> list[dict]:
    """Parse every sentence that names a deadline. One email can hold several tasks."""
    text = " ".join(body.split())
    records = []
    for index, sentence in enumerate(re.split(r"(?<=[.!?]) ", text)):
        record = parse_email_task(f"gmail:{message_id}:{index}", subject, sentence)
        if record is not None:
            records.append(record)
    return records


def read_messages(session, query: str = QUERY, limit: int = MAX_MESSAGES) -> list[tuple[str, str, str]]:
    """Return (id, subject, plain-text body) for inbox messages matching the query."""
    response = session.get(MESSAGES_URL, params={"q": query, "maxResults": limit}, timeout=10)
    response.raise_for_status()
    messages = []
    for entry in response.json().get("messages", []):
        response = session.get(f"{MESSAGES_URL}/{entry['id']}", params={"format": "full"}, timeout=10)
        response.raise_for_status()
        payload = response.json().get("payload", {})
        subject = next(
            (h["value"] for h in payload.get("headers", []) if h["name"].lower() == "subject"), ""
        )
        messages.append((entry["id"], subject, plain_text(payload)))
    return messages


def gmail_records(session, database: Path) -> tuple[list[dict], int]:
    """Parse matching messages. Skip tasks already saved with the same title and date."""
    saved = {(task["title"].casefold(), task["due"]) for task in list_tasks(database)}
    messages = read_messages(session)
    records = []
    for message in messages:
        for record in message_records(*message):
            key = (record["title"].casefold(), record["due"])
            if key not in saved:
                saved.add(key)
                records.append(record)
    return records, len(messages)


def fetch_gmail_records(credentials, database: Path) -> tuple[list[dict], int]:
    from google.auth.transport.requests import AuthorizedSession

    with AuthorizedSession(credentials) as session:
        return gmail_records(session, database)
