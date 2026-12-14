"""A payment notice whose link is not tied to the task must not say "No payment link" when the email
carries one, least of all a look-alike payment page (found in the live Gmail test of 2026-12-12)."""
import unittest

from secretary.processing.email_parser import extract_tasks, unattached_link_problem
from secretary.processing.llm_extractor import ProposedTask, extract_with_model, verify

# Gmail wraps a link in the plain-text body of a sent message as google.com/url?q=<real link>.
WRAPPED = ("https://www.google.com/url?q=http://columbia-edu.pay-portal.co/spring"
           "&source=gmail&ust=1797206767077000&sa=E")
SUBJECT = "COMS 4995 spring tuition notice"
BODY = f"Spring tuition balance due December 22. Pay now: {WRAPPED}"
TUITION = ProposedTask(message_id="m", title="Spring tuition", category="payment", due=None,
                       evidence="Spring tuition balance due December 22.")


class StubModel:
    """Stands in for ask_model: extract_with_model only needs the proposed tasks."""


class PaymentLinkTest(unittest.TestCase):
    def test_a_lone_task_takes_the_wrapped_link_and_is_flagged(self):
        record, _ = verify(TUITION, ("m", SUBJECT, BODY), 0)
        self.assertEqual(record["link"], WRAPPED)
        self.assertIn("columbia-edu.pay-portal.co", record["review"])
        self.assertNotIn("No payment link", record["review"])

    def test_a_task_proposed_twice_still_counts_as_alone(self):
        import secretary.processing.llm_extractor as extractor
        original = extractor.ask_model
        extractor.ask_model = lambda messages, model, corrections=None: [TUITION, TUITION]
        try:
            result = extract_with_model([("m", SUBJECT, BODY)], StubModel())
        finally:
            extractor.ask_model = original
        records = result["m"]["records"]
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["link"], WRAPPED)
        self.assertNotIn("No payment link", records[0]["review"])

    def test_an_unattached_suspicious_link_is_named_not_hidden(self):
        record, _ = verify(TUITION, ("m", SUBJECT, BODY), 0, alone=False)
        self.assertIsNone(record["link"])  # never attached when it may belong to another task
        self.assertIn("Suspicious link in this email (columbia-edu.pay-portal.co)", record["review"])
        self.assertIn("pay only through the official portal", record["review"])

    def test_an_unattached_safe_link_points_to_the_email(self):
        self.assertEqual(unattached_link_problem(["https://sfs.columbia.edu/pay", "https://ssol.columbia.edu"], "payment"),
                         "Payment link not attached to this task: open the email to check it")

    def test_no_link_at_all_still_says_so(self):
        self.assertEqual(unattached_link_problem([], "payment"), "No payment link: pay only through the official portal")
        self.assertIsNone(unattached_link_problem(["http://bit.ly/x"], "assignment"))

    def test_the_rule_parser_says_the_same(self):
        body = ("Lab 4 is due December 15 at noon. Your lab fee of $30 is due December 18. "
                "Pay here: http://columbia-edu.pay-portal.co/fee Questions: https://courseworks.columbia.edu/lab")
        fee = next(r for r in extract_tasks("m", "COMS 4111 lab", body) if r["category"] == "payment")
        self.assertIsNone(fee["link"])
        self.assertIn("Suspicious link in this email (columbia-edu.pay-portal.co)", fee["review"])


if __name__ == "__main__":
    unittest.main()
