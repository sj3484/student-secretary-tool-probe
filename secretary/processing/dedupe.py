"""Layer 2 · Processing: merge repeated notices so each task appears once on the dashboard.

Two records are the same task when their titles match after normalization ("HW 3" = "HW3" = "Homework 3").
A repeated notice is dropped. A notice that moves the deadline ("was moved to"), or gives a clear date
for a task still waiting for one, becomes an update to the saved task instead of a second task.

A different date for the same title is never dropped silently. From the same source (the same sender, or
the sample inbox), the more recent notice wins and the task says its date changed. From another
source it may be a different course's task with the same name ("HW 3"), so both are kept and the new one
is flagged as a possible duplicate. A notice about a saved task that hints at a change without a date
("extended by two days") flags the saved task.

A source is a course when both subjects name one ("COMS 4995", "[Databases]"); otherwise it is the sender.
A platform address (Gradescope, CourseWorks, no-reply) sends for many courses, so it is not one source.
A "moved to" notice, or a first date for an undated task, changes a task from the same source, or the one
task that nothing says is from elsewhere. From another course, another sender or a platform it is kept apart
and flagged, so one course's notice never moves another course's deadline.

The student settles a possible duplicate once ("same task" or "different task"). The answer is remembered
for the two senders (a TA and the professor of one course, say), so later notices from them are merged, or
kept apart without asking again. Senders answered "same" form one group: two TAs both matched to one
professor count as one source too. A platform sender is never remembered this way.
"""

import re

ALIASES = [
    (r"\bhw\b", "homework"), (r"\bpset\b|\bps\b", "problem set"), (r"\bproj\b", "project"),
    (r"\bassn\b|\basgmt\b", "assignment"), (r"\bmidterm exam\b", "midterm"), (r"\bfinal exam\b", "final"),
]


# Words that say a deadline changed. A notice with one of them but no new date flags the saved task.
CHANGE_WORDS = r"\b(?:extend(?:ed|s)?|extension|postpone[ds]?|delay(?:ed|s)?|push(?:ed)? back|moved|rescheduled|changed)\b"


def title_key(title: str) -> str:
    """Normalized title used to recognize the same task across notices and sources."""
    # Letters and digits apart first, so "HW3" reads like "HW 3" and becomes "homework 3".
    key = re.sub(r"(?<=[^\W\d_])(?=\d)|(?<=\d)(?=[^\W\d_])", " ", title.casefold())
    for pattern, word in ALIASES:
        key = re.sub(pattern, word, key)
    key = re.sub(r"[#№]", " ", key)
    key = re.sub(r"\b(?:the|a|an|your|our|no\.?)\b", " ", key)
    key = re.sub(r"[^\w$]+", " ", key)
    return " ".join(key.split())


# Platforms that send mail for many courses: one address there does not mean one course.
PLATFORM_SENDERS = (r"gradescope|edstem|piazza|instructure|canvas|courseworks|blackboard|moodle|"
                    r"no-?reply|do-?not-?reply")
COURSE_CODE = r"\b([A-Z]{2,5})\s?-?\s?(\d{4}[A-Z]?)\b"
# Capital words before a 4-digit number that are not courses ("DEC 2026", "PT 2359").
NOT_COURSES = {"JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUNE", "JUL", "JULY", "AUG", "SEP", "SEPT", "OCT",
               "NOV", "DEC", "AM", "PM", "ET", "EST", "EDT", "PT", "PST", "PDT", "CT", "UTC", "GMT", "ID",
               "NO", "HW", "PS", "LAB", "ROOM", "RM", "FALL", "SPRING"}


def other_course(record: dict, task: dict) -> bool:
    """True when both tasks have a course number and the numbers differ."""
    from secretary.processing.courses import course_key, course_number, task_course  # courses imports this module
    mine, theirs = course_number(task_course(record)), course_number(task_course(task))
    return bool(mine and theirs and course_key(mine) != course_key(theirs))


def course_of(subject: str | None) -> str:
    """The course a subject line names, normalized ("COMS4995", "databases"), or "" if none."""
    subject = re.sub(r"^\s*(?:(?:re|fwd?|fw)\s*:\s*)+", "", subject or "", flags=re.I)
    for match in re.finditer(COURSE_CODE, subject):
        if match[1] not in NOT_COURSES:
            return f"{match[1]}{match[2]}".casefold()
    if tag := re.match(r"\s*\[([^\]]{2,40})\]", subject):
        return re.sub(r"[\s\-_]+", "", tag[1]).casefold()
    return ""


def is_platform(address: str) -> bool:
    return bool(re.search(PLATFORM_SENDERS, address, re.I))


def source_scope(task: dict) -> str:
    """What a student's fix to this task is tied to: its course, else its sender, else nothing."""
    return course_of(task.get("source_subject")) or sender_address(task.get("source_sender"))


def correction_key(task: dict) -> str:
    """Key for a student's fix: the extracted title, tied to the task's source when it has one."""
    key = title_key(task.get("source_title") or task["title"])
    scope = source_scope(task)
    return f"{key} @ {scope}" if scope else key


def sender_address(sender: str | None) -> str:
    """The address in a From header ("Prof. Lee <lee@cs.columbia.edu>" gives "lee@cs.columbia.edu")."""
    match = re.search(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", sender or "")
    return match[0].casefold() if match else ""


def same_source(record: dict, existing: dict, answers: "Answers | None" = None) -> bool:
    """Both notices come from one source: the same course when both subjects name one, else the same
    personal sender (not a platform that serves many courses), or the sample inbox. Two Gmail notices
    without a known sender are not assumed to share one."""
    courses = course_of(record.get("source_subject")), course_of(existing.get("source_subject"))
    if all(courses):
        return courses[0] == courses[1]
    mine, theirs = sender_address(record.get("source_sender")), sender_address(existing.get("source_sender"))
    if mine or theirs:
        return (mine == theirs or bool(answers and answers.same(mine, theirs))) and not is_platform(mine)
    family = record["source_id"].split(":")[0].split("-")[0]
    return family not in ("gmail", "manual") and family == existing["source_id"].split(":")[0].split("-")[0]


def known_apart(record: dict, existing: dict) -> bool:
    """Something says the two notices come from different sources: two different courses, two different
    senders, or a platform sender, which serves many courses."""
    courses = course_of(record.get("source_subject")), course_of(existing.get("source_subject"))
    if all(courses):
        return courses[0] != courses[1]
    senders = sender_address(record.get("source_sender")), sender_address(existing.get("source_sender"))
    return any(map(is_platform, filter(None, senders))) or all(senders) and senders[0] != senders[1]


class Answers:
    """The student's remembered answers about senders: which belong to one course, which do not."""

    def __init__(self, answers: dict[tuple[str, str], bool] | None = None):
        self.parent: dict[str, str] = {}
        pairs = (answers or {}).items()
        for (a, b), same in pairs:
            if same:
                self.parent[self.root(a)] = self.root(b)
        self.apart = {frozenset((self.root(a), self.root(b))) for (a, b), same in pairs if not same}

    def root(self, address: str) -> str:
        while self.parent.get(address, address) != address:
            address = self.parent[address]
        return address

    def same(self, one: str, other: str) -> bool:
        return bool(one and other) and self.root(one) == self.root(other)

    def different(self, one: str, other: str) -> bool:
        return bool(one and other) and frozenset((self.root(one), self.root(other))) in self.apart


def answer_pair(one: dict, other: dict) -> tuple[str, str] | None:
    """The two sender addresses a student's answer about these tasks is remembered for, or None
    (a sender is unknown, both are the same address, or one is a platform that serves many courses)."""
    senders = sender_address(one.get("source_sender")), sender_address(other.get("source_sender"))
    if not all(senders) or senders[0] == senders[1] or any(map(is_platform, senders)):
        return None
    return tuple(sorted(senders))


def is_newer(record: dict, existing: dict) -> bool:
    """The record's email arrived after the existing task's; unknown times count as newer (read later)."""
    mine, theirs = record.get("source_received"), existing.get("source_received")
    return mine is None or theirs is None or mine > theirs


def split_notes(review: str | None) -> list[str]:
    """Split review notes, retaining suffixes with their note and removing duplicate fragments.

    Older versions treated '; confirm the course and task' as an independent note, so each
    dashboard rerun could leave another orphan fragment behind when replacing a duplicate warning.
    """
    notes: list[str] = []
    for part in (review or "").split("; "):
        part = " ".join(part.split()).strip()
        if not part:
            continue
        # Every note starts with a capital ("Relative date: …", "Possible duplicate: …"); a part in lower case is
        # the end of the note before it ("; check it", "; set it yourself"), so clearing that note clears it too.
        if notes and part[0].islower():
            suffix = "; " + part
            if not notes[-1].endswith(suffix):
                notes[-1] += suffix
        elif not part[0].islower():
            notes.append(part)
    return list(dict.fromkeys(notes))


def add_note(record: dict, note: str) -> dict:
    notes = [n for n in split_notes(record.get("review")) if n != note]
    return {**record, "review": "; ".join([*notes, note])}


def merge_records(
    records: list[dict], saved_tasks: list[dict], notes: list[tuple[dict, str]] | None = None,
    answers: dict[tuple[str, str], bool] | None = None,
) -> tuple[list[dict], list[tuple[dict, str]]]:
    """Split a batch into (new records, deadline updates as (saved task, new due date)).

    Records are read in order, so a later notice in the same batch can update an earlier one.
    notes, if given, receives (saved task, note) for saved tasks the student should check.
    answers are the student's remembered answers about senders (see task_store.load_sender_answers).
    """
    notes = notes if notes is not None else []
    memory = Answers(answers)
    known: dict[str, list[dict]] = {}
    for task in saved_tasks:
        known.setdefault(title_key(task["title"]), []).append(dict(task))
    fresh: list[dict] = []
    updates: dict[str, tuple[dict, str]] = {}

    def replace(old: dict, new: dict) -> None:
        """Swap a known task for its updated copy (in the batch too, if it is not saved yet)."""
        same = known[title_key(old["title"])]
        same[same.index(old)] = new
        if old in fresh:
            fresh[fresh.index(old)] = new

    def flag(task: dict, note: str) -> None:
        if task in fresh:
            replace(task, add_note(task, note))
        else:
            notes.append((task, note))

    for record in records:
        key = title_key(record["title"])
        matches = known.get(key, [])
        if not matches:
            known[key] = [record]
            fresh.append(record)
            continue
        ours = [task for task in matches if same_source(record, task, memory)]
        # Tasks this notice may change: its own source's, else the one task nothing says is from elsewhere.
        near = ours or [task for task in matches if not known_apart(record, task)]
        pool = near if ours or len(near) == 1 else []
        if record["due"] is None:
            # A vaguer repeat, unless it hints that the date changed ("extended by two days").
            dated = [task for task in pool if task["due"] is not None]
            if dated and re.search(CHANGE_WORDS, record.get("excerpt") or "", re.I):
                flag(dated[0], f"Date may have changed: “{(record.get('excerpt') or '')[:120]}”; check")
            continue
        if any(task["due"] == record["due"] for task in matches):
            continue  # A repeat.
        undated = [task for task in pool if task["due"] is None]
        if record.get("change") and pool or undated:
            # "Moved to", or a first clear date: update the task this notice is about. A notice from
            # another course or sender falls through and is kept apart instead.
            target, changed = (pool if record.get("change") else undated)[0], None
        elif ours:
            target = ours[0]
            if not is_newer(record, target):
                continue  # An older notice from the same source: the newer date stands.
            changed = f"Date changed by a later notice (was {target['due']}); check"
        else:
            # Another source, another date: maybe another course's task with the same name. Keep both.
            mine = sender_address(record.get("source_sender"))
            if all(memory.different(mine, sender_address(task.get("source_sender"))) for task in matches)                     or all(other_course(record, task) for task in matches):
                # Or both name different course numbers (COMS 4995 HW3, PHYS 1401 HW3): not a duplicate.
                # The student said these senders teach different courses: keep it without asking again.
                matches.append(record)
                fresh.append(record)
                continue
            other = next((task for task in matches if task["due"]), matches[0])
            origin = (other.get("source_subject") or "another source")[:60]
            due = f"is due {other['due']}" if other["due"] else "has no date yet"
            record = add_note(record, f"Possible duplicate: “{other['title']}” {due} from {origin}; check")
            record["duplicate_of"] = other["source_id"]
            matches.append(record)
            fresh.append(record)
            continue
        updated = {**target, "due": record["due"]}
        if target in fresh:  # Not saved yet: just carry the newer date.
            replace(target, add_note(updated, changed) if changed else updated)
            continue
        updates[target["source_id"]] = (target, record["due"])
        if changed:
            notes.append((target, changed))
        replace(target, updated)
    return fresh, list(updates.values())


def apply_corrections(records: list[dict], corrections: dict[str, dict]) -> list[dict]:
    """Reuse the student's earlier fixes: a notice whose extracted title was renamed or recategorized
    gets the corrected title and category, so it merges with the saved task instead of reappearing.
    A fix made to one course's (or sender's) task applies only to that source's notices; fixes saved
    without a source apply by title. The extracted title is kept as source_title so a later fix still finds it.
    """
    corrected = []
    for record in records:
        fix = corrections.get(correction_key(record)) or corrections.get(title_key(record["title"]))
        if fix is None:
            corrected.append(record)
            continue
        corrected.append({
            **record,
            "source_title": record.get("source_title") or record["title"],
            "title": fix["title"] or record["title"],
            "category": fix["category"] or record.get("category", "assignment"),
        })
    return corrected
