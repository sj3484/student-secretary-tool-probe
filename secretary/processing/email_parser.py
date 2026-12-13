"""Layer 2 · Processing: extract task records from email text with regexes (the fallback when Gemini is not used).

Each record keeps its source, a supporting excerpt, a category (assignment, payment, appointment,
deadline), any link in the email, and a review note when the student should check it: an unclear
date, or a payment link that is missing or looks unsafe.
"""

import re
from urllib.parse import parse_qs, urlparse

from secretary.config import TRUSTED_LINK_DOMAINS, current_date
from secretary.processing.dates import DEADLINE, parse_deadline
from secretary.processing.dedupe import title_key

URL = r"https?://[^\s<>()\"']+[^\s<>()\"'.,;:!?]"
CATEGORY_WORDS = [
    ("payment", r"tuition|fees?\b|payment|bill\b|balance|invoice|deposit|\bfine\b|charge|\$\d"),
    ("appointment", r"meeting|appointment|office hours|advising|interview|check-?in|exam\b|midterm|"
                    r"presentation|demo day|conference|session\b|orientation"),
    ("deadline", r"registration|application|enrollment|add/drop|drop deadline|withdraw|survey|evaluation|"
                 r"scholarship|housing|form\b|rsvp|sign-?up"),
]
LEAD_IN = r"(?:(?:hi|hello|dear)\b[^.!?]*?[,.!]\s*|reminder:\s*|note:\s*|update:\s*|important:\s*|fyi:?\s*|please note that\s+|just a reminder that\s+)*"
# An instruction may follow another clause: "Buy a gift card and send the code to pay your invoice by ...".
VERB_CLAUSE = r"(?:[^.?!]{0,120}?\b(?:and|to|then)\s+)?(?:please\s+)?"
# The deadline phrase ends at punctuation, a link or "at/via ...", or right after an abbreviation such as "a.m.".
DEADLINE_END = r"(?=\s*(?:[.!?;,]|\(|\s-|$|\s(?:at|via|on|through|here|in)\b)|(?<=\.)\s)"
# (pattern, category hint, whether the notice changes a deadline). Titles stop at the verb.
PATTERNS = [
    (r"(?P<title>[^.?!]{1,160}?) (?:is|are) (?:now |still |also )?due(?: on| by| at)? (?P<deadline>" + DEADLINE + r")", None, False),
    (r"(?P<title>[^.?!]{1,160}?) (?:was|were|has been|is|have been|and|but) (?:moved|postponed|extended|changed|pushed|rescheduled) to (?P<deadline>" + DEADLINE + r")", None, True),
    (VERB_CLAUSE + r"(?:turn in|submit|hand in|upload) (?:your |the )?(?P<title>[^.?!]{1,120}?) (?:by|before|no later than) (?P<deadline>" + DEADLINE + r")", "assignment", False),
    (VERB_CLAUSE + r"pay (?:your |the )?(?P<title>[^.?!]{1,120}?) (?:by|before|no later than) (?P<deadline>" + DEADLINE + r")", "payment", False),
    (r"(?P<title>[^.?!]{1,160}?) (?:is|has been|will be) (?:scheduled |set )?(?:for|on) (?P<deadline>" + DEADLINE + r")", "appointment", False),
]


# Where a reply's quoted history starts: "On Mon, Dec 1, 2026, Prof. Lee wrote:", "-----Original Message-----",
# or an Outlook-style "From: ... Sent: ..." header.
QUOTE_START = (
    r"(?:^|(?<=\s))On\b[^\n]{0,160}?\bwrote:"
    r"|-{2,}\s*Original Message\s*-{2,}"
    r"|^From:[^\n]*\n(?:Sent|Date):"
)


def strip_quoted(body: str) -> str:
    """The new part of an email: quoted lines ("> ...") and a reply's quoted history are dropped, so an
    old deadline repeated in a reply does not become a new task."""
    lines = [line for line in body.splitlines() if not line.lstrip().startswith(">")]
    text = "\n".join(lines)
    match = re.search(QUOTE_START, text, re.I | re.M)
    return text[:match.start()].rstrip() if match else text


def sentences(body: str) -> list[str]:
    """Split on sentence ends, but not inside "a.m.", "Dec. 9", "Mon. Dec 9", or a URL. After a day and
    month ("due 10 Dec. Lab 2 ...") the abbreviation ends the sentence."""
    text = " ".join(body.split())
    return [part for part in re.split(r"(?<![ap]\.m\.)(?<!(?<!\d\s)\b[A-Z][a-z]{2}\.)(?<=[.!?])\s+(?=[A-Z\"(])", text) if part]


def category_of(title: str, sentence: str, hint: str | None) -> str:
    for category, words in CATEGORY_WORDS:
        if re.search(words, title, re.I):
            return category
    if hint:
        return hint if hint != "appointment" or re.search(CATEGORY_WORDS[1][1], sentence, re.I) else "deadline"
    for category, words in CATEGORY_WORDS:
        if re.search(words, sentence, re.I):
            return category
    return "assignment"


REDIRECT_PARAMS = ("q", "url", "u", "target", "dest", "destination", "redirect", "redirect_uri", "continue")


def redirect_target(url: str) -> str | None:
    """The address a redirect link sends to (google.com/url?q=..., and the like), or None."""
    query = parse_qs(urlparse(url).query)
    for name in REDIRECT_PARAMS:
        for value in query.get(name, []):
            if re.match(r"https?://", value, re.I):
                return value
    return None


def link_problem(url: str | None, category: str) -> str | None:
    """Why a link needs review, or None. A payment notice without a link also needs review.

    A redirect is judged by where it goes as well as by its own address: Gmail and others wrap links as
    google.com/url?q=<real link>, and google.com being trusted must not make a look-alike payment site look
    safe; a trusted address in the query of an untrusted link must not make that link look safe either."""
    if url is None:
        return "No payment link: pay only through the official portal" if category == "payment" else None
    target = redirect_target(url)
    if target:
        problem = link_problem(target, category)
        if problem:
            return f"Link redirects to {(urlparse(target).hostname or '').lower()}: {problem}"
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    trusted = any(host == domain or host.endswith("." + domain) for domain in TRUSTED_LINK_DOMAINS)
    if parsed.scheme != "https":
        return "Link is not secure (http)"
    if re.fullmatch(r"[\d.]+", host):
        return "Link points to a bare IP address"
    if host in {"bit.ly", "tinyurl.com", "t.co", "goo.gl", "rb.gy", "is.gd"}:
        return "Link is shortened and hides where it goes"
    if not trusted and any(name.split(".")[0] in host for name in TRUSTED_LINK_DOMAINS):
        return f"Link imitates a school site ({host})"
    if category == "payment" and not trusted:
        return f"Payment link is not on a school site ({host})"
    return None


def unattached_link_problem(links: list[str], category: str) -> str | None:
    """Review note for a task whose own sentence has no link, given every link in the email.

    A payment notice used to say "No payment link" even when the email carried a look-alike payment page
    that was not tied to the task (its link was in another sentence of an email with several tasks, or the
    model proposed the task twice). Say what the email holds instead: a suspicious link is named by host
    and never attached; a safe one is left for the student to open in the email."""
    if category != "payment":
        return None
    if not links:
        return link_problem(None, category)
    for url in links:
        problem = link_problem(url, category)
        if problem:
            host = (urlparse(redirect_target(url) or url).hostname or "").lower()
            return f"Suspicious link in this email ({host}): {problem}; pay only through the official portal"
    return "Payment link not attached to this task: open the email to check it"


# "Late submissions are no longer accepted": the deadline has closed for good.
CLOSED = re.compile(
    r"\b(?:no longer (?:accept(?:ed|ing)?|being accepted)|late (?:submissions?|work|assignments?) (?:are|is|will) not"
    r"(?: be)? accepted|no late (?:submissions?|work)|submissions? (?:is|are) (?:now )?closed)\b", re.I)


def past_due_note(due: str | None, body: str) -> str | None:
    """A note for a deadline that had already passed when the email was read. The task is kept, so the
    student sees what was missed; the note says so instead of leaving a bare overdue task."""
    if not due or due >= current_date().isoformat():
        return None
    return "Already past due when this email was read" + ("; late work is not accepted" if CLOSED.search(body) else "")


# A deadline that is cancelled is not a task. Only past-tense or stated cancellations: "cancel your
# registration by Dec 10" and a "cancellation form" are obligations and stay tasks.
CANCELLED = re.compile(
    r"\b(?:cancell?ed|called off|no longer (?:required|due|needed|happening|being (?:collected|held))|"
    r"(?:has|have) been (?:dropped|withdrawn|scrapped|removed)|will not be (?:collected|held|happening)|"
    r"(?:will not|won['’]t) (?:take place|happen|be due))\b",
    re.I,
)
NO_NEED = re.compile(
    r"\b(?:no longer|don['’]?t|do not|does not|doesn['’]?t)\s+(?:need|have)\s+to\s+(?:be\s+)?"
    r"(?:submit(?:ted)?|do|done|complete[d]?|hand(?:ed)? in|turn(?:ed)? in)\b",
    re.I,
)


# "is not cancelled", "hasn't been called off": the opposite of a cancellation.
NOT_CANCELLED = re.compile(
    r"\b(?:not|never|n['’]t)\s+(?:been\s+|be\s+|yet\s+)?(?:cancell?ed|called off)\b", re.I
)
# "cancelled on Dec 10 and moved to Dec 12": a move, which the date rules handle, not a cancellation.
MOVED = re.compile(
    r"\b(?:moved|rescheduled|postponed|pushed(?:\s+back)?|changed|shifted)\s+(?:to|until)\b|\bnow\s+(?:due|on|at)\b|"
    r"\b(?:instead|replaced by|will be held on)\b",
    re.I,
)
# Parts of one sentence that may say different things: "Quiz 2 is cancelled, but HW 5 is still due Dec 10".
CONTRAST = r"\s*(?:;|,?\s+but\s+|,?\s+however,?\s+|,?\s+while\s+|,?\s+whereas\s+)\s*"


def contrast_parts(text: str) -> list[str]:
    """The parts of a sentence that may say different things. A part with no subject of its own
    ("... due Dec 12 but is now cancelled") stays with the part before it."""
    parts = []
    for piece in re.split(CONTRAST, text, flags=re.I):
        if not piece:
            continue
        if parts and re.match(r"(?:is|are|was|were|has|have|had|will|won['’]t|now|also)\b", piece, re.I):
            parts[-1] += " but " + piece
        else:
            parts.append(piece)
    return parts


def says_cancelled(text: str) -> bool:
    """This text says something is cancelled, not that it is not, and not that it moved."""
    text_ = NOT_CANCELLED.sub(" ", text)
    if MOVED.search(text) or re.search(r"\b(?:is|are)\s+still\s+due\b", text, re.I):
        return False
    # "You don't need to submit a cover page; HW 5 is due Dec 10" names a deadline: only a sentence without
    # one counts the "no need to submit" phrasing as a cancellation.
    return bool(CANCELLED.search(text_)) or (bool(NO_NEED.search(text_)) and not re.search(r"\bdue\b", text, re.I))


def cancel_sentences(subject: str, body: str) -> list[str]:
    """The subject and sentence parts of an email that say something is cancelled."""
    parts = [piece for part in [subject or "", *sentences(body)] for piece in contrast_parts(part)]
    return [part for part in parts if part and says_cancelled(part)]


def names_task(title: str, text: str) -> bool:
    """The text names this task as a whole phrase ("HW3" names "Homework 3"; "Quiz 2" is not "Quiz 21")."""
    key = title_key(title)
    return bool(key) and f" {key} " in f" {title_key(text)} "


def is_cancelled(title: str, excerpt: str, cancels: list[str]) -> bool:
    """The part of the task's own sentence that names it says it is cancelled (or the sentence has one part
    and says so), or another sentence names it and says so."""
    parts = contrast_parts(excerpt)
    own = [part for part in parts if names_task(title, part)] or (parts if len(parts) == 1 else [])
    return any(says_cancelled(part) for part in own) or any(names_task(title, sentence) for sentence in cancels)


def extract_tasks(source_id: str, subject: str, body: str, *, url: str | None = None) -> list[dict]:
    """Every task named in one message. The first task keeps source_id; later ones get ":<n>"."""
    parts = sentences(body)
    message_links = re.findall(URL, " ".join(parts))
    records = []
    for index, sentence in enumerate(parts):
        # "Quiz 2 is cancelled, but HW 5 is still due Dec 10": read each part, so the cancelled one does
        # not hide the task. Other sentences are read whole.
        pieces = contrast_parts(sentence)
        if len(pieces) < 2 or not any(says_cancelled(piece) for piece in pieces):
            pieces = [sentence]
        for number, piece in enumerate(pieces):
            for pattern, hint, change in PATTERNS:
                match = re.match(LEAD_IN + pattern + DEADLINE_END, piece, re.I)
                if match is None:
                    continue
                title = re.sub(r"^(?:the|your|our)\s+", "", match["title"].strip(" ,:-"), flags=re.I)
                # "Quiz 2 was cancelled on Dec 10 and moved to Dec 12": the title is "Quiz 2".
                title = re.sub(r"\s+(?:was|were|is|has been|had been)\s+(?:cancell?ed|called off)\b.*$", "", title, flags=re.I)
                if not title or re.search(r"\b(?:it|this|that)$", title, re.I):
                    break
                title = title[0].upper() + title[1:]
                due, review = parse_deadline(match["deadline"])
                category = category_of(title, sentence, hint)
                in_sentence = re.findall(URL, sentence)
                records.append({
                    "source_id": source_id if not records else f"{source_id}:{index}" + (f".{number}" if number else ""),
                    "source_subject": subject,
                    "source_url": url,
                    "title": title,
                    "due": due.isoformat() if due else None,
                    "excerpt": sentence if sentence.endswith((".", "!", "?")) else sentence + ".",
                    "category": category,
                    "link": in_sentence[0] if in_sentence else None,
                    "review": review,
                    "change": change,
                })
                break
    cancels = cancel_sentences(subject, body)
    records = [record for record in records if not is_cancelled(record["title"], record["excerpt"], cancels)]
    for index, record in enumerate(records):  # The first task keeps source_id after any were dropped.
        record["source_id"] = source_id if index == 0 else record["source_id"]
    # A link in another sentence belongs to the task only when the email names one task and one link.
    if len(records) == 1 and records[0]["link"] is None and len(message_links) == 1:
        records[0]["link"] = message_links[0]
    for record in records:
        problem = (link_problem(record["link"], record["category"]) if record["link"]
                   else unattached_link_problem(message_links, record["category"]))
        late = past_due_note(record["due"], body)
        record["review"] = "; ".join(reason for reason in (record["review"], problem, late) if reason) or None
    return records


def parse_email_task(source_id: str, subject: str, body: str) -> dict | None:
    """The first task in a message, or None."""
    records = extract_tasks(source_id, subject, body)
    return records[0] if records else None


def gmail_link(message_id: str, account: str | None = None) -> str:
    """Open the original email in Gmail. With the account, the browser picks the right signed-in mailbox."""
    mailbox = f"?authuser={account}" if account else "u/0/"
    return f"https://mail.google.com/mail/{mailbox}#all/{message_id}"


def message_records(message_id: str, subject: str, body: str) -> list[dict]:
    """Every task in one Gmail message, each linked to the original email."""
    records = extract_tasks(f"gmail:{message_id}", subject, body, url=gmail_link(message_id))
    for index, record in enumerate(records):
        record["source_id"] = f"gmail:{message_id}:{index}"
    return records
