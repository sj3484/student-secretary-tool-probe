"""Verify Gmail read-only OAuth using the synthetic Student Secretary email."""

import argparse
import base64
from pathlib import Path

from sample_message import AMBIGUOUS_EXCERPT, BODY, SUBJECT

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


def read_sample(session):
    response = session.get(
        MESSAGES_URL,
        params={"q": f'in:inbox from:me to:me subject:"{SUBJECT}"', "maxResults": 10},
        timeout=10,
    )
    response.raise_for_status()
    for entry in response.json().get("messages", []):
        response = session.get(
            f"{MESSAGES_URL}/{entry['id']}", params={"format": "full"}, timeout=10
        )
        response.raise_for_status()
        message = response.json()
        payload = message.get("payload", {})
        subject = next(
            (
                header["value"]
                for header in payload.get("headers", [])
                if header["name"].lower() == "subject"
            ),
            "",
        )
        if subject == SUBJECT and message.get("id") == entry["id"]:
            body = plain_text(payload)
            if body.strip() == BODY:
                return message["id"], subject, body
    raise ValueError("Synthetic sample was not found in the inbox.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("client_config", type=Path, help="Path to an existing Desktop OAuth client JSON.")
    args = parser.parse_args()

    from google.auth.transport.requests import AuthorizedSession
    from google_auth_oauthlib.flow import InstalledAppFlow

    try:
        flow = InstalledAppFlow.from_client_secrets_file(args.client_config, [READ_ONLY])
        if flow.client_type != "installed":
            parser.exit(2, "Use an OAuth client with the Desktop app application type.\n")
        credentials = flow.run_local_server(
            host="127.0.0.1",
            port=0,
            open_browser=True,
            timeout_seconds=180,
            authorization_prompt_message=None,
            success_message="Authorization complete. You may close this tab.",
            access_type="online",
            include_granted_scopes="false",
        )
        if set(credentials.granted_scopes or credentials.scopes or []) != {READ_ONLY}:
            parser.exit(1, "Unexpected OAuth scopes. No Gmail requests made.\n")

        with AuthorizedSession(credentials) as session:
            message_id, subject, body = read_sample(session)
    except KeyboardInterrupt:
        parser.exit(130, "Gmail probe canceled.\n")
    except Exception as error:
        response = getattr(error, "response", None)
        status = f" HTTP {response.status_code}" if response is not None else ""
        parser.exit(1, f"Gmail probe failed ({type(error).__name__}{status}).\n")

    print(f"Gmail read-only sample verified: {subject}")
    print(f"Message ID present: {bool(message_id)}")
    print(f"Body contains the synthetic deadline: {AMBIGUOUS_EXCERPT in body}")
    print("PASS")


if __name__ == "__main__":
    main()
