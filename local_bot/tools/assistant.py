"""Everyday-assistant abilities: weather, news, calculator, volume, music, calendar,
reminders. Registered as agent tools AND called directly by the instant skills."""
from __future__ import annotations

import ast
import json
import math
import operator
import re
import subprocess
import urllib.parse
import xml.etree.ElementTree as ET

from ..config import load_settings
from ..errors import ToolError
from ..memory import Memory
from ..registry import tool
from .web import _get

WMO = {0: "clear sky", 1: "mostly clear", 2: "partly cloudy", 3: "overcast", 45: "foggy", 48: "foggy",
       51: "light drizzle", 53: "drizzle", 55: "heavy drizzle", 61: "light rain", 63: "rain", 65: "heavy rain",
       66: "freezing rain", 67: "freezing rain", 71: "light snow", 73: "snow", 75: "heavy snow", 77: "snow grains",
       80: "rain showers", 81: "rain showers", 82: "violent rain showers", 85: "snow showers", 86: "snow showers",
       95: "thunderstorms", 96: "thunderstorms with hail", 99: "thunderstorms with hail"}


def _osa(script: str, timeout: int = 20) -> str:
    try:
        proc = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise ToolError("the app did not answer in time (it may be waiting for a permission prompt)")
    if proc.returncode != 0:
        raise ToolError((proc.stderr or "AppleScript failed").strip())
    return proc.stdout.strip()


def _remembered(key: str):
    mem = Memory(load_settings().db_path)
    try:
        return mem.recall(key)
    finally:
        mem.close()


# ---- weather -------------------------------------------------------------
@tool(name="weather", tier="allow", needs_network=True, tags=["assistant"], params={
    "type": "object",
    "properties": {"city": {"type": "string", "description": "City name. Omit to use the user's remembered city."}}})
def weather(city: str = None):
    """Current weather and today's high/low for a city (Open-Meteo, no key)."""
    city = (city or _remembered("city") or "").strip()
    if not city:
        raise ToolError("I don't know your city yet. Say: remember my city is Austin")
    geo = json.loads(_get("https://geocoding-api.open-meteo.com/v1/search?" +
                          urllib.parse.urlencode({"name": city, "count": 1})).decode())
    if not geo.get("results"):
        raise ToolError("I couldn't find a place called %s" % city)
    place = geo["results"][0]
    country = place.get("country_code", "")
    fahrenheit = country in ("US", "LR", "MM", "BS", "BZ", "KY", "PW")
    data = json.loads(_get("https://api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode({
        "latitude": place["latitude"], "longitude": place["longitude"], "timezone": "auto",
        "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m",
        "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max",
        "temperature_unit": "fahrenheit" if fahrenheit else "celsius", "forecast_days": 1})).decode())
    cur, day = data["current"], data["daily"]
    return {
        "place": "%s, %s" % (place["name"], place.get("admin1") or country),
        "summary": "In %s it is %d %s and %s. Today's high is %d and the low is %d, with a %d percent chance of rain." % (
            place["name"], round(cur["temperature_2m"]), "degrees", WMO.get(cur["weather_code"], "unsettled"),
            round(day["temperature_2m_max"][0]), round(day["temperature_2m_min"][0]),
            day["precipitation_probability_max"][0] or 0),
        "unit": "F" if fahrenheit else "C",
    }


# ---- news ------------------------------------------------------------------
@tool(name="news_headlines", tier="allow", needs_network=True, tags=["assistant"], params={
    "type": "object", "properties": {"count": {"type": "integer", "description": "How many, default 5."}}})
def news_headlines(count: int = 5):
    """Top world news headlines (BBC RSS)."""
    root = ET.fromstring(_get("https://feeds.bbci.co.uk/news/rss.xml"))
    titles = [i.findtext("title") for i in root.iter("item") if i.findtext("title")]
    return titles[:max(1, min(int(count or 5), 10))] or "no headlines available"


# ---- calculator (safe: arithmetic only, never eval) ------------------------
_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.Pow: operator.pow, ast.Mod: operator.mod, ast.FloorDiv: operator.floordiv,
        ast.USub: operator.neg, ast.UAdd: operator.pos}
_FUNCS = {"sqrt": math.sqrt, "abs": abs, "round": round, "sin": math.sin, "cos": math.cos, "tan": math.tan,
          "log": math.log10, "ln": math.log}


def _eval(node):
    if isinstance(node, ast.Expression):
        return _eval(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        left, right = _eval(node.left), _eval(node.right)
        if isinstance(node.op, ast.Pow):
            # bound the SIZE of the result, not just the exponent: (9**999)**999 would hang the process
            if abs(right) > 1000 or (isinstance(left, int) and isinstance(right, int)
                                     and right > 0 and abs(left).bit_length() * right > 4096):
                raise ToolError("that number is too large")
        return _OPS[type(node.op)](left, right)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_eval(node.operand))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _FUNCS and not node.keywords:
        return _FUNCS[node.func.id](*[_eval(a) for a in node.args])
    if isinstance(node, ast.Name) and node.id in ("pi", "e"):
        return math.pi if node.id == "pi" else math.e
    raise ToolError("I can only do arithmetic")


def words_to_expression(text: str) -> str:
    t = " " + text.lower().replace(",", "") + " "
    t = re.sub(r"(\d+(?:\.\d+)?)\s*%\s*of\s*(\d+(?:\.\d+)?)", r"(\1/100*\2)", t)
    t = re.sub(r"(\d+(?:\.\d+)?)\s*percent of\s*(\d+(?:\.\d+)?)", r"(\1/100*\2)", t)
    for a, b in ((" plus ", "+"), (" minus ", "-"), (" times ", "*"), (" multiplied by ", "*"), (" x ", "*"),
                 (" divided by ", "/"), (" over ", "/"), (" to the power of ", "**"), (" squared", "**2"),
                 (" cubed", "**3"), (" mod ", "%"), ("square root of ", " sqrt "), (" the ", " ")):
        t = t.replace(a, b)
    t = re.sub(r"sqrt\s*(\d+(?:\.\d+)?)", r"sqrt(\1)", t)
    return t.strip()


@tool(name="calculate", tier="allow", tags=["assistant"], params={
    "type": "object", "properties": {"expression": {"type": "string",
     "description": "Arithmetic, e.g. '15% of 240', '12 * (3 + 4)', 'sqrt(144)'."}}, "required": ["expression"]})
def calculate(expression: str):
    """Evaluate an arithmetic expression exactly. Use this instead of doing maths yourself."""
    expr = words_to_expression(expression)
    if not re.fullmatch(r"[\d\s+\-*/().%a-z]*", expr) or not expr:
        raise ToolError("that does not look like arithmetic: %r" % expression)
    try:
        value = _eval(ast.parse(expr, mode="eval"))
    except ToolError:
        raise
    except (SyntaxError, ZeroDivisionError, ValueError, OverflowError, TypeError, MemoryError, RecursionError) as exc:
        raise ToolError("could not calculate %r (%s)" % (expression, exc))
    if isinstance(value, complex) or (isinstance(value, float) and (math.isnan(value) or math.isinf(value))):
        raise ToolError("that is not a real number")
    if isinstance(value, float) and value == int(value) and abs(value) < 1e15:
        value = int(value)
    elif isinstance(value, float):
        value = round(value, 6)
    return str(value)


# ---- volume & music ------------------------------------------------------------
@tool(name="set_volume", tier="allow", tags=["assistant"], params={
    "type": "object", "properties": {
        "level": {"type": "integer", "description": "0-100 to set an exact level."},
        "change": {"type": "integer", "description": "Relative change, e.g. 10 or -10."},
        "mute": {"type": "boolean"}}})
def set_volume(level: int = None, change: int = None, mute: bool = None):
    """Set, raise or lower the Mac's output volume, or mute/unmute."""
    if mute is not None:
        _osa("set volume output muted %s" % ("true" if mute else "false"))
        return "muted" if mute else "unmuted"
    current = int(_osa("output volume of (get volume settings)") or 0)
    target = level if level is not None else current + (change or 0)
    target = max(0, min(100, int(target)))
    _osa("set volume output volume %d" % target)
    return "volume is %d percent" % target


@tool(name="music_control", tier="allow", tags=["assistant"], params={
    "type": "object", "properties": {"action": {"type": "string", "enum": ["play", "pause", "next", "previous", "now_playing"]}},
    "required": ["action"]})
def music_control(action: str):
    """Control Apple Music (or Spotify if that is the one running)."""
    running = _osa('tell application "System Events" to (name of processes) contains "Spotify"') == "true"
    app = "Spotify" if running else "Music"
    verbs = {"play": "play", "pause": "pause", "next": "next track", "previous": "previous track"}
    if action in verbs:
        _osa('tell application "%s" to %s' % (app, verbs[action]))
        return "%s: %s" % (app, action)
    if action == "now_playing":
        return _osa('tell application "%s" to (name of current track) & " by " & (artist of current track)' % app)
    raise ToolError("unknown music action %r" % action)


# ---- calendar & reminders (macOS will ask permission the first time) ----------------
@tool(name="calendar_today", tier="allow", tags=["assistant"], params={"type": "object", "properties": {}})
def calendar_today():
    """List today's events from the Calendar app."""
    script = '''set out to ""
set d0 to current date
set time of d0 to 0
set d1 to d0 + 1 * days
tell application "Calendar"
  repeat with c in calendars
    repeat with e in (every event of c whose start date >= d0 and start date < d1)
      set out to out & (time string of (start date of e)) & " " & (summary of e) & linefeed
    end repeat
  end repeat
end tell
return out'''
    return _osa(script, timeout=45) or "nothing on the calendar today"


@tool(name="add_reminder", tier="allow", tags=["assistant"], params={
    "type": "object", "properties": {"title": {"type": "string"}}, "required": ["title"]})
def add_reminder(title: str):
    """Add an item to the Reminders app."""
    safe = title.replace("\\", "\\\\").replace('"', '\\"')
    _osa('tell application "Reminders" to make new reminder with properties {name:"%s"}' % safe, timeout=45)
    return "added reminder: %s" % title
