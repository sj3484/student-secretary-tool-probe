import unittest
from datetime import date
from pathlib import Path

from streamlit.testing.v1 import AppTest

APP = Path(__file__).resolve().parents[1] / "experiments" / "date_interaction.py"


class DateInteractionTest(unittest.TestCase):
    def click(self, app, label):
        next(button for button in app.button if button.label == label).click().run()
        self.assertFalse(app.exception)

    def confirm_date(self, app):
        app.date_input[0].set_value(date(2026, 12, 10))
        self.click(app, "Confirm date")
        self.assertIn("Homework 3 · December 10, 2026", [item.value for item in app.markdown])

    def test_import_asks_immediately(self):
        app = AppTest.from_file(str(APP), default_timeout=30).run()
        self.click(app, "Import sample emails")
        self.assertEqual(len(app.date_input), 1)
        self.assertNotIn("Read Section 4 · December 9, 2026", [item.value for item in app.markdown])
        self.confirm_date(app)

    def test_review_keeps_other_tasks_visible_and_asks_at_planning(self):
        app = AppTest.from_file(str(APP), default_timeout=30).run()
        app.radio[0].set_value("Review before planning").run()
        self.click(app, "Import sample emails")
        self.assertFalse(app.date_input)
        self.assertEqual(app.warning[0].value, "Homework 3 · due date unconfirmed")
        self.assertIn("Read Section 4 · December 9, 2026", [item.value for item in app.markdown])

        self.click(app, "Build plan")
        self.assertEqual(len(app.date_input), 1)
        self.confirm_date(app)
        self.assertFalse(app.warning)
        self.assertEqual(app.success[0].value, "Both tasks have dates and are ready to plan.")


if __name__ == "__main__":
    unittest.main()
