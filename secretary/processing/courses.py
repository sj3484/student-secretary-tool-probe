"""Course labels and assignment identities, without guessing an unknown course."""

import re

CODE = re.compile(r"\b([A-Z]{2,5})[ -]?(\d{4}[A-Z]?)\b", re.I)
NOT_CODES = {"dec", "jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "year", "fall", "spring", "due", "by", "on", "before", "after", "test", "date", "room", "id", "page", "pages", "hw", "lab"}
WORK = r"(?:hw\s*\d|homework\b|assignment\b|problem\s*set\b|pset\b|lab\b|(?:in[ -]class\s+)?quiz\b|exam\b|(?:final\s+)?project\b|reading\b|作业|实验|考试)"


def clean_course(value: str | None) -> str | None:
    value = " ".join((value or "").split()).strip(" []:·-'")
    if not value:
        return None
    if len(value) > 100:
        raise ValueError("Course must have at most 100 characters.")
    if match := CODE.fullmatch(value):
        return f"{match[1].upper()} {match[2].upper()}"
    return value


def course_key(value: str | None) -> str:
    return re.sub(r"[^\w]+", "", value or "").casefold()


def split_course_title(title: str) -> tuple[str | None, str]:
    title = " ".join(title.split())
    if match := CODE.match(title):
        if match[1].casefold() not in NOT_CODES:
            tail = title[match.end():].lstrip(" :'’·-")
            if tail:
                return clean_course(match[0]), tail
    if match := re.match(r"^(.{1,70}?)(?:['’]s\s+|的\s*)(.+)$", title):
        if re.match(WORK, match[2], re.I):
            return clean_course(match[1]), match[2]
    if match := re.match(r"^(.{2,70}?)\s+(" + WORK + r".*)$", title, re.I):
        if not re.search(r"\b(?:add|remind|submit|complete|finish|due|new|group|team|individual|final|term|next|last|this|online|practice|mock|take|home|prepare|study|finish|complete|chapter)\b", match[1], re.I):
            return clean_course(match[1]), match[2]
    return None, title


def identify_course(text: str | None) -> str | None:
    text = text or ""
    codes = {clean_course(m[0]) for m in CODE.finditer(text) if m[1].casefold() not in NOT_CODES}
    if len(codes) == 1:
        return codes.pop()
    if match := re.match(r"\s*\[([^\]]{2,70})\]", text):
        return clean_course(match[1])
    if match := re.search(r"(?:^|\n)\s*(?:course|课程)\s*[:：]\s*([^\n;,.]{2,70})", text, re.I):
        return clean_course(match[1])
    return None


def task_course(task: dict) -> str | None:
    # An explicit blank means the student cleared a wrong inference.
    if "course" in task and task["course"] is not None:
        return clean_course(task["course"])
    return identify_course(task.get("source_subject")) or split_course_title(task.get("title", ""))[0]


def assignment_title(title: str) -> str:
    title = split_course_title(title)[1]
    return re.sub(r"\s+(?:is\s+)?due\s+(?:on\s+)?\d{1,2}[./]\d{1,2}(?:[./]\d{4})?\s*[.!]?\s*$", "", title, flags=re.I).strip()


def display_title(task: dict) -> str:
    course = task_course(task)
    name = assignment_title(task["title"])
    if course and course_key(course) in course_key(task["title"]):
        return task["title"]
    return f"{course} · {name}" if course else name


def prepare_task(record: dict) -> dict:
    course = task_course(record)
    return {**record, "course": course}
