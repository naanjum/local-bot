"""Instant skills: the everyday things Siri/Alexa/Google Assistant answer without
thinking. Pattern-matched, no language model, so they respond in well under a second.
Anything that does not match falls through to the agent."""
from __future__ import annotations

import random
import re
from datetime import datetime

from . import scheduler
from .config import load_settings
from .errors import ToolError
from .memory import Memory

SAY_PREFIX = "!say:"          # a scheduled task that just speaks (timers, reminders)

_NUM_WORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
              "eight": 8, "nine": 9, "ten": 10, "fifteen": 15, "twenty": 20, "thirty": 30, "forty": 40,
              "forty five": 45, "fifty": 50, "sixty": 60, "half": 0.5}
_NUM = r"(\d+(?:\.\d+)?|a|an|one|two|three|four|five|six|seven|eight|nine|ten|fifteen|twenty|thirty|forty five|forty|fifty|sixty|half an?|half)"
_UNIT = r"(seconds?|secs?|minutes?|mins?|hours?|hrs?)"

JOKES = [
    "Why don't scientists trust atoms? Because they make up everything.",
    "I told my computer I needed a break. It said no problem, and went to sleep.",
    "Why did the developer go broke? Because he used up all his cache.",
    "I would tell you a UDP joke, but you might not get it.",
    "There are ten kinds of people: those who understand binary and those who don't.",
    "Why do programmers prefer dark mode? Because light attracts bugs.",
]

CAPABILITIES = ("I can set timers and reminders, check the weather and the news, do maths, control the volume and your music, "
                "open apps and websites, search the web, read your calendar, run tasks on your Mac, and schedule jobs to run "
                "on their own. Ask me anything, or tell me what to get done.")


def _qty(word: str) -> float:
    word = word.lower().strip()
    if word.startswith("half"):
        return 0.5
    return float(word) if re.fullmatch(r"\d+(?:\.\d+)?", word) else float(_NUM_WORDS.get(word, 1))


def _minutes(amount: str, unit: str) -> float:
    n = _qty(amount)
    unit = unit.lower()
    if unit.startswith(("sec",)):
        return n / 60
    if unit.startswith(("hour", "hr")):
        return n * 60
    return n


def _human(minutes: float) -> str:
    if minutes < 1:
        return "%d seconds" % round(minutes * 60)
    if minutes >= 60 and abs(minutes / 60 - round(minutes / 60)) < 1e-9:
        h = int(round(minutes / 60))
        return "%d hour%s" % (h, "" if h == 1 else "s")
    if minutes >= 60:
        h, rest = divmod(int(round(minutes)), 60)
        return "%d hour%s and %d minute%s" % (h, "" if h == 1 else "s", rest, "" if rest == 1 else "s")
    m = int(minutes) if minutes == int(minutes) else round(minutes, 1)
    return "%s minute%s" % (m, "" if m == 1 else "s")


def _add_task(goal: str, minutes: float = None, at: datetime = None) -> int:
    from datetime import timedelta, timezone
    when = at or (datetime.now().astimezone() + timedelta(minutes=minutes))
    mem = Memory(load_settings().db_path)
    try:
        return mem.add_task(goal, "once", "", when.astimezone(timezone.utc).isoformat(timespec="seconds"))
    finally:
        mem.close()


def _clock_time(h: str, m: str, ap: str, text: str = "") -> datetime:
    """Build the next occurrence of a spoken clock time. Bare hours ("at 5") are ambiguous:
    use words like evening/morning if present, otherwise ask rather than guess 5 AM."""
    ap = (ap or "").lower()
    if not ap:
        if re.search(r"\b(evening|afternoon|tonight|night)\b", text):
            ap = "pm"
        elif re.search(r"\bmorning\b", text):
            ap = "am"
        elif int(h) <= 12:
            raise ToolError("do you mean a m or p m?")
    if ap and not (1 <= int(h) <= 12):
        raise ToolError("that is not a valid time")
    hour = int(h) % 12 + (12 if ap.startswith("p") else 0) if ap else int(h)
    if hour > 23 or int(m or 0) > 59:
        raise ToolError("that is not a valid time")
    return scheduler.next_daily("%d:%02d" % (hour, int(m or 0)))


def _compound_minutes(t: str):
    """'2 hours 30 minutes', '1 hour and 15 minutes', 'two and a half minutes'."""
    m = re.search(r"%s\s*%s\s*(?:and\s*)?%s\s*%s" % (_NUM, _UNIT, _NUM, _UNIT), t)
    if m:
        return _minutes(m.group(1), m.group(2)) + _minutes(m.group(3), m.group(4))
    m = re.search(r"%s and a half\s*%s" % (_NUM, _UNIT), t)
    if m:
        return _minutes(m.group(1), m.group(2)) + _minutes("half", m.group(2))
    return None


def skill_timer(t: str):
    if re.search(r"\b(cancel|stop|clear|delete|left|remaining|how (?:much|long)|done|finished|is the|are the)\b", t) and "remind me" not in t:
        return None
    comp = _compound_minutes(t) if "timer" in t else None
    if comp:
        _add_task(SAY_PREFIX + "Your %s timer is done." % _human(comp), comp)
        return "Timer set for %s." % _human(comp)
    m = (re.search(r"\b(?:set|start|create)?\s*(?:a |an )?%s[\s-]*%s\s+timer\b" % (_NUM, _UNIT), t)
         or re.search(r"\btimer\s+(?:for|of)\s+%s\s*%s" % (_NUM, _UNIT), t))
    if m:
        minutes = _minutes(m.group(1), m.group(2))
        if minutes <= 0:
            return "A timer needs a length of time."
        _add_task(SAY_PREFIX + "Your %s timer is done." % _human(minutes), minutes)
        return "Timer set for %s." % _human(minutes)
    m = re.search(r"remind me in %s\s*%s\s+(?:to |that )?(.+)" % (_NUM, _UNIT), t) or \
        re.search(r"remind me (?:to |that )?(.+?) in %s\s*%s$" % (_NUM, _UNIT), t)
    if m:
        a, b = m.groups()[:2] if m.re.pattern.startswith("remind me in") else m.groups()[1:3]
        what = m.group(3) if m.re.pattern.startswith("remind me in") else m.group(1)
        minutes = _minutes(a, b)
        _add_task(SAY_PREFIX + "Reminder: %s." % what.strip(" ."), minutes)
        return "Okay, I'll remind you in %s." % _human(minutes)
    m = re.search(r"remind me at (\d{1,2})(?::(\d{2}))?\s*(am|pm|a m|p m)?\s*(?:to |that )?(.+)", t) or \
        re.search(r"remind me (?:to |that )?(.+?) at (\d{1,2})(?::(\d{2}))?\s*(am|pm|a m|p m)?$", t)
    if m:
        if m.re.pattern.startswith("remind me at"):
            h, mm, ap, what = m.groups()
        else:
            what, h, mm, ap = m.groups()
        when = _clock_time(h, mm, (ap or "").replace(" ", ""), t)
        _add_task(SAY_PREFIX + "Reminder: %s." % what.strip(" ."), at=when)
        return "Okay, I'll remind you at %s." % when.strftime("%-I:%M %p")
    m = re.search(r"(?:wake me(?: up)?|set (?:an |the )?alarm)(?: for| at)?\s*(\d{1,2})(?::(\d{2}))?\s*(am|pm|a m|p m)?(?!\s*(?:minutes?|hours?|seconds?))", t)
    if m:
        when = _clock_time(m.group(1), m.group(2), (m.group(3) or "").replace(" ", ""), t)
        _add_task(SAY_PREFIX + "Time to wake up. It is %s." % when.strftime("%-I:%M %p"), at=when)
        return "Alarm set for %s." % when.strftime("%-I:%M %p")
    return None


def skill_cancel_timers(t: str):
    if not re.search(r"^(cancel|clear|delete|stop|turn off|remove) (all |every |my |the |that |this |\d+ minute |\w+ minute |\d+ hour )*(timers?|reminders?|alarms?)$", t):
        return None
    mem = Memory(load_settings().db_path)
    try:
        n = 0
        for row in mem.list_tasks():
            if row["goal"].startswith(SAY_PREFIX):
                n += mem.cancel_task(row["id"])
    finally:
        mem.close()
    return "Cancelled %d." % n if n else "You have no timers or reminders."


def skill_list_timers(t: str):
    if not re.match(r"^(what|which|any|list|how many|show)\b.*\b(timers?|reminders?|alarms?)\b(?:.*\b(have|set|running|active|left)\b)?.{0,20}$", t) or len(t.split()) > 9:
        return None
    mem = Memory(load_settings().db_path)
    try:
        rows = [r for r in mem.list_tasks() if r["goal"].startswith(SAY_PREFIX)]
    finally:
        mem.close()
    if not rows:
        return "You have no timers or reminders."
    now = datetime.now().astimezone()
    parts = []
    for r in rows[:5]:
        left = (datetime.fromisoformat(r["next_run"]) - now).total_seconds() / 60
        parts.append("%s in %s" % (r["goal"][len(SAY_PREFIX):].rstrip("."), _human(max(left, 0.1))))
    return "You have %d: %s." % (len(rows), "; ".join(parts))


def skill_weather(t: str):
    if not re.search(r"\b(weather|forecast|temperature outside|is it (going to )?(rain|snow)|will it rain|how (hot|cold) is it)\b", t):
        return None
    from .tools import assistant
    city = None
    m = re.search(r"\b(?:in|for|at)\s+([a-z][a-z .'-]{1,40}?)(?:\s+(?:today|tomorrow|right now|now|tonight)|$)", t)
    if m:
        city = m.group(1).strip()
    return assistant.weather(city)["summary"]


def skill_news(t: str):
    if not re.fullmatch(r"(?:what(?:'s| is) )?(?:the )?(?:latest |today's |top )?(?:news|headlines)(?: today| right now)?|(?:tell me|read me|give me) (?:the )?(?:latest |today's |top )?(?:news|headlines)|what(?:'s| is) happening(?: in the world)?", t):
        return None
    from .tools import assistant
    return "Here are the headlines. " + " ... ".join(assistant.news_headlines(4))


def skill_calc(t: str):
    m = re.match(r"(?:what(?:'s| is)|calculate|compute|how much is|whats)\s+(.+)", t)
    expr = m.group(1) if m else None
    if not expr or not re.search(r"\d", expr):
        return None
    if not re.search(r"[+\-*/%]|plus|minus|times|divided|multiplied|percent|squared|cubed|root|power|over", expr):
        return None
    from .tools import assistant
    try:
        return "That's %s." % assistant.calculate(expr)
    except ToolError:
        return None


def skill_volume(t: str):
    from .tools import assistant
    if re.fullmatch(r"unmute(?: the)?(?: sound| volume| audio| mac| computer)?", t):
        return assistant.set_volume(mute=False)
    if re.fullmatch(r"mute(?: the)?(?: sound| volume| audio| mac| computer)?", t):
        return assistant.set_volume(mute=True)
    m = re.search(r"\bvolume (?:to|at) (\d{1,3})", t) or re.search(r"\bset (?:the )?volume (?:to )?(\d{1,3})", t)
    if m:
        return assistant.set_volume(level=int(m.group(1)))
    if re.fullmatch(r"(?:volume up|turn it up|louder|turn (?:the )?volume up|increase (?:the )?volume|make it louder|raise (?:the )?volume)", t):
        return assistant.set_volume(change=15)
    if re.fullmatch(r"(?:volume down|turn it down|quieter|softer|turn (?:the )?volume down|lower (?:the )?volume|decrease (?:the )?volume|make it quieter)", t):
        return assistant.set_volume(change=-15)
    return None


def skill_music(t: str):
    from .tools import assistant
    if re.fullmatch(r"what(?:'s| is) (?:this song|playing(?: right now)?|this)|what song is (?:this|playing)|what(?:'s| is) currently playing", t):
        return assistant.music_control("now_playing")
    if re.fullmatch(r"(?:pause|stop)(?: the)?(?: music| song| playback)?|pause it", t):
        assistant.music_control("pause"); return "Paused."
    if re.fullmatch(r"(?:play|resume)(?: the)?(?: music| song)?|resume playback", t):
        assistant.music_control("play"); return "Playing."
    if re.fullmatch(r"(?:next|skip)(?: the)?(?: song| track)?|skip", t):
        assistant.music_control("next"); return "Next track."
    if re.fullmatch(r"(?:previous|last|go back)(?: song| track)?", t):
        assistant.music_control("previous"); return "Previous track."
    return None


def skill_joke(t: str):
    return random.choice(JOKES) if re.fullmatch(r"(?:tell me |say |got )?(?:a |another |one more )?(?:joke|funny joke)|make me laugh|say something funny|tell me something funny", t) else None


def skill_help(t: str):
    return CAPABILITIES if re.fullmatch(r"(what can you do|what do you do|help|help me|what are your (abilities|skills|capabilities)|who are you)", t) else None


def skill_remember(t: str):
    m = re.match(r"remember (?:that )?my (?:home )?city is ([a-z .'-]{2,40})$", t)
    mem = Memory(load_settings().db_path)
    try:
        if m:
            city = m.group(1).strip().title()
            mem.remember("city", city, source="user")
            return "Got it. Your city is %s." % city
        m = re.match(r"remember (?:that )?(.+)", t)
        if m:
            key = "note:" + datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")
            mem.remember(key, m.group(1), source="user")
            return "I'll remember that."
        if re.fullmatch(r"what (?:do you remember|did i tell you)(?: about me)?", t):
            notes = [r["value"] for r in mem.all_facts() if r["key"].startswith("note:")][-5:]
            return ("You told me: " + "; ".join(notes) + ".") if notes else "You haven't asked me to remember anything yet."
    finally:
        mem.close()
    return None


def _installed_app(name: str):
    """Case-insensitive match against installed applications, so 'open the pod bay doors' is
    not mistaken for an app launch."""
    from pathlib import Path
    want = name.lower().strip()
    for folder in ("/Applications", "/System/Applications", "/System/Applications/Utilities",
                   "/Applications/Utilities", str(Path.home() / "Applications")):
        try:
            for entry in Path(folder).iterdir():
                if entry.suffix == ".app" and entry.stem.lower() == want:
                    return entry.stem
        except OSError:
            continue
    return None


def skill_open(t: str):
    from .tools import mac
    m = re.match(r"(?:open|launch|start|go to|take me to)\s+(.+)", t)
    if not m:
        return None
    target = re.sub(r"^(?:the|my)\s+", "", m.group(1).strip(" ."))
    target = re.sub(r"\s+(?:app|application)$", "", target)
    if re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)*\.(com|org|net|io|edu|gov|co|ai|dev|app|uk|ca|de|in)(/\S*)?", target):
        mac.open_url("https://" + target)
        return "Opening %s." % target
    if len(target.split()) > 3 or re.search(r"\b(file|folder|document|and|then)\b", target):
        return None            # a real task, not "open Safari"
    name = _installed_app(target)
    if name is None:
        return None            # not an app we know: let the agent work out what was meant
    mac.open_app(name)
    return "Opening %s." % name


def skill_search(t: str):
    m = re.match(r"(?:search|google|look up|search the web)(?: the web)?(?: for)?\s+(.+)", t)
    if not m:
        return None
    query = m.group(1)
    if re.match(r"(?:my|the|this|these|those|all)\b|.*\b(files?|folders?|emails?|mail|computer|mac|documents?|downloads?)\b", query):
        return None            # a local search: that is a job for the agent, not Google
    from urllib.parse import quote_plus
    from .tools import mac
    mac.open_url("https://www.google.com/search?q=" + quote_plus(query))
    return "Searching the web for %s." % query


def skill_battery(t: str):
    if not re.fullmatch(r"(?:what(?:'s| is) )?(?:my |the )?(?:battery|charge)(?: level| percentage| left| status)?(?: is)?(?: at)?|how much battery (?:do i have|is left)(?: left)?|how(?:'s| is) my battery", t):
        return None
    from .tools import mac
    return "Battery: " + mac.system_info()["battery"].split(";")[0].replace("\t", " ")


def skill_screenshot(t: str):
    if not re.fullmatch(r"(?:take|grab|capture) (?:a )?screenshot|screenshot|(?:take|grab|capture) (?:a )?screenshot of (?:my|the) screen", t):
        return None
    from .tools import mac
    return "Saved a screenshot to %s." % mac.screenshot()


SKILLS = [skill_cancel_timers, skill_list_timers, skill_timer, skill_weather, skill_news, skill_volume,
          skill_music, skill_calc, skill_joke, skill_help, skill_remember, skill_screenshot, skill_battery,
          skill_search, skill_open]


def normalise(text: str) -> str:
    t = (text or "").lower().replace("’", "'")
    t = re.sub(r"[?!,]", " ", t)
    t = re.sub(r"\s+(please|for me|jarvis)\b", "", t)
    t = re.sub(r"^(please|could you|can you|would you|will you|hey|ok|okay)\s+", "", t)
    t = re.sub(r"(?<=\d)\.(?!\d)", "", t)          # "7 a.m." -> "7 am"
    t = t.replace("a.m", "am").replace("p.m", "pm")
    return re.sub(r"\s+", " ", t).strip(" .")


def dispatch(text: str):
    """Return the spoken answer for an instant skill, or None to hand over to the agent."""
    t = normalise(text)
    if not t:
        return None
    for skill in SKILLS:
        try:
            out = skill(t)
        except ToolError as exc:
            return "I couldn't do that. %s" % exc
        except Exception as exc:       # a skill must never take the daemon down
            return "I couldn't do that. %s" % exc
        if out is not None:
            return out if isinstance(out, str) else str(out)
    return None
