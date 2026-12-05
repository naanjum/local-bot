"""Keep JARVIS alive: a macOS LaunchAgent that starts it at login and restarts it
if it ever dies (KeepAlive). `local_bot start` installs it; `local_bot stop` removes it."""
from __future__ import annotations

import json
import os
import plistlib
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from .config import REPO_ROOT, load_settings

LABEL = "com.localbot.jarvis"
PLIST = Path.home() / "Library" / "LaunchAgents" / (LABEL + ".plist")


def _domain() -> str:
    return "gui/%d" % os.getuid()


def _launchctl(*args, check=False):
    return subprocess.run(["launchctl", *args], capture_output=True, text=True, check=check)


def python_path() -> str:
    venv = REPO_ROOT / ".venv" / "bin" / "python"
    return str(venv if venv.exists() else sys.executable)


def build_plist(logs_dir: Path = None) -> dict:
    logs = Path(logs_dir) if logs_dir else REPO_ROOT / "logs"
    return {
        "Label": LABEL,
        "ProgramArguments": [python_path(), "-m", "local_bot", "serve"],
        "WorkingDirectory": str(REPO_ROOT),
        "RunAtLoad": True,                 # start at login
        "KeepAlive": {"SuccessfulExit": False},   # restart after a crash/kill; a clean exit stays stopped
        "ThrottleInterval": 10,            # but not faster than every 10 s
        "ProcessType": "Interactive",      # never throttled as a background job
        "StandardOutPath": str(logs / "jarvis.out.log"),
        "StandardErrorPath": str(logs / "jarvis.err.log"),
        "EnvironmentVariables": {
            "PATH": ":".join([str(Path.home() / ".local/bin"), "/opt/homebrew/bin", "/usr/local/bin",
                              "/usr/bin", "/bin", "/usr/sbin", "/sbin"]),
            "HOME": str(Path.home()),
            "PYTHONUNBUFFERED": "1",
            "LOCAL_BOT_QUIET": "",
        },
    }


def install(load: bool = True) -> Path:
    (REPO_ROOT / "logs").mkdir(exist_ok=True)
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    with open(PLIST, "wb") as handle:
        plistlib.dump(build_plist(), handle)
    PLIST.chmod(0o644)
    if load:
        _launchctl("bootout", "%s/%s" % (_domain(), LABEL))      # idempotent: ignore "not loaded"
        for _ in range(30):                                       # bootout is asynchronous
            if not is_loaded():
                break
            time.sleep(0.2)
        result = None
        for _ in range(5):
            result = _launchctl("bootstrap", _domain(), str(PLIST))
            if result.returncode == 0:
                break
            time.sleep(1.0)
        if result.returncode != 0:
            raise RuntimeError("launchctl bootstrap failed: %s" % (result.stderr or result.stdout).strip())
        _launchctl("enable", "%s/%s" % (_domain(), LABEL))
    return PLIST


def uninstall() -> bool:
    """Stop JARVIS and make sure it does not come back at login."""
    was = PLIST.exists() or is_loaded()
    _launchctl("bootout", "%s/%s" % (_domain(), LABEL))
    _launchctl("bootout", "%s/%s" % (_domain(), APP_LABEL))
    if APP_PLIST.exists():
        APP_PLIST.unlink()
    subprocess.run(["osascript", "-e", 'tell application id "com.localbot.jarvis.app" to quit'],
                   capture_output=True, timeout=10)
    if PLIST.exists():
        PLIST.unlink()
    return was


def is_loaded() -> bool:
    return _launchctl("print", "%s/%s" % (_domain(), LABEL)).returncode == 0


def base_url() -> str:
    return "http://127.0.0.1:%d" % int(load_settings().get("jarvis.port", 7777))


def health(timeout: float = 2.0):
    try:
        with urllib.request.urlopen(base_url() + "/api/health", timeout=timeout) as response:
            data = json.loads(response.read().decode())
            return data if data.get("ok") else None
    except Exception:
        return None


def wait_healthy(seconds: float = 25.0):
    deadline = time.time() + seconds
    while time.time() < deadline:
        info = health()
        if info:
            return info
        time.sleep(0.5)
    return None


APP = Path.home() / "Applications" / "JARVIS.app"
APP_LABEL = "com.localbot.jarvis.app"
APP_PLIST = Path.home() / "Library" / "LaunchAgents" / (APP_LABEL + ".plist")


def build_app() -> bool:
    """Compile JARVIS.app from app/ (needs Xcode Command Line Tools)."""
    result = subprocess.run(["bash", str(REPO_ROOT / "bin" / "build_app.sh")], capture_output=True, text=True)
    if result.returncode != 0:
        print((result.stderr or result.stdout).strip()[-600:], file=sys.stderr)
    return result.returncode == 0 and APP.exists()


def install_app_login():
    """Open the app at every login (the daemon has its own LaunchAgent)."""
    data = {"Label": APP_LABEL, "ProgramArguments": ["/usr/bin/open", "-a", str(APP)], "RunAtLoad": True}
    with open(APP_PLIST, "wb") as handle:
        plistlib.dump(data, handle)
    _launchctl("bootout", "%s/%s" % (_domain(), APP_LABEL))
    _launchctl("bootstrap", _domain(), str(APP_PLIST))


def open_gui():
    """Open JARVIS as its own native app (built on first use). Falls back to a
    browser window only if the app cannot be built on this Mac."""
    if not APP.exists():
        print("building the JARVIS app (first time only)...", flush=True)
        build_app()
    if APP.exists():
        subprocess.Popen(["open", "-a", str(APP)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return
    print("could not build the native app; opening in a browser instead", file=sys.stderr)
    url = base_url() + "/"
    chrome = Path("/Applications/Google Chrome.app")
    if chrome.exists():
        subprocess.Popen(["open", "-na", "Google Chrome", "--args", "--app=" + url, "--window-size=1280,820"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        subprocess.Popen(["open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
