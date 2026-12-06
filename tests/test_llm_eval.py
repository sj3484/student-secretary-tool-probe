"""The Gemini evaluation runner (evaluate.py --llm) with scripted models: grading of another extractor's
tasks, the screening score, and that a run that loses a batch is reported but never saved.

Nothing here calls Gemini; the real numbers come from `python evaluate.py --llm`."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import FunctionModel

import evaluation.llm_eval as llm_eval
from evaluate import find_label_match, grade, match_key


def scripted(school: bool):
    """Answers the screen with one verdict for every email, and extraction with no tasks."""

    def respond(messages, info):
        prompt = messages[-1].parts[-1].content
        emails = json.loads(prompt.split("<emails>", 1)[1].rsplit("</emails>", 1)[0])
        if "opening" in emails[0]:
            args = {"verdicts": [{"message_id": e["id"], "school": school} for e in emails]}
        else:
            args = {"tasks": []}
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, args)])

    return FunctionModel(respond)


def failing(messages, info):
    raise OSError("quota")


class MatchTest(unittest.TestCase):
    def test_same_title_matches_exactly(self):
        self.assertEqual(find_label_match("Homework 3", {match_key("Homework 3"): {}}), (match_key("Homework 3"), False))

    def test_model_wording_matches_loosely(self):
        tasks = {match_key("Homework 3 submission"): {}}
        key, loose = find_label_match("Homework 3", tasks)
        self.assertEqual(key, match_key("Homework 3 submission"))
        self.assertTrue(loose)

    def test_a_different_number_does_not_match(self):
        self.assertEqual(find_label_match("Homework 3", {match_key("Homework 4"): {}}), (None, False))

    def test_abbreviation_matches_exactly(self):
        self.assertEqual(find_label_match("Homework 5", {match_key("HW5"): {}}), (match_key("HW5"), False))

    def test_same_number_with_another_name_does_not_match(self):
        self.assertEqual(find_label_match("Homework 5", {match_key("Quiz 5"): {}}), (None, False))

    def test_unrelated_title_does_not_match(self):
        self.assertEqual(find_label_match("Homework 3", {match_key("Tuition payment"): {}}), (None, False))


class GradeTest(unittest.TestCase):
    def test_rule_parser_still_meets_the_targets(self):
        report = grade()
        self.assertTrue(report["meets_proposal_targets"])
        self.assertEqual(report["loose_title_matches"], 0)

    def test_an_extractor_that_finds_nothing_misses_every_task(self):
        report = grade({})
        self.assertEqual(report["matched_tasks"], 0)
        self.assertEqual(report["recall"], 0)
        self.assertFalse(report["meets_proposal_targets"])


class RunTest(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.results = folder / "llm_results.json"
        self.enterContext(patch.object(llm_eval, "RESULTS", self.results))
        self.enterContext(patch.object(llm_eval, "RETRY_WAIT", 0))

    def run_with(self, model):
        with patch.object(llm_eval, "default_model", return_value=model):
            return llm_eval.evaluate_llm(delay=0)

    def test_complete_run_is_scored_and_saved(self):
        report = self.run_with(scripted(school=True))
        self.assertTrue(report["summary"]["complete"])
        self.assertEqual(report["screen"]["gemini"]["school_kept"], "12/12")
        self.assertEqual(report["screen"]["gemini"]["personal_set_aside"], "0/12")
        self.assertEqual(report["extraction"]["matched_tasks"], 0)
        self.assertEqual(json.loads(self.results.read_text())["summary"]["complete"], True)

    def test_rules_lean_toward_keeping_mail(self):
        report = self.run_with(scripted(school=False))
        rules = report["screen"]["rules"]
        self.assertEqual((rules["school_kept"], rules["personal_set_aside"]), ("10/12", "6/12"))
        self.assertEqual(report["screen"]["gemini"]["personal_set_aside"], "12/12")

    def test_a_lost_batch_is_reported_and_not_saved(self):
        report = self.run_with(FunctionModel(failing))
        self.assertFalse(report["summary"]["complete"])
        self.assertTrue(report["summary"]["failed_batches"])
        self.assertIn("Not saved", report["summary"]["note"])
        self.assertFalse(self.results.exists())


if __name__ == "__main__":
    unittest.main()
