"""Evaluate extraction, the live agent path (--live), the Gemini extraction and school-mail screen (--llm),
and the offline test suite (--tests)."""

import argparse
import json
import os
import re
import unittest
from pathlib import Path

from secretary.config import DEMO_DATE, TODAY_ENV
from secretary.processing.dedupe import title_key
from secretary.processing.email_parser import extract_tasks

# The benchmark and the live cases were labeled on the demo day; set the variable to run them on another.
os.environ.setdefault(TODAY_ENV, DEMO_DATE.isoformat())
BENCHMARK = Path(__file__).with_name("evaluation") / "benchmark.json"
# Proposal section 6: recall ≥ 0.90, precision ≥ 0.85, explicit dates and source links ≥ 0.90.
TARGETS = {"recall": 0.90, "precision": 0.85, "explicit_date_accuracy": 0.90, "link_accuracy": 0.90}


def ratio(hits: int, total: int) -> float | None:
    return round(hits / total, 4) if total else None


def match_key(title: str) -> str:
    """title_key with letters and digits split first, so "HW5" reads like "HW 5" (which is "homework 5")."""
    return title_key(re.sub(r"(?<=[A-Za-z])(?=\d)|(?<=\d)(?=[A-Za-z])", " ", title))


def find_label_match(label_title: str, by_key: dict[str, dict]) -> tuple[str | None, bool]:
    """The predicted task for a label: the same normalized title, or else (loose) a title with the same
    numbers that contains the label's, sits inside it, or shares a word with it that is not a number.
    A model names tasks in its own words ("Homework 3 submission" for "Homework 3"); the rule parser
    copies them. "Quiz 5" is never "Homework 5", and "Homework 3" is never "Homework 4"."""
    key = match_key(label_title)
    if key in by_key:
        return key, False
    words = set(key.split())
    numbers = {word for word in words if any(ch.isdigit() for ch in word)}
    names = words - numbers
    for other in by_key:
        other_words = set(other.split())
        other_numbers = {word for word in other_words if any(ch.isdigit() for ch in word)}
        if numbers != other_numbers:
            continue
        if key in other or other in key or names & other_words:
            return other, True
    return None, False


def grade(predictions: dict[int, list[dict]] | None = None) -> dict:
    """Compare extracted tasks with the labels: task found, date, link, category, and review flag.

    predictions: {case number: tasks} from another extractor (the Gemini path); by default the rule parser.
    """
    cases = json.loads(BENCHMARK.read_text(encoding="utf-8"))
    counts = dict.fromkeys(
        ["labeled", "predicted", "matched", "dates", "dates_ok", "links", "links_ok", "category_ok",
         "flags", "flags_caught", "unflagged", "false_flags", "loose"], 0,
    )
    misses = []
    for number, case in enumerate(cases, start=1):
        if predictions is None:
            predicted = extract_tasks(f"case-{number}", case["subject"], case["text"])
        else:
            predicted = predictions.get(number, [])
        by_key = {match_key(task["title"]): task for task in predicted}
        counts["labeled"] += len(case["tasks"])
        counts["predicted"] += len(predicted)
        problems = []
        for label in case["tasks"]:
            key, loose = find_label_match(label["title"], by_key)
            if key is None:
                problems.append(f"missed {label['title']!r}")
                continue
            task = by_key.pop(key)
            counts["matched"] += 1
            counts["loose"] += loose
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
        "loose_title_matches": counts["loose"],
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
        help="Run the end-to-end agent cases against Gemini and save evaluation/agent_results.json "
        "(with STUDENT_SECRETARY_MODEL=claude: Claude Haiku, saved to evaluation/agent_results_claude.json).",
    )
    cli.add_argument(
        "--llm", action="store_true",
        help="Run the 50-email benchmark through Gemini extraction and the school-mail screen set through "
             "Gemini (about 10 requests); saves evaluation/llm_results.json.",
    )
    cli.add_argument("--trials", type=int, default=2, help="Trials per agent case (default 2).")
    cli.add_argument("--delay", type=float, default=4.0, help="Seconds between live calls (free-tier pacing).")
    cli.add_argument("--cases", nargs="*", help="Run only these agent case IDs.")
    args = cli.parse_args()
    print(json.dumps(grade(), indent=2))
    if args.llm:
        from secretary.models import configured_model, provider

        if configured_model() is None:
            raise SystemExit("Set ANTHROPIC_API_KEY to run --llm with STUDENT_SECRETARY_MODEL=claude."
                             if provider() == "claude" else "Set GEMINI_API_KEY from a free-tier Gemini project to run --llm.")
        from evaluation.llm_eval import evaluate_llm

        report = evaluate_llm(delay=args.delay)
        print(json.dumps(report["summary"], indent=2, ensure_ascii=False))
    if args.live:
        from secretary.models import configured_model, provider

        if configured_model() is None:
            raise SystemExit("Set ANTHROPIC_API_KEY to run --live with STUDENT_SECRETARY_MODEL=claude."
                             if provider() == "claude" else "Set GEMINI_API_KEY from a free-tier Gemini project to run --live.")
        from evaluation.agent_eval import evaluate_agent

        report = evaluate_agent(trials=args.trials, delay=args.delay, case_ids=args.cases, save=not args.cases)
        print(json.dumps(report["summary"], indent=2, ensure_ascii=False))
    if args.tests:
        result = unittest.TextTestRunner(verbosity=1).run(unittest.defaultTestLoader.discover("tests", top_level_dir=str(Path(__file__).parent)))
        raise SystemExit(not result.wasSuccessful())
