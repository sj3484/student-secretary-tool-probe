import base64
import unittest
from unittest.mock import Mock

from experiments.gmail_probe import MESSAGES_URL, read_sample
from secretary.sources.sample_inbox import BODY, SUBJECT


class GmailProbeTest(unittest.TestCase):
    def test_reads_only_the_matching_synthetic_message(self):
        session = Mock()
        inbox = Mock()
        inbox.json.return_value = {"messages": [{"id": "sample-id"}]}
        message = Mock()
        encoded = base64.urlsafe_b64encode(BODY.encode()).decode().rstrip("=")
        message.json.return_value = {
            "id": "sample-id",
            "payload": {
                "mimeType": "multipart/alternative",
                "headers": [{"name": "Subject", "value": SUBJECT}],
                "parts": [{"mimeType": "text/plain", "body": {"data": encoded}}],
            },
        }
        session.get.side_effect = [inbox, message]

        self.assertEqual(read_sample(session), ("sample-id", SUBJECT, BODY))
        self.assertEqual([request.args[0] for request in session.get.call_args_list],
                         [MESSAGES_URL, f"{MESSAGES_URL}/sample-id"])


if __name__ == "__main__":
    unittest.main()
