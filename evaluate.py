"""Evaluate extraction, the live agent path (--live), and the offline test suite (--tests)."""

import argparse
import json
import os
import unittest
from pathlib import Path

from secretary.processing.email_parser import parse_email_task

BENCHMARK = Path(__file__).with_name("evaluation") / "benchmark.json"


def grade() -> dict:
    labels = json.loads(BENCHMARK.read_text())
    expected_count = predicted_count = correct = date_total = date_correct = 0
    misses = []
    for index, (subject, text, title, due) in enumerate(labels):
        result = parse_email_task(str(index), subject, text)
        expected_count += title is not None
        predicted_count += result is not None
        matched = bool(result and title and result["title"].casefold() == title.casefold())
        correct += matched
        if due is not None:
            date_total += 1
            date_correct += bool(matched and result["due"] == due)
        if (title and not matched) or (not title and result) or (matched and result["due"] != due):
            misses.append({"case": index + 1, "label": subject})
    return {
        "cases": len(labels),
        "matched_tasks": correct,
        "predicted_tasks": predicted_count,
        "labeled_tasks": expected_count,
        "precision": round(correct / predicted_count, 4),
        "recall": round(correct / expected_count, 4),
        "explicit_dates_correct": date_correct,
        "explicit_dates_total": date_total,
        "explicit_date_accuracy": round(date_correct / date_total, 4),
        "misses": misses,
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--tests", action="store_true", help="Run the offline test suite too.")
    cli.add_argument(
        "--live", action="store_true",
        help="Run the end-to-end agent cases against Gemini and save evaluation/agent_results.json.",
    )
    cli.add_argument("--trials", type=int, default=2, help="Trials per agent case (default 2).")
    cli.add_argument("--delay", type=float, default=4.0, help="Seconds between live calls (free-tier pacing).")
    cli.add_argument("--cases", nargs="*", help="Run only these agent case IDs.")
    args = cli.parse_args()
    print(json.dumps(grade(), indent=2))
    if args.live:
        if not (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")):
            raise SystemExit("Set GEMINI_API_KEY from a free-tier Gemini project to run --live.")
        from evaluation.agent_eval import evaluate_agent

        report = evaluate_agent(trials=args.trials, delay=args.delay, case_ids=args.cases, save=not args.cases)
        print(json.dumps(report["summary"], indent=2, ensure_ascii=False))
    if args.tests:
        result = unittest.TextTestRunner(verbosity=1).run(unittest.defaultTestLoader.discover("tests", top_level_dir=str(Path(__file__).parent)))
        raise SystemExit(not result.wasSuccessful())
