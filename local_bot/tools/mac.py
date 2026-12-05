"""Mac control: open apps and URLs, notifications, speech, clipboard, screenshots,
AppleScript. Everything shells out to tools that ship with macOS."""
from __future__ import annotations

import shutil
import subprocess
import time
from pathlib import Path

from ..errors import ToolError
from ..registry import tool

WORKSPACE = Path.home() / "LOCAL_BOT" / "workspace"


def _run(argv, timeout=30, stdin=None):
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, input=stdin)
    except FileNotFoundError:
        raise ToolError("%s is not available on this machine" % argv[0])
    except subprocess.TimeoutExpired:
        raise ToolError("%s timed out after %ss" % (argv[0], timeout))
    return proc


@tool(name="open_app", tier="allow", tags=["mac"], params={
    "type": "object",
    "properties": {"name": {"type": "string", "description": "Application name, e.g. 'Safari' or 'Notes'."}},
    "required": ["name"]})
def open_app(name: str):
    """Launch (or focus) a macOS application by name."""
    if not name or name.startswith("-"):
        raise ToolError("give an application name, e.g. 'Safari'")
    proc = _run(["open", "-a", name])
    if proc.returncode != 0:
        raise ToolError("could not open %r: %s" % (name, (proc.stderr or "").strip()))
    return "opened %s" % name


@tool(name="open_url", tier="allow", tags=["mac"], params={
    "type": "object",
    "properties": {"url": {"type": "string", "description": "An http(s) URL to open in the default browser."}},
    "required": ["url"]})
def open_url(url: str):
    """Open a web page in the user's default browser."""
    if not (url or "").lower().startswith(("http://", "https://")):
        raise ToolError("only http:// and https:// URLs can be opened")
    proc = _run(["open", url])
    if proc.returncode != 0:
        raise ToolError("could not open %s: %s" % (url, (proc.stderr or "").strip()))
    return "opened %s" % url


@tool(name="notify", tier="allow", tags=["mac"], params={
    "type": "object",
    "properties": {"title": {"type": "string"}, "message": {"type": "string"}},
    "required": ["title", "message"]})
def notify(title: str, message: str):
    """Show a macOS notification banner."""
    script = ["on run argv", "display notification (item 2 of argv) with title (item 1 of argv)", "end run"]
    argv = ["osascript"] + [part for line in script for part in ("-e", line)] + [str(title), str(message)]
    proc = _run(argv)
    if proc.returncode != 0:
        raise ToolError("notification failed: %s" % (proc.stderr or "").strip())
    return "notified"


@tool(name="speak", tier="allow", tags=["mac"], params={
    "type": "object",
    "properties": {"text": {"type": "string"},
                   "voice": {"type": "string", "description": "macOS voice name, e.g. Daniel."}},
    "required": ["text"]})
def speak(text: str, voice: str = None):
    """Say something out loud through the speakers."""
    from ..voice import say
    say(text, voice=voice, wait=True)
    return "spoke %d characters" % len(text)


@tool(name="applescript", tier="approve", tags=["mac"], params={
    "type": "object",
    "properties": {"script": {"type": "string", "description": "AppleScript source to run."}},
    "required": ["script"]})
def applescript(script: str, timeout: int = 60):
    """Run AppleScript to control any scriptable Mac app (Mail, Calendar, Finder,
    Messages, Music...). Returns what the script returns."""
    proc = _run(["osascript", "-e", script], timeout=timeout)
    if proc.returncode != 0:
        raise ToolError("AppleScript failed: %s" % (proc.stderr or "").strip())
    return (proc.stdout or "").strip() or "ok (no output)"


@tool(name="clipboard_get", tier="allow", tags=["mac"], params={"type": "object", "properties": {}})
def clipboard_get():
    """Return the current clipboard text."""
    return _run(["pbpaste"]).stdout


@tool(name="clipboard_set", tier="allow", tags=["mac"], params={
    "type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]})
def clipboard_set(text: str):
    """Replace the clipboard contents."""
    proc = _run(["pbcopy"], stdin=text)
    if proc.returncode != 0:
        raise ToolError("pbcopy failed")
    return "clipboard set (%d characters)" % len(text)


@tool(name="screenshot", tier="allow", tags=["mac"], params={
    "type": "object",
    "properties": {"path": {"type": "string", "description": "Where to save the PNG. Defaults to ~/LOCAL_BOT/workspace."}}})
def screenshot(path: str = None):
    """Capture the whole screen to a PNG file and return its path."""
    target = Path(path).expanduser() if path else WORKSPACE / ("screenshot-%d.png" % int(time.time()))
    target.parent.mkdir(parents=True, exist_ok=True)
    proc = _run(["screencapture", "-x", str(target)])
    if proc.returncode != 0 or not target.exists():
        raise ToolError("screenshot failed (grant Screen Recording permission to your terminal/Python): %s"
                        % (proc.stderr or "").strip())
    return str(target)


@tool(name="system_info", tier="allow", tags=["mac"], params={"type": "object", "properties": {}})
def system_info():
    """Current time, battery, disk space and uptime of this Mac."""
    info = {"time": time.strftime("%A %d %B %Y, %H:%M:%S %Z")}
    batt = _run(["pmset", "-g", "batt"]).stdout.strip().splitlines()
    info["battery"] = batt[-1].strip() if batt else "unknown"
    usage = shutil.disk_usage("/")
    info["disk_free_gb"] = round(usage.free / 1e9, 1)
    info["disk_total_gb"] = round(usage.total / 1e9, 1)
    info["uptime"] = _run(["uptime"]).stdout.strip()
    return info
