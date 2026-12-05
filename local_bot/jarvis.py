"""JARVIS: the conversational layer on top of the agent.

- wake word ("Jarvis, ...") with an Alexa-style follow-up window
- instant local answers (time, date, greetings, stop, approvals) that need no model
- everything else goes to the agent, which uses tools to actually do the work
- replies are short and speakable
"""
from __future__ import annotations

import re
import threading
import time
from datetime import datetime

PERSONA = """

Persona: you are JARVIS, the user's personal AI: calm, precise, a little dry, British
in tone, never gushing. Your final reply is read aloud, so keep it to one to three
short plain sentences: no markdown, no lists, no code, no emojis, no raw URLs.
Tasks are done by CALLING TOOLS, never by describing them. You may only say a task is
done after a tool result confirmed it. Plain questions and chat need no tool.
If something is waiting for approval, say so. If you could not do it, say why in one sentence.
"""

WAKE_ALIASES = ("jarvis", "jarvus", "jarvas", "jarvice", "javis")
_WAKE_RE = re.compile(
    r"^\s*(?:(?:hey|hi|hello|okay|ok|yo|oi)[\s,]+)?(?:%s)\b[\s,:.!-]*" % "|".join(WAKE_ALIASES), re.I)
_ANY_WAKE_RE = re.compile(r"\b(?:%s)\b" % "|".join(WAKE_ALIASES), re.I)


def parse_wake(text: str):
    """Returns (woke, command). 'Hey Jarvis, open Safari' -> (True, 'open Safari').
    A bare 'Jarvis' -> (True, ''). Anything without the wake word -> (False, text)."""
    text = (text or "").strip()
    match = _WAKE_RE.match(text)
    if match:
        return True, text[match.end():].strip()
    # "open Safari, Jarvis" / "what time is it jarvis"
    tail = re.search(r"[\s,]+(?:%s)[\s.!?]*$" % "|".join(WAKE_ALIASES), text, re.I)
    if tail:
        return True, text[:tail.start()].strip()
    return False, text


def contains_wake(text: str) -> bool:
    return bool(_ANY_WAKE_RE.search(text or ""))


class Quick:
    """An answer produced without the model."""

    def __init__(self, text, action=None):
        self.text, self.action = text, action


def _greeting(now):
    hour = now.hour
    part = "morning" if hour < 12 else ("afternoon" if hour < 18 else "evening")
    return "Good %s. At your service." % part


def quick_intent(text: str, now: datetime = None, pending: list = None):
    """Return a Quick for trivially local requests, else None."""
    now = now or datetime.now()
    t = re.sub(r"[^\w\s#']", " ", (text or "").lower()).strip()
    t = re.sub(r"\s+", " ", t)
    if not t:
        return None
    if re.fullmatch(r"(what(?:'s| is) the )?time(?: is it)?(?: right)?(?: now)?|what time is it(?: now)?|tell me the time|current time", t):
        return Quick("It is %s." % now.strftime("%-I:%M %p"))
    if re.fullmatch(r"(what(?:'s| is) )?(the |today's )?(date|day)(?: is it)?(?: today)?|what day is it(?: today)?|what is today's date", t):
        return Quick("Today is %s." % now.strftime("%A, %B %-d, %Y"))
    if re.fullmatch(r"(good )?(morning|afternoon|evening)|hello|hi|hey|are you there|you there|status|how are you|wake up daddy's home", t):
        return Quick(_greeting(now))
    if re.fullmatch(r"(thanks|thank you|cheers)( jarvis| so much| a lot)?", t):
        return Quick("You're welcome.")
    if re.fullmatch(r"(stop|be quiet|quiet|shut up|silence|enough|cancel|never ?mind)", t):
        return Quick("", action="stop_speaking")
    if re.fullmatch(r"(go to sleep|stand by|standby|sleep|that will be all|that'll be all|dismissed|goodnight|good night)", t):
        return Quick("Standing by.", action="sleep")
    match = re.fullmatch(r"(approve|deny|reject|decline)(?: it| that| the (?:action|request))?(?: (?:number|#|no))? ?#?(\d+)?", t)
    if match:
        verb = "approve" if match.group(1) == "approve" else "deny"
        number = match.group(2)
        pending = pending or []
        if number is None:
            if len(pending) == 1:
                number = str(pending[0])
            elif not pending:
                return Quick("Nothing is waiting for approval.")
            else:
                return Quick("There are %d actions waiting. Say %s and a number." % (len(pending), verb))
        return Quick("", action="%s:%s" % (verb, number))
    return None


class Session:
    """Conversation state for one user: wake window + short history."""

    def __init__(self, wake_required: bool = True, window_seconds: float = 25.0,
                 history_turns: int = 6, clock=time.monotonic):
        self.wake_required = wake_required
        self.window = window_seconds
        self.history_turns = history_turns
        self._clock = clock
        self._awake_until = 0.0
        self.history = []
        self.lock = threading.Lock()

    def awake(self) -> bool:
        return self._clock() < self._awake_until

    def open_window(self):
        self._awake_until = self._clock() + self.window

    def route(self, text: str, source: str = "text"):
        """Decide what to do with an utterance.
        Returns (kind, command) where kind is 'ignore' | 'wake' | 'command'."""
        woke, command = parse_wake(text)
        if source == "text" or not self.wake_required:
            # typed input never needs the wake word, but may include it
            return ("command", command) if (command or not woke) else ("wake", "")
        if woke:
            self.open_window()
            return ("command", command) if command else ("wake", "")
        if self.awake():
            self.open_window()
            return ("command", text.strip())
        return ("ignore", text)

    def remember(self, user: str, assistant: str):
        self.history.append({"role": "user", "content": user})
        self.history.append({"role": "assistant", "content": assistant})
        self.history = self.history[-2 * self.history_turns:]
