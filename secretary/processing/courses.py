"""Course labels and task identity: which saved task a new one is.

A task is identified by its course and its normalized title ("COMS 4995" + "homework 3"). The date is not
part of the identity, so a later date for the same homework is a date change, not a second task; only a
title without a number ("Reading", "Weekly quiz") also needs the same date, since such tasks repeat.

The course is often unknown ("Add HW3"). An unknown course is never matched to a known one by guessing:
the chat asks the student instead. Nothing here changes saved rows; the course of an email task is read
from its subject line until the student sets one.
"""

import re

from secretary.processing.dedupe import COURSE_CODE, NOT_COURSES, title_key

# A numbered piece of work ("HW3", "Lab 2", "Problem Set 5"): a course name may stand right before it.
NUMBERED_WORK = (r"(?:hw|homework|assignment|assn|problem\s+set|pset|ps|lab|quiz|project|proj|essay|paper|"
                 r"reading|worksheet|exercise|midterm|exam|test|report|presentation|chapter)\s*#?\s*\d+[a-z]?\b")
# Capital words that name the kind of work, not a course ("Final Project 2", "Extra Credit HW 1").
NOT_COURSE_WORDS = {"final", "midterm", "group", "team", "bonus", "extra", "credit", "practice", "mock", "take", "home",
                    "next", "last", "this", "new", "online", "in", "class", "my", "the", "a", "an", "add", "please",
                    "today", "tomorrow", "tonight", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday",
                    "sunday", "january", "february", "march", "april", "may", "june", "july", "august", "september",
                    "october", "november", "december", "dec", "jan", "nov", "week", "weekend", "chapter", "section",
                    "part", "unit", "module", "lecture", "exam", "quiz", "homework", "hw", "lab", "project", "essay",
                    "reading", "me", "you", "us", "it", "now", "later", "soon", "end", "room", "office", "hours"}
EXPLICIT_COURSE = r"\b(?:for|in|from)\s+(?:my\s+|the\s+)?({name})(?:\s+(?:class|course))?\b"


def clean_course(value: str | None) -> str | None:
    """A course label as the student will see it: "coms4995" → "COMS 4995"; blank → None."""
    value = " ".join(str(value or "").split()).strip(" []:·-'\"")
    if not value:
        return None
    if len(value) > 60:
        raise ValueError("A course name has at most 60 characters.")
    if match := re.fullmatch(COURSE_CODE, value, re.I):
        return f"{match[1].upper()} {match[2].upper()}"
    return value


def course_key(value: str | None) -> str:
    """What two course labels are compared by: "COMS 4995", "coms-4995" and "COMS4995" are one course."""
    return re.sub(r"[^\w]+", "", value or "").casefold()


def subject_course(subject: str | None) -> str | None:
    """The course an email's subject line names ("COMS 4995 HW3 posted", "[Databases] Reading"), or None."""
    subject = re.sub(r"^\s*(?:(?:re|fwd?|fw)\s*:\s*)+", "", subject or "", flags=re.I)
    for match in re.finditer(COURSE_CODE, subject):
        if match[1] not in NOT_COURSES:
            return clean_course(match[0])
    if tag := re.match(r"\s*\[([^\]]{2,40})\]", subject):
        return clean_course(tag[1])
    return None


def task_course(task: dict, known: tuple[str, ...] = ()) -> str | None:
    """A saved task's course: the one the student set, else the one its email subject or title names.

    An empty string means the student cleared the course, so nothing is read from the subject."""
    if task.get("course") is not None:
        return task["course"] or None
    if task.get("source_subject") not in (None, "Manual entry"):
        if course := subject_course(task["source_subject"]):
            return course
    return split_course(task.get("title") or "", known)[0]


def split_course(title: str, known: tuple[str, ...] = ()) -> tuple[str | None, str]:
    """A course written at the start of a title, and the rest: "COMS 4995 HW3" → ("COMS 4995", "HW3").

    The course is a course code, a course the student already uses (`known`), or capitalized words right
    before a numbered piece of work ("Algebra HW3"). "Linear Algebra Problem Set" keeps its whole name."""
    title = " ".join(title.split())
    if (match := re.match(COURSE_CODE, title, re.I)) and match[1].upper() not in NOT_COURSES:
        rest = re.sub(r"^(?:['’]s)?[\s:·-]*", "", title[match.end():])
        if rest:
            return clean_course(match[0]), rest
    for name in sorted(known, key=len, reverse=True):
        if (match := re.match(rf"{re.escape(name)}(?:['’]s)?[\s:·-]+(?=\S)", title, re.I)):
            return name, title[match.end():]
    if match := re.match(rf"((?:[A-Z][\w&]*\s+){{1,3}})({NUMBERED_WORK}.*)$", title, re.I):
        words = match[1].split()
        if all(w[0].isupper() and w.casefold() not in NOT_COURSE_WORDS for w in words):
            return clean_course(match[1]), match[2]
    return None, title


def chat_course(title: str, message: str, known: tuple[str, ...] = ()) -> tuple[str | None, str]:
    """The course a student gave when adding a task in chat, and the title without it.

    "Add HW3 for COMS 4995", "Add HW3 for Algebra", "Add Algebra HW3", or "Add COMS 4995 HW3". A lowercase
    word after "for" is a course only if the student already uses it ("for algebra")."""
    course = split_course(title, known)[0]
    if course:  # "Algebra HW3" keeps its name; identity() leaves the course out when comparing.
        return course, title
    # (pattern, the label to save, flags): a course code, a course already in use, then capitalized words.
    names = [(rf"[A-Za-z]{{2,5}}\s?-?\s?\d{{4}}[A-Za-z]?", None, re.I),
             *((re.escape(name), name, re.I) for name in sorted(known, key=len, reverse=True)),
             (r"[A-Z][\w&]*(?:\s+[A-Z][\w&]*){0,3}", None, 0)]
    for name, label, flags in names:
        for match in re.finditer(EXPLICIT_COURSE.format(name=name), message, flags):
            found = match[1]
            if label is None and (any(word.casefold() in NOT_COURSE_WORDS for word in found.split())
                                  or (re.fullmatch(COURSE_CODE, found, re.I)
                                      and re.match(r"[A-Za-z]+", found)[0].upper() in NOT_COURSES)):
                continue
            stripped = re.sub(EXPLICIT_COURSE.format(name=re.escape(found)), " ", title, flags=re.I)
            return label or clean_course(found), " ".join(stripped.split()) or title
    return None, title


def identity(task: dict, known: tuple[str, ...] = ()) -> tuple[str, str]:
    """(course key, title key) of a task: "" for an unknown course. The course is left out of the title."""
    course = task_course(task, known)
    title = task.get("title") or ""
    if course:
        stripped = re.sub(rf"^\s*{re.escape(course)}(?:['’]s)?[\s:·-]*", "", title, flags=re.I)
        if stripped == title and (match := re.match(COURSE_CODE, title, re.I)) and course_key(match[0]) == course_key(course):
            stripped = title[match.end():]
        title = stripped.strip() or title
    return course_key(course), title_key(title)


def numbered(title_key_value: str) -> bool:
    """A title with a number names one piece of work; "reading" or "weekly quiz" may repeat."""
    return bool(re.search(r"\d", title_key_value))


def display_title(task: dict) -> str:
    """The title with its course in front when the title does not already say it: "Algebra · HW3"."""
    course = task_course(task)
    title = task.get("title") or ""
    if not course or course_key(course) in course_key(title):
        return title
    return f"{course} · {title}"


# Words before a 4-digit number that are not departments ("due 2026", "Fall 2026", "by 2359").
NOT_DEPARTMENTS = {"DUE", "BY", "ON", "IN", "OF", "AT", "THE", "FOR", "FROM", "UNTIL", "TO", "AND", "YEAR", "TERM",
                   "SUMMER", "WINTER", "CLASS", "COURSE", "SPRNG", "FALL", "SPRING", "SEM", "VER", "VERSION"}


def course_number(value: str | None) -> str | None:
    """The course label if it is a course number ("COMS 4995", "STAT 4001"), else None ("Algebra")."""
    value = clean_course(value)
    match = re.fullmatch(COURSE_CODE, value or "", re.I)
    return value if match and match[1].upper() not in NOT_COURSES | NOT_DEPARTMENTS else None


def missing_details(task: dict) -> list[str]:
    """What a task still needs before it counts as saved: a course number and a due date.

    A task missing either waits under Needs details until the student fills it in."""
    missing = [] if course_number(task_course(task)) else ["course number"]
    return missing + ([] if task.get("due") else ["due date"])


def email_course(subject: str | None, body: str | None, excerpt: str | None = None) -> str | None:
    """The course number of an email task: the subject's, else its own sentence's, else the only one in the body."""
    if code := course_number(subject_course(subject)):
        return code
    for text in (excerpt, body):
        # Case-sensitive here: in running text a course number is written in capitals ("COMS 4995"), and
        # "due 2026" or "Room 2026" must not count.
        codes = {course_number(m[0]) for m in re.finditer(COURSE_CODE, text or "")} - {None}
        if len(codes) == 1:
            return codes.pop()
    return None


def query_reference(message: str, tasks: list[dict]) -> str | None:
    """A task named in a lookup question, independent of which tool arguments the model chose."""
    numbered_names = [title_key(m[0]) for m in re.finditer(NUMBERED_WORK, message, re.I)]
    if not numbered_names and re.search(r"\b(?:all|every|everything|both)\b", message, re.I) and re.search(r"\btasks?\b", message, re.I):
        return None
    key = title_key(message)
    known = tuple({c for t in tasks if (c := task_course(t))})
    names = {identity(t, known)[1] for t in tasks}
    found = numbered_names + [n for n in names if n and re.search(r"(?<!\w)" + re.escape(n) + r"(?!\w)", key)]
    if not found:
        return None
    work = max(found, key=len)
    courses = [c for c in known if re.search(r"(?<!\w)" + re.escape(title_key(c)) + r"(?!\w)", key)]
    course = max(courses, key=len) if courses else subject_course(message)
    return f"{course} {work}" if course else work
