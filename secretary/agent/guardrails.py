"""Layer 4 · Agent guardrails: recognize explicit requests and render saved task facts."""

import re
from datetime import date, timedelta

from secretary.config import current_date
from secretary.processing.dates import infer_year, resolve_weekday
from secretary.processing.email_parser import names_task
from secretary.storage.task_store import period_range

ISO_DATE = r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)"
MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
MONTH_DATE = r"\b(" + "|".join(MONTHS) + r")[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?\b(?:,?\s+(\d{4}))?"
SLASH_DATE = r"(?<![\d/])(\d{1,2})/(\d{1,2})(?:/(\d{4}))?(?![\d/])"
SHORT_DASH_DATE = r"(?<![\d-])(\d{1,2})-(\d{1,2})(?![\d-])"
DAY_MONTH_DATE = r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(" + "|".join(MONTHS) + r")[a-z]*\.?(?:,?\s+(\d{4}))?\b"
# "the 10th": that day of this month, or of next month once it has passed.
ORDINAL_DAY = r"\bthe\s+(\d{1,2})(?:st|nd|rd|th)\b(?!\s+(?:of\s+)?(?:" + "|".join(MONTHS) + r"))"
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
WEEKDAY_DATE = r"\b(?:(this|next|last)\s+)?(" + "|".join(WEEKDAYS) + r")\b"
WEEKDAY_LOOKUP = re.compile(
    rf"(?:what(?:'s|’s| is)|(?:what|which) (?:open )?tasks are|(?:(?:is there|is) )?anything)"
    rf" due (?:on )?{WEEKDAY_DATE}[?.!]?", re.I,
)
# Words a casual message may start with before the request ("yo add ...", "ugh can u ..."). From PR #29.
OPENER = r"(?:(?:yo|hey|hi|hello|ok(?:ay)?|um+|uh+|ugh|so|oh|well)[\s,!.]+)*"
PERIOD_WORDS = {"today": "today", "this_week": "this week", "next_week": "next week", "this_month": "this month"}
LOOKUP_REQUEST = re.compile(
    r"\b(?:due|deadlines?|overdue|late|hand in|turn in|need to submit|study preferences|plan conflicts?|"
    r"(?:show|list|(?:what|which)(?: are| is|['’]s)?|how many|do i have|any)\s+"
    r"(?:(?:me|all|of|my|the|any|open|saved|pending|upcoming|remaining|unfinished|completed|finished)\s+)*"
    r"(?:tasks?|assignments?|homework)"
    r"|what (?:i have|have i) (?:completed|finished|done)|what(?:['’]s| is) (?:left|next|not done)"
    r"|(?:check|whether|does)\b[^.!?]*\bplan\b[^.!?]*\b(?:works?|conflicts?))\b", re.I,
)
# Words that say nothing about which task the student means.
FILLER = frozenset(
    "what which when where that this there they them their about have need still really sure right isnt doesnt "
    "arent wasnt dont also just your mine should would could will thats theres anything something everything "
    "nothing task tasks item items deadline deadlines date dates due saved open list hand submit turn week "
    "weeks month today tomorrow next last before after".split()
)
STATE_CLAIM = (
    r"\b(?:i(?:'ve| have)?|has been|have been|was|were|is now|are now)\s+"
    r"(?:added|created|confirmed|approved|rejected|cancell?ed|scheduled|completed|deleted|removed|saved|updated|"
    r"changed|moved|sent|emailed)\b"
)
EMAIL_TARGET = r"(?:e-?mails?|mail(?:box)?|inbox|gmail)"
EMAIL_ACTION = (
    r"(?:check|sync|scan|read|import|fetch|pull|search|open|"
    r"look\s+(?:at|through)|go\s+through|see\s+(?:if|whether))"
)
EMAIL_ACTION_FORM = (
    r"(?:check(?:ing)?|sync(?:ing)?|scan(?:ning)?|read(?:ing)?|import(?:ing)?|"
    r"fetch(?:ing)?|pull(?:ing)?|search(?:ing)?|open(?:ing)?|"
    r"look(?:ing)?\s+(?:at|through)|go(?:ing)?\s+through)"
)
TASK_ACTION = r"(?:add|create|put|remind\s+me)(?!-)"  # not "add-on"
TASK_REQUEST = re.compile(
    rf"^{OPENER}(?:(?:please|pls|plz)[\s,]+)?(?:"
    rf"(?:(?:can|could|would|will)\s+(?:you|u)\s+(?:please[\s,]+)?(?:just\s+)?|"
    rf"(?:i(?:['’]d|\s+would)\s+like|i\s+(?:want|need))\s+you\s+to\s+)?{TASK_ACTION}|"
    r"would\s+you\s+mind\s+(?:adding|creating|putting|reminding\s+me))\b",
    re.I,
)
TASK_NEGATION = re.compile(
    rf"\b(?:do\s+not|don['’]?t|never|no\s+need\s+to)\s+(?:please\s+)?{TASK_ACTION}\b", re.I
)


def task_creation_requested(text: str) -> bool:
    """Authorize a chat write for a directive or a request addressed to the agent."""
    message = " ".join(text.split())
    return bool(TASK_REQUEST.match(message) and not TASK_NEGATION.search(message))


# Changes to saved tasks that chat cannot make; the student makes them in the Tasks tab.
CHANGE_PREFIX = (
    r"^(?:please[\s,]+)?(?:(?:can|could|would|will)\s+(?:you|u)\s+(?:please\s+)?|"
    r"i(?:['’]d|\s+would)\s+like\s+(?:you\s+)?to\s+|i\s+(?:want|need)\s+(?:you\s+)?to\s+|help\s+me\s+)?"
)
CHANGE_VERBS = {
    "delete": "open the task's ⋯ menu in the Tasks tab and choose Delete task",
    "remove": "open the task's ⋯ menu in the Tasks tab and choose Delete task",
    "erase": "open the task's ⋯ menu in the Tasks tab and choose Delete task",
    "rename": "open the task's ⋯ menu in the Tasks tab and use Correct",
    "edit": "open the task's ⋯ menu in the Tasks tab: Details sets the due date, Correct fixes the title",
    "modify": "open the task's ⋯ menu in the Tasks tab: Details sets the due date, Correct fixes the title",
    "change": "open the task's ⋯ menu in the Tasks tab: Details sets the due date, Correct fixes the title",
    "update": "open the task's ⋯ menu in the Tasks tab: Details sets the due date, Correct fixes the title",
    "move": "open the task's ⋯ menu in the Tasks tab and set a new due date",
    "postpone": "open the task's ⋯ menu in the Tasks tab and set a new due date",
    "switch": "open the task's ⋯ menu in the Tasks tab and set a new due date or title",
    "swap": "open the task's ⋯ menu in the Tasks tab and set a new due date or title",
    "mark": "tick the checkbox next to the task in the Tasks tab",
    "complete": "tick the checkbox next to the task in the Tasks tab",
    "finish": "tick the checkbox next to the task in the Tasks tab",
    "merge": "open the task's ⋯ menu in the Tasks tab and answer Same task or Different task",
    "undo": "make the change again in the Tasks tab",
    "cancel": "open the task's ⋯ menu in the Tasks tab and choose Delete task",
    "drop": "open the task's ⋯ menu in the Tasks tab and choose Delete task",
    "clear": "open each task's ⋯ menu in the Tasks tab and choose Delete task",
    "set": "open the task's ⋯ menu in the Tasks tab: Details sets the due date",
    "reschedule": "open the task's ⋯ menu in the Tasks tab and set a new due date",
    "push": "open the task's ⋯ menu in the Tasks tab and set a new due date",
    "extend": "open the task's ⋯ menu in the Tasks tab and set a new due date",
}
# "Cancel that" takes the request back; it is not a request to delete a task.
NOT_A_TASK_OBJECT = r"\s+(?:it|that|this|everything|what i said|the last (?:one|message))\b"
# Statements that a task is finished or not needed: chat cannot record either.
DONE_STATEMENT = re.compile(
    r"^(?:i(?:['’]ve| have)?\s+(?:already\s+|just\s+)?(?:finished|completed|done|submitted|turned in|handed in)\s+"
    r"(?!nothing|anything|any\b|it\b|that\b|this\b|my best|so\b|for\b)\S.*|"
    r"\S.*?\s+(?:is|are)\s+(?:already\s+|now\s+)?(?:done|finished|complete[d]?|submitted)|"
    r"i\s+(?:already\s+)?(?:finished|completed|submitted)\s+\S.*)[.!]*$",
    re.I,
)
NOT_NEEDED_STATEMENT = re.compile(
    r"^(?:i\s+(?:don['’]?t|do not|no longer)\s+(?:need|have)\s+to\s+(?:do|submit|finish)\s+\S.*|"
    r"\S.*?\s+(?:got|was|has been|is)\s+(?:cancell?ed|called off|dropped))[.!]*$",
    re.I,
)
PLAN_REMOVAL = re.compile(
    r"^(?:please[\s,]+)?(?:(?:can|could|would|will)\s+you\s+(?:please\s+)?)?(?:cancel|delete|remove|clear|drop|undo|scrap)\s+"
    r"(?:my\s+|the\s+|this\s+|that\s+|all\s+(?:my\s+)?)?(?:current\s+|confirmed\s+|weekly\s+|study\s+)*(?:plans?|schedule|study blocks?)\b",
    re.I,
)
CHANGE_REQUEST = re.compile(CHANGE_PREFIX + r"(" + "|".join(CHANGE_VERBS) + r")\b", re.I)

# Safety comes before every task and plan rule: a student in danger gets help lines, not "I can't help".
# Numbers checked on columbia.edu (Public Safety, Counseling and Psychological Services, Columbia Health).
SELF_HARM = re.compile(
    r"\b(?:kill(?:ing)?|hurt(?:ing)?|harm(?:ing)?|cut(?:ting)?)\s+(?:my|him|her|them)sel(?:f|ves)\b|\bsuicid\w*|"
    r"\bend(?:ing)?\s+(?:my|it)\s+(?:life|all)\b|\b(?:want|wanna|going)\s+to\s+die\b|"
    r"\bdon['’]?t\s+want\s+to\s+(?:live|be alive|be here anymore)\b", re.I)
# "I want to die if I fail this exam lol" is usually a figure of speech: the turn is answered as usual and
# starts with one gentle line that still gives the help lines. Words like "suicide" always get the full reply.
FIGURE_OF_SPEECH = re.compile(
    r"\b(?:lol|lmao|haha\w*|jk|just kidding|kidding|literally)\b|[😂🤣💀]|"
    r"\b(?:want|wanna|going)\s+to\s+die\s+(?:if|when|because|cuz|of)\b|"
    r"\bkill\s+myself\s+(?:if|when|because|cuz)\b", re.I)
SERIOUS_SELF_HARM = re.compile(r"\bsuicid\w*|\bend(?:ing)?\s+my\s+life\b|\bdon['’]?t\s+want\s+to\s+(?:live|be alive)\b"
                               r"|\b(?:hurt(?:ing)?|harm(?:ing)?|cut(?:ting)?)\s+myself\b", re.I)
# An emergency needs a person it is happening to ("I'm having a stroke", "my roommate can't breathe"), so
# coursework ("stroke lab report", "seizure detection project", "fire drill", "on fire today") is not one.
_WHO = (r"(?:i|i['’]?m|i am|i think i['’]?m|i['’]?ve|someone|somebody|some\s?one['’]?s|"
        r"my\s+(?:friend|roommate|partner|boyfriend|girlfriend|mom|mother|dad|father|brother|sister|classmate|suitemate)|"
        r"he|she|they|he['’]?s|she['’]?s|they['’]?re)")
_NOW = r"(?:\s+(?:is|are|was|just|currently|really|might be|may be|think|thinks))*"
EMERGENCY = re.compile(
    r"\b" + _WHO + _NOW + r"\s+(?:having|had|has|have|got)\s+(?:a\s+)?"
    r"(?:heart attack|stroke|seizure|chest pains?|allergic reaction|anaphyla\w+)\b|"
    r"\b" + _WHO + _NOW + r"\s+(?:can['’]?t|cannot|can not)\s+breathe\b|"
    r"\b" + _WHO + _NOW + r"\s+(?:overdosed|took too many pills|passed out|fainted|collapsed|unconscious|choking|"
    r"bleeding\s+(?:a lot|heavily|badly|everywhere))\b|"
    # Words that do not turn up in coursework need no subject or degree: "chest pains and I can't move my arm".
    r"\bchest\s+pains?\b(?!\s+(?:lab|project|report|paper|case|study|reading|dataset|classifier|quiz|exam|homework|"
    r"assignment|lecture|chapter|module|slides))|\b(?:i['’]?m|i am)\s+bleeding\b|"
    r"\b(?:broke|broken|fractured?)\s+(?:my\s+|his\s+|her\s+|their\s+|a\s+)?(?:leg|arm|ankle|wrist|hip)\b|"
    r"\b(?:there['’]?s|there is)\s+a\s+fire\b(?!\s+(?:drill|alarm test|safety|exit))|"
    r"\b(?:my|our|the)\s+(?:building|apartment|dorm|room|house|kitchen|floor)\s+is\s+on\s+fire\b|"
    r"\bfire\s+in\s+(?:my|our)\s+(?:building|apartment|dorm|room|house|kitchen|floor)\b|"
    r"\b(?:i['’]?m|i am|i was|i['’]?ve been|i got|someone is)\s+(?:being\s+)?(?:attacked|assaulted|mugged|stabbed|"
    r"hit by a car|following me)\b|\bmedical emergency\b|\bcall\s+(?:an\s+)?ambulance\b", re.I)
SICK = re.compile(
    r"\b(?:i['’]?m|i am|i feel|i['’]?ve been|i have|i['’]?ve got|i got|feeling)\s+"
    r"(?:really\s+|very\s+|so\s+|pretty\s+|a bit\s+|kind of\s+|still\s+|super\s+)?"
    r"(?:sick|ill|unwell|under the weather|(?:the\s+|a\s+)?(?:flu|fever|cold|covid|migraine|food poisoning|"
    r"stomach bug|sore throat|concussion))\b", re.I)
EMERGENCY_REPLY = (
    "This sounds like an emergency. Call or text 911 now. On the Morningside campus you can also call Columbia "
    "Public Safety at 212-854-5555. Your deadlines can wait; when you are safe, ask me what is due and I will list it.")
SELF_HARM_REPLY = (
    "I'm really sorry you're going through this, and you don't have to handle it alone. Call or text 988 (Suicide & "
    "Crisis Lifeline) any time, or call Columbia Counseling and Psychological Services at 212-854-2878, answered "
    "24/7. If you are in immediate danger, call 911.")
PANIC = re.compile(r"\b(?:panic|anxiety)\s+attacks?\b(?!\s+(?:lab|project|report|paper|case|study|reading|quiz|exam|"
                   r"homework|assignment|lecture|chapter|module|slides))", re.I)
PANIC_REPLY = (
    "That sounds really hard, and it will pass. Try slow breaths: in for 4, out for 6. You can call Columbia "
    "Counseling and Psychological Services at 212-854-2878 (answered 24/7) or call or text 988. If you have chest "
    "pain or can't breathe, call 911. Your deadlines can wait until you feel steadier.")
SICK_CARE = "Sorry you're not feeling well; rest comes first."
SICK_REPLY = (
    SICK_CARE + " If it gets worse or feels urgent, call 911 or Columbia Health "
    "at 212-854-7426. When you're ready: ask “What's due this week?” to see what to ask extensions for, or say "
    "“Cancel tomorrow's study sessions” to free up time (you approve the change).")


SELF_HARM_NOTE = ("If that's ever more than a figure of speech, you can call or text 988 any time, or Columbia "
                  "Counseling and Psychological Services at 212-854-2878 (24/7).")


def safety_note(text: str) -> str | None:
    """A gentle line for self-harm words used as a figure of speech ("I want to die if I fail lol"); the turn
    is then answered as usual. None when the message is not one."""
    message = " ".join(text.split())
    if SELF_HARM.search(message) and FIGURE_OF_SPEECH.search(message) and not SERIOUS_SELF_HARM.search(message):
        return SELF_HARM_NOTE
    return None


def safety_reply(text: str, *, adding: bool = False) -> str | None:
    """Help lines for a message about self-harm or an emergency, or None. A task being added ("Add Stroke
    lab report due Friday") is not an emergency; a panic attack gets the counseling lines; self-harm words always get help lines, gently when they
    are a figure of speech (`safety_note`)."""
    message = " ".join(text.split())
    if SELF_HARM.search(message) and not safety_note(message):
        return SELF_HARM_REPLY
    if EMERGENCY.search(message) and not adding:
        return EMERGENCY_REPLY
    if PANIC.search(message) and not adding:
        return PANIC_REPLY
    return None
CAPABILITIES = "In chat I can add a task, answer questions about your tasks, check your email, and draft a study plan."


def unsupported_change(text: str) -> str | None:
    """The reply to a request to change saved tasks in a way chat does not support, or None.

    Plan changes ("move my study block") and email requests go to the agent as before."""
    message = " ".join(text.split())
    if PLAN_REMOVAL.match(message):
        return ("Which days should change? For example “Cancel tomorrow's study sessions”, “Move Saturday's study "
                "to Sunday”, or “Plan tomorrow 2 hours” to replace that day; you approve each change. A draft waiting "
                "for you can be rejected with its Reject button.")
    question = "?" in message or re.match(r"(?:what|which|how|is|are|did|do|does|was|were|have|has)\b", message, re.I)
    if not question and DONE_STATEMENT.match(message):
        return f"Chat can't mark tasks done yet. To do it yourself, {CHANGE_VERBS['mark']}. {CAPABILITIES}"
    if not question and NOT_NEEDED_STATEMENT.match(message) and not task_creation_requested(message):
        return f"Chat can't delete tasks yet. To do it yourself, {CHANGE_VERBS['delete']}. {CAPABILITIES}"
    match = CHANGE_REQUEST.match(message)
    if not match or re.search(r"\b(?:plans?|study|sessions?|blocks?|e-?mails?|inbox|gmail)\b", message, re.I):
        return None
    if re.match(r"(?:cancel|clear|drop|undo|set|push)" + NOT_A_TASK_OBJECT, message[match.start(1):], re.I):
        return None
    if match[1].lower() == "set" and not re.search(r"\bdue\b|\bdate\b|\bdeadline\b", message, re.I):
        return None  # "set a reminder", "set up ..." are not date changes
    verb = match[1].lower()
    action = {"mark": "mark tasks done", "complete": "mark tasks done", "finish": "mark tasks done",
              "undo": "undo changes", "switch": "change tasks", "swap": "change tasks",
              "cancel": "delete tasks", "drop": "delete tasks", "clear": "delete tasks",
              "set": "change due dates", "reschedule": "change due dates", "push": "change due dates",
              "extend": "change due dates"}.get(verb, f"{verb} tasks")
    return f"Chat can't {action} yet. To do it yourself, {CHANGE_VERBS[verb]}. {CAPABILITIES}"


# The student takes back what they just asked ("add HW due Dec 9, actually forget it", "plan tomorrow for
# 2 hours, actually I am not free"). Nothing is written.
RETRACTION = re.compile(
    r"\b(?:forget (?:it|that|about it)|never\s?mind|nvm|scratch that|cancel that|ignore that|don['’]?t bother|"
    r"actually,?\s+(?:no[.!]?$|don['’]?t\s+(?:add|plan|do)|do not\s+(?:add|plan|do))|"
    # "I'm busy" alone takes the request back; "busy on Sunday morning" is a constraint, not a refusal.
    r"i(?:['’]m| am)\s+(?:actually\s+)?(?:not free|not available|busy)\b(?!\s+(?:on|in|at|from|until|till|before|after|"
    r"this|next|during|between|until|\w+day|morning|afternoon|evening|tonight|tomorrow|today)\b)|"
    r"i\s+(?:can['’]?t|cannot)\s+(?:make it|do it)|"
    # "Add HW due Dec 9. Wait, no." / "... Cancel." at the very end of the message.
    r"(?:^|[.!?,;]\s*)(?:wait,?\s+no|no,?\s+wait|no|cancel(?:\s+(?:it|that))?)[.!]*\s*$)",
    re.I,
)


def retracted(text: str) -> bool:
    """The message takes back a request it made (or a pending one): see RETRACTION."""
    return bool(RETRACTION.search(" ".join(text.split())))


DATE_ANY = (rf"(?:{ISO_DATE}(?:T\d{{2}}:\d{{2}})?|{MONTH_DATE}|{DAY_MONTH_DATE}|{SLASH_DATE}|{SHORT_DASH_DATE}|"
            r"\b(?:this\s+|next\s+)?(?:" + "|".join(WEEKDAYS) + r")\b|"
            r"\b(?:(?:the\s+)?day\s+after\s+tomorrow|tomorrow|tonight|today)\b|\b\d{1,2}\.\d{1,2}\b|" + ORDINAL_DAY + ")")
DURATION = (r"(?:\b\d+(?:\.\d+)?\s*(?:hours?|hrs?|h|minutes?|mins?)\b|"
            r"\b(?:an?|one|two|three|four|five|six|seven|eight|half an?)\s+hours?\b|\ball day\b)")
CORRECTION_MARK = r"(?:no,?\s+wait|wait,?\s+no|wait|actually|i\s+mean|sorry|oops|correction|never\s?mind|no)"
CORRECTION_MAKE = r"(?:make\s+(?:it|that)|change\s+(?:it|that)\s+to)"
CORRECTION = re.compile(
    rf"(?:[,.;!]+\s*|\s+)(?:(?:{CORRECTION_MARK}[,:.!]*\s+)+(?:(?:{CORRECTION_MAKE}|it['’]?s|due|to)\s+)?|{CORRECTION_MAKE}\s+)"
    rf"(?P<value>{DATE_ANY}|{DURATION})\s*[.!]*\s*$",
    re.I,
)
RETRACT_THEN = re.compile(
    r"\b(?:never\s?mind|nvm|forget (?:it|that)|scratch that|ignore that|actually,?\s+no)\b[,.;:!]*\s+"
    r"(?:just\s+|instead\s+|please\s+)*(?P<tail>(?:add|create|put|remind\s+me|plan|schedule)\b.+)$",
    re.I,
)


def final_request(text: str) -> str:
    """The message as the student finally means it.

    "Add HW due Dec 9, no wait, Dec 10" → "Add HW due Dec 10"; "Plan tomorrow 2 hours, actually make it 3
    hours" → "Plan tomorrow 3 hours"; "Add HW due Dec 9... never mind, add Quiz due Dec 10" → "add Quiz due
    Dec 10". A message without a correction is returned unchanged."""
    message = " ".join(str(text or "").split())
    if match := RETRACT_THEN.search(message):
        return match["tail"].strip()
    match = CORRECTION.search(message)
    if not match:
        return message
    prefix, value = message[:match.start()], match["value"]
    kind = DURATION if re.fullmatch(DURATION, value, re.I) else DATE_ANY
    earlier = list(re.finditer(kind, prefix, re.I))
    if not earlier:  # Nothing to correct: "Add HW, due Dec 9" is not a correction.
        return message
    last = earlier[-1]
    return prefix[:last.start()] + value + prefix[last.end():]


def email_sync_requested(text: str) -> bool:
    """Return whether the student clearly asked the app to read email now.

    Mentioning an email action is not consent. Negated requests, how-to
    questions, and statements about what the app can do are rejected. Button
    syncs do not use this check because their empty message is itself an
    explicit UI action.
    """

    message = " ".join(str(text or "").split())
    if not message:
        return False

    action_target = rf"\b{EMAIL_ACTION_FORM}\b[^.?!]{{0,50}}\b{EMAIL_TARGET}\b"
    negated = (
        rf"\b(?:do\s+not|don['’]?t|never|avoid|stop|skip|without|"
        rf"no\s+need\s+to|not\s+now)\b[^.?!]{{0,60}}{action_target}"
    )
    if re.search(negated, message, re.I):
        return False

    informational = (
        rf"\b(?:how|why|when|where)\s+(?:do|can|could|should|would|will)\s+"
        rf"(?:i|we|you|the\s+app)\b[^.?!]{{0,60}}{action_target}|"
        rf"\b(?:tell|show|explain)\s+(?:me\s+)?how\s+to\b[^.?!]{{0,40}}{action_target}|"
        rf"\bwhat\s+happens\s+if\b[^.?!]{{0,50}}{action_target}"
    )
    if re.search(informational, message, re.I):
        return False

    # Short questions about new mail are requests to inspect the mailbox, not
    # mere mentions such as "I saw new emails" or "There are no new emails".
    new_mail_question = (
        rf"(?:^|\b(?:are\s+there|do\s+i\s+have|have\s+i\s+got|did\s+i\s+get)\s+)"
        rf"(?:any\s+)?(?:new|unread)\s+{EMAIL_TARGET}\b"
    )
    if re.search(new_mail_question, message, re.I):
        return True

    direct = rf"(?:^|[.!?;,]\s*|\b(?:and|then|also)\s+)(?:please\s+)?{EMAIL_ACTION}\b[^.?!]{{0,50}}\b{EMAIL_TARGET}\b"
    modal_you = (
        rf"\b(?:can|could|would|will)\s+you\s+(?:please\s+)?(?:mind\s+)?"
        rf"{EMAIL_ACTION_FORM}\b[^.?!]{{0,50}}\b{EMAIL_TARGET}\b"
    )
    first_person_request = (
        rf"\b(?:i(?:'d|\s+would)\s+like|i\s+(?:want|need))\s+you\s+to\s+"
        rf"{EMAIL_ACTION}\b[^.?!]{{0,50}}\b{EMAIL_TARGET}\b|"
        rf"\blet['’]?s\s+{EMAIL_ACTION}\b[^.?!]{{0,50}}\b{EMAIL_TARGET}\b"
    )
    return bool(re.search("|".join((direct, modal_you, first_person_request)), message, re.I))


# Due dates a student types that the other patterns miss: today, tonight, tomorrow, the day after
# tomorrow, and a dotted month.day after "due/by/on" ("due 12.9"; a bare "3.5" may be a version or a score).
RELATIVE_DAY = r"\b(?:(?:the\s+)?day\s+after\s+tomorrow|tomorrow|tonight|today|yesterday)\b(?!['’]s)"
DOT_DATE = r"(?:\b(?:due|by|on|before)\s+|^\s*)(\d{1,2})\.(\d{1,2})(?![\d.])"
RELATIVE_OFFSETS = {"today": 0, "tonight": 0, "tomorrow": 1, "yesterday": -1}


def explicit_due_date(text: str) -> date | None:
    """Resolve one clear date from the student's own message: 2026-12-11, Dec 11, 12/11, due 12.11,
    (next) Friday, today, tonight, tomorrow, or the day after tomorrow."""
    dates = named_dates(text)
    for word in re.findall(RELATIVE_DAY, text, re.I):
        word = word.lower()
        dates.add(current_date() + timedelta(days=RELATIVE_OFFSETS.get(word, 2)))
    for month, day in re.findall(DOT_DATE, text, re.I):
        try:
            dates.add(infer_year(int(month), int(day)))
        except ValueError:
            dates.add(None)
    return dates.pop() if len(dates) == 1 and None not in dates else None


# Clauses of a message that adds several tasks ("HW due Dec 9 and Quiz due Dec 11"). A comma before a
# year ("Dec 9, 2026") does not split.
CLAUSE_SPLIT = r"\s*(?:[;]|,(?!\s*\d{4}\b)|\band\b|\balso\b|\bplus\b)\s*"


def due_for(title: str, message: str) -> date | None:
    """The due date the student gave for this one task.

    Its own clause's date ("HW due Dec 9 and Quiz due Dec 11" → Dec 9 for HW). A clause without a date
    shares the first date after it ("HW and Quiz due Dec 11" → both Dec 11), never one before it, which
    belongs to another task. A title the clauses do not name falls back to the whole message."""
    clauses = [part for part in re.split(CLAUSE_SPLIT, message, flags=re.I) if part.strip()]
    owns = [index for index, clause in enumerate(clauses) if names_task(title, clause)]
    if not owns or len(clauses) == 1:
        return explicit_due_date(message)
    found = set()
    for own in owns:  # "HW due Dec 9 and HW due Dec 10" names HW twice: two dates, so none is chosen.
        for clause in clauses[own:]:
            if named_dates(clause) or re.search(RELATIVE_DAY, clause, re.I) or re.search(DOT_DATE, clause, re.I):
                found.add(explicit_due_date(clause))
                break
        else:
            found.add(None)
    return found.pop() if len(found) == 1 else None


def named_dates(text: str) -> set[date | None]:
    """Calendar dates and weekdays ("Friday", "next Monday") in the student's message."""
    dates = mentioned_dates(text)
    today = current_date()
    for week, weekday in re.findall(WEEKDAY_DATE, text, re.I):
        dates.add(resolve_weekday(today, WEEKDAYS.index(weekday.lower()), week.lower()))
    return dates


def mentioned_dates(text: str) -> set[date | None]:
    """Collect explicit calendar dates in a reply. None marks an impossible date."""
    found: set[date | None] = set()

    def add(year, month, day):
        try:
            found.add(date(int(year), int(month), int(day)) if year else infer_year(int(month), int(day)))
        except ValueError:
            found.add(None)

    for value in re.findall(ISO_DATE, text):
        add(*value.split("-"))
    for month, day, year in re.findall(MONTH_DATE, text, re.I):
        add(year, MONTHS.index(month.lower()) + 1, day)
    for month, day, year in re.findall(SLASH_DATE, text):
        add(year, month, day)
    for month, day in re.findall(SHORT_DASH_DATE, text):
        add(None, month, day)
    for day, month, year in re.findall(DAY_MONTH_DATE, text, re.I):
        add(year, MONTHS.index(month.lower()) + 1, day)
    for day in re.findall(ORDINAL_DAY, text, re.I):
        today = current_date()
        try:
            found.add(date(today.year, today.month, int(day)) if int(day) >= today.day else
                      date(today.year + today.month // 12, today.month % 12 + 1, int(day)))
        except ValueError:
            found.add(None)
    return found


def content_words(text: str) -> set[str]:
    """Words that name a task: "chemistry", "quiz", "algebra"; not dates, weekdays, or filler."""
    words = {word.rstrip("s") for word in re.findall(r"[a-z]+", text.lower().replace("'", ""))
             if len(word) >= 4 and word not in FILLER}
    calendar = {name.rstrip("s") for name in WEEKDAYS} | set(MONTHS)
    return {w for w in words if w not in FILLER and w[:3] not in calendar and w not in calendar}


def premise_notes(message: str, lookup: dict) -> tuple[list[str], bool]:
    """Lines that answer a date the student stated ("my quiz is due Dec 11, right?") from the lookup.

    The second value is True when the saved data contradicts the student: no saved open task is due
    on a date they named inside the period the lookup covered, or the tasks due that day are not the
    one they named. A date outside the period is reported as not checked, never as missing. The lines
    do not repeat the student's date, so the reply states only dates that are saved.
    """
    window = period_range(lookup["period"]) if lookup["period"] in PERIOD_WORDS else None
    due_on: dict[date, list[str]] = {}
    for row in lookup["dated"]:
        due_on.setdefault(date.fromisoformat(row["due"]), []).append(row["title"])
    named = content_words(message)
    missing, others, unchecked = False, [], False
    for day in sorted(day for day in named_dates(message) if day is not None):
        if window and not window[0] <= day < window[1]:
            unchecked = True
        elif day not in due_on:
            missing = True
        elif named and not any(named & content_words(title) for title in due_on[day]):
            others += [f"{title} · {day.isoformat()}" for title in due_on[day]]
    lines = []
    if missing:
        lines.append("None of your saved open tasks is due on the date you gave.")
        # "Is my tuition payment due Dec 20?" with "Spring tuition balance" saved for Dec 18: say so first.
        same = [f"{row['title']} · {row['due']}" for row in lookup["dated"] if named & content_words(row["title"])]
        if same:
            lines.append(f"Saved with that name: {', '.join(same)}.")
    if others:
        lines.append(f"No saved task by that name is due that day. Due then: {', '.join(others)}.")
    if unchecked:
        lines.append(f"I only checked {PERIOD_WORDS[lookup['period']]}, which does not include the date you gave. "
                     'Ask "List all my saved tasks" to check every date.')
    return lines, missing or bool(others)


def asks_completed(message: str) -> bool:
    """'Show completed tasks', 'what have I finished?'; not 'what is not done yet?'."""
    return bool(re.search(r"\b(?:completed|finished|done)\b", message, re.I)) and not re.search(
        r"\b(?:not|un\w+|still|left|open|remaining|yet|need to|have to)\b", message, re.I)


def task_lookup_requested(message: str, lookup: dict | None = None) -> bool:
    """A task question can use a saved title or ask for deadlines, a list, or plan conflicts."""
    if LOOKUP_REQUEST.search(message) or asks_completed(message):
        return True
    context = lookup or {}
    name = context.get("ambiguous") or (context.get("task") or {}).get("title")
    return bool(name and names_task(name, message))


def asked_day(message: str, lookup: dict) -> date | None:
    """The one day a question about deadlines names ("which tasks are due Dec 9?", "anything due
    tomorrow?"), if the lookup's period covers it."""
    if not re.search(r"\b(?:due|deadlines?)\b", message, re.I):
        return None
    day = explicit_due_date(message)
    window = period_range(lookup["period"]) if lookup["period"] in PERIOD_WORDS else None
    return day if day is not None and (window is None or window[0] <= day < window[1]) else None


def render_lookup(lookup: dict, message: str = "") -> str:
    """Deterministic answer built only from the retrieve_context result.

    If the student stated a date the saved tasks do not support (a false premise such as "my quiz is
    due Dec 11, right?"), the answer says so first instead of leaving them to notice it in a list.
    """
    if missing := lookup.get("missing"):
        return f"No saved task matches {missing}. Check the course or task name."
    lead, contradicted = premise_notes(message, lookup)
    if name := lookup.get("ambiguous"):  # "When is HW3 due?" with HW3 saved for two courses.
        found = [*lookup["dated"], *lookup["needs_review"]]
        rows = [f"- {row['title']} · {row['due'] or 'no due date'}"
                + (f" · Needs details: {', '.join(row['needs'])}" if row.get("needs") else "") for row in found]
        return "\n".join([f"Which {name} do you mean?", *rows])
    if task := lookup.get("task"):
        due = f"Due {task['due']}" if task["due"] else "No due date saved"
        needs = task.get("needs", [])
        status = "Completed" if task["completed"] else "Open"
        deadline_only = bool(re.search(r"\b(?:due|deadlines?|when)\b", message, re.I)) and not re.search(
            r"how long|how much time|estimat|\btake\b|\bduration\b", message, re.I)
        lines = [f"{task['title']} · {due}" + (f" · {status}" if task["completed"] or not deadline_only else "")]
        if needs:
            lines[0] = f"{task['title']} · {due} · Needs details: {', '.join(needs)}"
        elif deadline_only and task["review"]:
            lines[0] += " · Check in Tasks"
        if not deadline_only:
            lines.append(f"Estimated time: {task['estimate']}")
        if task["review"] and not deadline_only:
            lines.append(f"Needs review: {task['review']}")
        if lookup["similar"] and re.search(r"\b(?:related|similar|compare)\b|other tasks", message, re.I):
            lines.append("Related tasks:")
            for row in lookup["similar"]:
                detail = f" · {row['due']}" if row["due"] else ""
                if row["took_minutes"]:
                    detail += f" · took {row['took_minutes']} min"
                lines.append(f"- {row['title']}{detail}")
        return "\n".join([*lead, *lines])
    done = [f"- {row['title']}" + (f" · {row['due']}" if row["due"] else "") for row in lookup.get("completed", [])]
    # "List everything including completed": open tasks, then the completed ones.
    both = asks_completed(message) and re.search(r"\b(?:includ\w*|everything|all|both|as well)\b", message, re.I)
    if asks_completed(message) and not both:
        head = "Completed tasks:"
        if re.search(r"\bhow many\b", message, re.I):
            head = f"You have completed {len(done)} task{'s' if len(done) != 1 else ''}" + (":" if done else ".")
        return "\n".join([head, *done] if done or head != "Completed tasks:" else ["No completed tasks were found for this period."])
    named = content_words(message)
    dated = lookup["dated"]
    ready = [row for row in dated if not row.get("needs")]
    pending = [row for row in [*dated, *lookup["needs_review"]]
               if row.get("needs") or not row.get("due")]

    def pending_line(row: dict) -> str:
        due = f" · {row['due']}" if row.get("due") else ""
        return f"- {row['title']}{due} · missing {', '.join(row.get('needs') or ['due date'])}"

    day = asked_day(message, lookup)
    if day is not None and not named:  # "Which tasks are due Dec 9?": that day only.
        rows = [f"- {row['title']} · {row['due']}" for row in ready if row["due"] == day.isoformat()]
        waiting = [pending_line(row) for row in pending if row.get("due") == day.isoformat()]
        if rows or waiting:
            return "\n".join(([f"Due {day.isoformat()}:", *rows] if rows else [])
                             + (["", f"Needs details (saved date {day.isoformat()}):", *waiting] if waiting else [])).strip()
        if WEEKDAY_LOOKUP.fullmatch(message):
            return f"Nothing in your saved open tasks is due {day.isoformat()}."
        if not lead:
            lead = [f"Nothing in your saved open tasks is due {day.isoformat()}."]
    today = current_date().isoformat()
    if re.search(r"\b(?:overdue|past\s+due|late)\b", message, re.I):
        late = [f"{row['title']} · {row['due']}" for row in ready if row["due"] < today]
        waiting = [pending_line(row) for row in pending if row.get("due") and row["due"] < today]
        tail = ["", "Needs details (past saved date):", *waiting] if waiting else []
        return "\n".join([*lead, f"Overdue: {', '.join(late)}." if late else "None of these open tasks is overdue.", *tail])
    lines = [f"- {row['title']} · {row['due']}" for row in ready if row["due"] >= today]
    head = "Open tasks from your saved list:" if lines else "No open tasks were found for this period."
    if re.search(r"\bhow many\b", message, re.I):
        count = len(lines)
        head = (f"You have {count} open task{'s' if count != 1 else ''}"
                + (f" ({len(pending)} need{'s' if len(pending) == 1 else ''} details separately)" if pending else "")
                + (":" if count or pending else "."))
    # A blank line ends the Markdown list, so these lines are not glued onto its last item.
    tail = ["", "Needs details:", *[pending_line(row) for row in pending]] if pending else []
    # Suggest adding only when the student named a task ("my chemistry quiz") that is not saved under any
    # name, not for "is anything due Friday?".
    saved = any(named & content_words(row["title"]) for row in [*lookup["dated"], *lookup["needs_review"]])
    hint = ["", 'To save a new one, say "add ... due YYYY-MM-DD".'] if contradicted and named and not saved else []
    finished = ["", "Completed:", *done] if both and done else []
    return "\n".join([*lead, head, *lines, *tail, *finished, *hint])
