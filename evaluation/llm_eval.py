"""The two Gemini steps on the data path, measured with the real model: extraction and the school-mail screen.

    python evaluate.py --llm

1. Extraction. The 50-email benchmark goes through `extract_with_model` (Gemini proposes, `verify` checks
   every task against the email) in batches of EXTRACT_BATCH, and is graded with the same labels and
   targets as the rule parser. A sync sends one email per request; batching here keeps the run to about
   7 requests on the free tier, with the same instructions and checks.
2. School-mail screen. `screen_benchmark.json` holds 24 emails with a sender: 12 school (professors, TAs and
   classmates, course platforms, university offices) and 12 personal, half of which use words such as
   "due", "class", or "final". Each goes to the screening model exactly as a Gmail sync sends it (sender,
   subject, first SCREEN_CHARS characters), about 2 requests. The rules are scored on the same set.

A run that loses a batch to the provider (after one retry) is reported but not saved, so the saved file
always describes a complete run.
"""

import json
import time
from datetime import datetime, timezone
from pathlib import Path

from secretary.config import GEMINI_BACKUP_MODEL, GEMINI_MODEL
from secretary.models import model_label, provider
from secretary.processing.email_screen import SCREEN_BATCH, rule_screen
from secretary.processing.email_screen import ask_model as ask_screen
from secretary.processing.llm_extractor import EXTRACT_BATCH, default_model, extract_with_model

HERE = Path(__file__).parent
BENCHMARK = HERE / "benchmark.json"
SCREEN_SET = HERE / "screen_benchmark.json"
RESULTS = HERE / "llm_results.json"
CLAUDE_RESULTS = HERE / "llm_results_claude.json"  # testing switch runs never overwrite the Gemini results
RETRY_WAIT = 60  # Seconds before the one retry of a failed batch (free-tier limits are per minute).


def call(step, delay: float, log: list):
    """Run one model request; on failure wait and retry once. Returns (result, error name or None)."""
    for attempt in (1, 2):
        try:
            result = step()
            log.append("ok")
            time.sleep(delay)
            return result, None
        except Exception as error:  # Any provider failure: the run records it instead of crashing.
            log.append(type(error).__name__)
            if attempt == 1:
                time.sleep(RETRY_WAIT)
            else:
                return None, type(error).__name__
    return None, "unreachable"


def run_extraction(model, delay: float) -> tuple[dict[int, list[dict]], list[dict], list[str], list[str]]:
    """({case number: verified tasks}, rejected proposals, failed batches, request log)."""
    cases = json.loads(BENCHMARK.read_text(encoding="utf-8"))
    messages = [(f"case-{n}", case["subject"], case["text"]) for n, case in enumerate(cases, start=1)]
    predictions, rejected, failed, log = {}, [], [], []
    for start in range(0, len(messages), EXTRACT_BATCH):
        batch = messages[start:start + EXTRACT_BATCH]
        found, error = call(lambda: extract_with_model(batch, model, gmail=False), delay, log)
        if error:
            failed.append(f"cases {start + 1}-{start + len(batch)}: {error}")
            continue
        for message_id, entry in found.items():
            number = int(message_id.split("-")[1])
            predictions[number] = entry["records"]
            rejected += [{"case": number, "reason": reason} for reason in entry["rejected"]]
    return predictions, rejected, failed, log


def score_screen(cases: list[dict], verdicts: dict[str, bool]) -> dict:
    """How many school emails were kept and personal ones set aside, with every wrong verdict."""
    school = [c for c in cases if c["school"]]
    personal = [c for c in cases if not c["school"]]
    wrong = [
        {"id": c["id"], "sender": c["sender"], "subject": c["subject"], "expected": "school" if c["school"] else "personal",
         **({"note": c["note"]} if c.get("note") else {})}
        for c in cases if verdicts[c["id"]] != c["school"]
    ]
    kept = sum(verdicts[c["id"]] for c in school)
    set_aside = sum(not verdicts[c["id"]] for c in personal)
    return {
        "accuracy": round((kept + set_aside) / len(cases), 4),
        "school_kept": f"{kept}/{len(school)}",
        "school_recall": round(kept / len(school), 4),
        "personal_set_aside": f"{set_aside}/{len(personal)}",
        "wrong": wrong,
    }


def run_screen(model, delay: float) -> tuple[dict, list[str], list[str]]:
    """(screen report for Gemini and for the rules, failed batches, request log)."""
    cases = json.loads(SCREEN_SET.read_text(encoding="utf-8"))
    for number, case in enumerate(cases, start=1):
        case["id"] = f"s{number}"
    senders = {c["id"]: c["sender"] for c in cases}
    messages = [(c["id"], c["subject"], c["text"]) for c in cases]
    by_rules = {c["id"]: rule_screen(c["sender"], c["subject"], c["text"]) for c in cases}
    verdicts, failed, log = {}, [], []
    for start in range(0, len(messages), SCREEN_BATCH):
        batch = messages[start:start + SCREEN_BATCH]
        found, error = call(lambda: ask_screen(batch, senders, model), delay, log)
        if error:
            failed.append(f"emails {start + 1}-{start + len(batch)}: {error}")
            continue
        verdicts.update(found)
    omitted = [i for i in by_rules if i not in verdicts]
    # As in a sync: an email the model leaves out is decided by the rules.
    as_synced = {i: verdicts.get(i, by_rules[i]) for i in by_rules}
    report = {
        "emails": len(cases),
        "gemini": {**score_screen(cases, as_synced), "omitted_by_model": len(omitted)},
        "rules": score_screen(cases, by_rules),
    }
    return report, failed, log


def evaluate_llm(delay: float = 4.0, save: bool = True) -> dict:
    """Run both measurements and save evaluation/llm_results.json when no batch was lost."""
    from evaluate import TARGETS, grade

    model = default_model()
    claude = provider() == "claude"
    if model is None:
        raise SystemExit("Set ANTHROPIC_API_KEY to run --llm with STUDENT_SECRETARY_MODEL=claude." if claude
                         else "Set GEMINI_API_KEY to run the Gemini evaluation.")
    predictions, rejected, extract_failed, extract_log = run_extraction(model, delay)
    extraction = grade(predictions)
    screen, screen_failed, screen_log = run_screen(model, delay)
    failed = extract_failed + screen_failed
    summary = {
        "complete": not failed,
        "extraction": {name: extraction[name] for name in
                       ("recall", "precision", "explicit_date_accuracy", "link_accuracy", "category_accuracy",
                        "review_flag_recall", "false_review_flag_rate", "loose_title_matches", "meets_proposal_targets")},
        "proposals_rejected_by_verify": len(rejected),
        "screen_gemini": {k: screen["gemini"][k] for k in ("accuracy", "school_kept", "personal_set_aside", "omitted_by_model")},
        "screen_rules": {k: screen["rules"][k] for k in ("accuracy", "school_kept", "personal_set_aside")},
        "model_requests": f"{extract_log.count('ok') + screen_log.count('ok')} ok, "
                          f"{len(extract_log) + len(screen_log) - extract_log.count('ok') - screen_log.count('ok')} failed",
        **({"failed_batches": failed} if failed else {}),
    }
    report = {
        "model": model_label() if claude else f"{GEMINI_MODEL} (backup {GEMINI_BACKUP_MODEL})",
        "run_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "targets": TARGETS,
        "summary": summary,
        "extraction": extraction,
        "rejected_by_verify": rejected,
        "screen": screen,
    }
    if save and not failed:
        (CLAUDE_RESULTS if claude else RESULTS).write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    elif failed:
        summary["note"] = "Not saved: a batch failed twice. Wait for the free-tier limit to reset and run again."
    return report
