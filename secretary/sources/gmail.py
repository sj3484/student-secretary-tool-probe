"""Layer 1 · Source: sign a student in to Gmail with read-only access and read course emails.

Sign-in uses the app's OAuth client (Desktop app type) from config.GMAIL_CLIENT_FILE,
or from the STUDENT_SECRETARY_GMAIL_CLIENT environment variable. The token stays in
memory for the app session and is revoked on sign-out; nothing is written to disk.
This module returns raw (id, subject, body) tuples; parsing happens in Layer 2.
"""

import base64
import os
from html.parser import HTMLParser
from pathlib import Path

from secretary.config import GMAIL_CLIENT_FILE

READ_ONLY = "https://www.googleapis.com/auth/gmail.readonly"
MESSAGES_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages"
PROFILE_URL = "https://gmail.googleapis.com/gmail/v1/users/me/profile"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
CLIENT_ENV = "STUDENT_SECRETARY_GMAIL_CLIENT"
# Which emails the app reads. Course mail has no fixed subject or sender and arrives mixed with personal
# mail, so the default reads the whole inbox except Gmail's Promotions and Social tabs; the screen in
# processing/email_screen.py then decides which of those emails are school mail. To narrow the search set
# STUDENT_SECRETARY_GMAIL_QUERY, for example 'in:inbox from:(columbia.edu OR edstem.org)' or 'label:Courses'.
QUERY = "in:inbox -category:promotions -category:social"
QUERY_ENV = "STUDENT_SECRETARY_GMAIL_QUERY"
MAX_MESSAGES = 100  # Per check; the result says when more matched.


def gmail_query() -> str:
    """The search the app runs: the environment variable if set, else the demo default."""
    return os.environ.get(QUERY_ENV, "").strip() or QUERY


def client_config() -> Path | None:
    """The app's OAuth client file: the environment variable if set, else the default file if it exists."""
    value = os.environ.get(CLIENT_ENV, "").strip()
    if value:
        return Path(value)
    return GMAIL_CLIENT_FILE if GMAIL_CLIENT_FILE.is_file() else None


def authorize(config: Path):
    """Open Google sign-in in the browser and return read-only credentials."""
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
        success_message="Signed in. You may close this tab and return to Student Secretary.",
        access_type="online",
        include_granted_scopes="false",
        prompt="select_account",
    )
    if set(credentials.granted_scopes or credentials.scopes or []) != {READ_ONLY}:
        raise PermissionError("Unexpected OAuth scopes. No Gmail requests were made.")
    return credentials


def sign_in(config: Path):
    """Return (credentials, Gmail address) after the student signs in."""
    from google.auth.transport.requests import AuthorizedSession

    credentials = authorize(config)
    with AuthorizedSession(credentials) as session:
        return credentials, account_email(session)


def account_email(session) -> str:
    """The signed-in Gmail address. gmail.readonly allows reading the mailbox profile."""
    response = session.get(PROFILE_URL, timeout=10)
    response.raise_for_status()
    return response.json()["emailAddress"]


def revoke(credentials) -> bool:
    """Ask Google to invalidate the token. Best effort: sign-out continues if this fails."""
    import requests

    try:
        response = requests.post(
            REVOKE_URL,
            params={"token": credentials.token},
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=5,
        )
        return response.status_code == 200
    except requests.RequestException:
        return False


def mime_text(part, mime_type: str) -> str:
    """The first inline body of this MIME type in a Gmail MIME tree, decoded."""
    value = part.get("body", {}).get("data")
    if part.get("mimeType") == mime_type and not part.get("filename") and value:
        payload = value + "=" * (-len(value) % 4)
        return base64.urlsafe_b64decode(payload).decode("utf-8", errors="replace")
    for child in part.get("parts", []):
        body = mime_text(child, mime_type)
        if body:
            return body
    return ""


class _HTMLText(HTMLParser):
    """Visible text of an HTML body: tags dropped, block elements become line breaks, scripts skipped."""

    BLOCKS = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "table", "blockquote"}

    def __init__(self):
        super().__init__()
        self.parts, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        elif tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self.skip:
            self.skip -= 1
        elif tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def plain_text(part) -> str:
    """The email's text: the text/plain part, or for an HTML-only email the HTML's visible text."""
    text = mime_text(part, "text/plain")
    if text:
        return text
    html = mime_text(part, "text/html")
    if not html:
        return ""
    reader = _HTMLText()
    reader.feed(html)
    return "\n".join(" ".join(line.split()) for line in "".join(reader.parts).splitlines() if line.strip())


def read_messages(
    session,
    query: str | None = None,
    limit: int = MAX_MESSAGES,
    *,
    after: int | None = None,
    skip=frozenset(),
    stats: dict | None = None,
    senders: dict | None = None,
    received: dict | None = None,
) -> list[tuple[str, str, str]]:
    """Return (id, subject, plain-text body) for messages matching the query.

    after: only messages Gmail received after this Unix time (seconds).
    skip: message IDs already read; their bodies are not downloaded again and they do not count toward the limit.
    stats, if given, receives how many unread messages were read and whether more remain.
    senders, if given, receives each message's From header by id (the screen and duplicate checks use it).
    received, if given, receives when Gmail got each message (Unix seconds), so a newer notice wins.
    """
    search = query or gmail_query()
    if after is not None:
        search += f" after:{int(after)}"
    # List newest first, page by page, until `limit` unread messages are found or the list ends.
    unread: list[str] = []
    page_token = None
    while True:
        params = {"q": search, "maxResults": 100}
        if page_token:
            params["pageToken"] = page_token
        response = session.get(MESSAGES_URL, params=params, timeout=10)
        response.raise_for_status()
        page = response.json()
        unread += [entry["id"] for entry in page.get("messages", []) if entry["id"] not in skip]
        page_token = page.get("nextPageToken")
        if not page_token or len(unread) >= limit:
            break
    more = len(unread) > limit or bool(page_token)
    ids = unread[:limit]
    if stats is not None:
        stats.update(unread=len(ids), more=more)
    messages = []
    for message_id in ids:
        response = session.get(f"{MESSAGES_URL}/{message_id}", params={"format": "full"}, timeout=10)
        response.raise_for_status()
        full = response.json()
        payload = full.get("payload", {})
        if received is not None and str(full.get("internalDate", "")).isdigit():
            received[message_id] = int(full["internalDate"]) // 1000
        headers = {h["name"].lower(): h["value"] for h in payload.get("headers", [])}
        if senders is not None:
            senders[message_id] = headers.get("from", "")
        messages.append((message_id, headers.get("subject", ""), plain_text(payload)))
    return messages
