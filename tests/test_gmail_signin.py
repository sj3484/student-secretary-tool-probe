import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from streamlit.testing.v1 import AppTest

from secretary.sources import gmail
from secretary.storage.task_store import set_gmail_check

APP = str(Path(__file__).resolve().parents[1] / "app.py")
ACCOUNT = "4995student@gmail.com"


class FakeCredentials:
    def __init__(self, valid=True):
        self.valid = valid
        self.token = "fake-token"


class ClientConfigTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.default = Path(self.folder.name) / "gmail_client.json"
        self.env = patch.dict(os.environ, {}, clear=False)
        self.env.start()
        os.environ.pop(gmail.CLIENT_ENV, None)

    def tearDown(self):
        self.env.stop()
        self.folder.cleanup()

    def test_missing_client_file_means_not_set_up(self):
        with patch.object(gmail, "GMAIL_CLIENT_FILE", self.default):
            self.assertIsNone(gmail.client_config())

    def test_default_client_file_is_used_without_any_setting(self):
        self.default.write_text("{}")
        with patch.object(gmail, "GMAIL_CLIENT_FILE", self.default):
            self.assertEqual(gmail.client_config(), self.default)

    def test_environment_variable_wins(self):
        os.environ[gmail.CLIENT_ENV] = "C:/elsewhere/client.json"
        self.assertEqual(gmail.client_config(), Path("C:/elsewhere/client.json"))

    def test_account_email_reads_the_profile(self):
        session = Mock()
        session.get.return_value.json.return_value = {"emailAddress": ACCOUNT}
        self.assertEqual(gmail.account_email(session), ACCOUNT)
        self.assertEqual(session.get.call_args.args[0], gmail.PROFILE_URL)


class SignInScreenTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {"STUDENT_SECRETARY_DB": str(Path(self.folder.name) / "t.sqlite3")})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.folder.cleanup()

    def app(self):
        return AppTest.from_file(APP, default_timeout=30)

    @staticmethod
    def labels(at):
        return [button.label for button in at.button]

    def test_sign_in_is_always_offered(self):
        with patch.object(gmail, "client_config", return_value=None):
            at = self.app().run()
        self.assertIn("Sign in with Google", self.labels(at))
        self.assertNotIn("Sync Gmail", self.labels(at))

    def test_missing_setup_explains_instead_of_crashing(self):
        with patch.object(gmail, "client_config", return_value=None):
            at = self.app().run()
            next(b for b in at.button if b.label == "Sign in with Google").click().run()
        self.assertFalse(at.exception)
        self.assertIn("gmail_client.json", at.warning[0].value)

    def test_sign_in_shows_account_then_sign_out_revokes(self):
        with patch.object(gmail, "client_config", return_value=Path("client.json")), \
                patch.object(gmail, "sign_in", return_value=(FakeCredentials(), ACCOUNT)), \
                patch.object(gmail, "revoke", return_value=True) as revoke, \
                patch.object(gmail, "read_messages", return_value=[]), \
                patch("google.auth.transport.requests.AuthorizedSession"):
            at = self.app().run()
            next(b for b in at.button if b.label == "Sign in with Google").click().run()
            self.assertTrue(any(ACCOUNT.split("@")[0] in m.value for m in at.markdown))
            self.assertIn("Sync Gmail", self.labels(at))

            next(b for b in at.button if b.label == "Sign out").click().run()
        revoke.assert_called_once()
        self.assertIn("Sign in with Google", self.labels(at))
        self.assertNotIn("gmail_credentials", at.session_state)

    def test_each_sign_in_automatically_reads_seven_days_regardless_of_last_check(self):
        database = Path(os.environ["STUDENT_SECRETARY_DB"])
        for gap in (None, 1, 30):
            with self.subTest(gap=gap), \
                    patch.object(gmail, "client_config", return_value=Path("client.json")), \
                    patch.object(gmail, "sign_in", return_value=(FakeCredentials(), ACCOUNT)), \
                    patch.object(gmail, "read_messages", return_value=[]) as read, \
                    patch("google.auth.transport.requests.AuthorizedSession"):
                if gap is not None:
                    set_gmail_check(database, ACCOUNT, int(time.time()) - gap * 86400)
                at = self.app().run()
                at.session_state["gmail_continue_from"] = int(time.time()) - 45 * 86400
                next(b for b in at.button if b.label == "Sign in with Google").click().run()
                self.assertFalse(at.exception)
                read.assert_called_once()
                self.assertAlmostEqual(read.call_args.kwargs["after"], time.time() - 7 * 86400, delta=60)
                self.assertIn("Read from this date", self.labels(at))
                self.assertFalse(any("Read all" in b.label or "Only the last" in b.label for b in at.button))

    def test_expired_session_asks_to_sign_in_again(self):
        at = self.app()
        at.session_state["gmail_credentials"] = FakeCredentials(valid=False)
        at.session_state["gmail_account"] = ACCOUNT
        at.run()
        self.assertIn("Sign in with Google", self.labels(at))


if __name__ == "__main__":
    unittest.main()
