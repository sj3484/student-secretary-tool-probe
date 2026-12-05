"""Layer 1 · Source: sign a student in to Gmail with read-only access and read course emails.

Sign-in uses the app's OAuth client (Desktop app type) from config.GMAIL_CLIENT_FILE,
or from the STUDENT_SECRETARY_GMAIL_CLIENT environment variable. The token stays in
memory for the app session and is revoked on sign-out; nothing is written to disk.
This module returns raw (id, subject, body) tuples; parsing happens in Layer 2.
"""

import base64
import os
from pathlib import Path

from secretary.config import GMAIL_CLIENT_FILE

READ_ONLY = "https://www.googleapis.com/auth/gmail.readonly"
MESSAGES_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages"
PROFILE_URL = "https://gmail.googleapis.com/gmail/v1/users/me/profile"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
CLIENT_ENV = "STUDENT_SECRETARY_GMAIL_CLIENT"
QUERY = 'in:inbox subject:"Student Secretary Test"'
MAX_MESSAGES = 20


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
