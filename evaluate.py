"""Evaluate extraction, the live agent path (--live), and the offline test suite (--tests)."""

import argparse
import json
import os
import unittest
from pathlib import Path

from secretary.processing.dedupe import title_key
from secretary.processing.email_parser import extract_tasks

BENCHMARK = Path(__file__).with_name("evaluation") / "benchmark.json"
# Proposal section 6: recall ≥ 0.90, precision ≥ 0.85, explicit dates and source links ≥ 0.90.
TARGETS = {"recall": 0.90, "precision": 0.85, "explicit_date_accuracy": 0.90, "link_accuracy": 0.90}


def ratio(hits: int, total: int) -> float | None:
    return round(hits / total, 4) if total else None


def grade() -> dict:
    """Compare extracted tasks with the labels: task found, date, link, category, and review flag."""
    cases = json.loads(BENCHMARK.read_text(encoding="utf-8"))
    counts = dict.fromkeys(
        ["labeled", "predicted", "matched", "dates", "dates_ok", "links", "links_ok", "category_ok",
         "flags", "flags_caught", "unflagged", "false_flags"], 0,
    )
    misses = []
    for number, case in enumerate(cases, start=1):
        predicted = extract_tasks(f"case-{number}", case["subject"], case["text"])
        by_key = {title_key(task["title"]): task for task in predicted}
        counts["labeled"] += len(case["tasks"])
        counts["predicted"] += len(predicted)
        problems = []
        for label in case["tasks"]:
            task = by_key.pop(title_key(label["title"]), None)
            if task is None:
                problems.append(f"missed {label['title']!r}")
                continue
            counts["matched"] += 1
            if label["due"] is not None:
                counts["dates"] += 1
                counts["dates_ok"] += task["due"] == label["due"]
            elif task["due"] is not None:
                problems.append(f"guessed a date for {label['title']!r}")
            # Source link: the link the email gives for this task (most emails give none).
            counts["links"] += 1
            counts["links_ok"] += task["link"] == label.get("link")
            counts["category_ok"] += task["category"] == label["category"]
            if label.get("review"):
                counts["flags"] += 1
                counts["flags_caught"] += task["review"] is not None
            else:
                counts["unflagged"] += 1
                counts["false_flags"] += task["review"] is not None
            for field, wanted in (("due", label["due"]), ("link", label.get("link")), ("category", label["category"])):
                if task[field] != wanted:
                    problems.append(f"{label['title']!r} {field} {task[field]!r} ≠ {wanted!r}")
            if bool(label.get("review")) != (task["review"] is not None):
                problems.append(f"{label['title']!r} review {task['review']!r}")
        problems += [f"extra task {task['title']!r}" for task in by_key.values()]
        if problems:
            misses.append({"case": number, "subject": case["subject"], "problems": problems})
    report = {
        "cases": len(cases),
        "irrelevant_cases": sum(not case["tasks"] for case in cases),
        "labeled_tasks": counts["labeled"],
        "predicted_tasks": counts["predicted"],
        "matched_tasks": counts["matched"],
        "precision": ratio(counts["matched"], counts["predicted"]),
        "recall": ratio(counts["matched"], counts["labeled"]),
        "explicit_date_accuracy": ratio(counts["dates_ok"], counts["dates"]),
        "link_accuracy": ratio(counts["links_ok"], counts["links"]),
        "links_in_labels": sum(bool(label.get("link")) for case in cases for label in case["tasks"]),
        "category_accuracy": ratio(counts["category_ok"], counts["matched"]),
        "review_flag_recall": ratio(counts["flags_caught"], counts["flags"]),
        "false_review_flag_rate": ratio(counts["false_flags"], counts["unflagged"]),
        "misses": misses,
    }
    report["meets_proposal_targets"] = all((report[name] or 0) >= target for name, target in TARGETS.items())
    return report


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
