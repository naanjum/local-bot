"""Configuration and secret loading.

Secrets live in ~/.local_bot/.env (chmod 600) and NEVER in the repo.
Settings live in <repo>/config/settings.yaml, policy in <repo>/config/policy.yaml.
"""
from __future__ import annotations

import os
from pathlib import Path

from .errors import ConfigError

try:
    import yaml
except ImportError:  # pragma: no cover - yaml is a hard requirement
    yaml = None

REPO_ROOT = Path(__file__).resolve().parent.parent
HOME_DIR = Path.home() / ".local_bot"
ENV_FILE = HOME_DIR / ".env"

DEFAULTS = {
    "brain": {
        # Tried in order. First one that is configured AND reachable wins.
        "chain": ["anthropic", "openai", "ollama"],
        "anthropic": {"model": "claude-opus-5-5", "max_tokens": 8192},
        "openai": {"model": "gpt-5.6", "max_tokens": 8192},
        "ollama": {
            "host": "http://localhost:11434",
            "model": "qwen2.5:14b",
            "max_tokens": 4096,
        },
        "temperature": 0.2,
    },
    "agent": {
        "max_steps": 25,
        "workspace": "~/LOCAL_BOT/workspace",
    },
    "jarvis": {
        "name": "JARVIS",
        "voice": "auto",            # best installed English voice; or a name such as Samantha / Daniel
        "rate": 175,
        "speak": True,              # speak replies out loud through the Mac speakers
        "wake_required": True,      # voice input must start with "Jarvis" (typed input never does)
        "wake_window": 25,          # seconds after a wake in which follow-ups need no wake word
        "host": "127.0.0.1",        # loopback only: never expose this to the network
        "port": 7777,
        "keep_awake": True,         # run `caffeinate -i` so idle sleep does not suspend the daemon
        "open_gui_on_start": True,
        "persona": False,           # style prompt hurts small local models' tool use; fine for cloud
        "speak_scheduled": False,   # scheduled runs notify; they only speak if this is true
    },
    "paths": {
        "db": "data/local_bot.db",
        "audit": "logs/audit.jsonl",
        "projects_root": "~/Projects",
    },
}


def _deep_merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for key, value in (over or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def load_env(env_file: Path = None) -> dict:
    """Parse KEY=VALUE lines from the env file into os.environ (without clobbering
    variables already set in the real environment). Returns the parsed pairs."""
    path = Path(env_file) if env_file else ENV_FILE
    pairs = {}
    if not path.exists():
        return pairs
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        pairs[key] = value
        os.environ.setdefault(key, value)
    return pairs


def _read_yaml(path: Path) -> dict:
    if not path.exists():
        return {}
    if yaml is None:
        raise ConfigError("pyyaml is required to read %s (pip install pyyaml)" % path)
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ConfigError("%s must contain a YAML mapping, got %s" % (path, type(data).__name__))
    return data


class Settings:
    """Resolved settings plus path helpers anchored at the repo root."""

    def __init__(self, data: dict, root: Path = None):
        self.data = data
        self.root = Path(root) if root else REPO_ROOT

    def get(self, dotted: str, default=None):
        node = self.data
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def path(self, dotted: str, default=None) -> Path:
        """Resolve a configured path: ~ expands, relative paths anchor at repo root."""
        override = os.environ.get(self.ENV_OVERRIDES.get(dotted, ""), "")
        raw = override or self.get(dotted, default)
        if raw is None:
            raise ConfigError("no path configured at %r" % dotted)
        expanded = Path(str(raw)).expanduser()
        return expanded if expanded.is_absolute() else (self.root / expanded)

    # Env overrides let you move state off the repo (another disk, a RAM disk,
    # or a local path when the repo lives on a synced/network filesystem that
    # cannot support SQLite locking).
    ENV_OVERRIDES = {"paths.db": "LOCAL_BOT_DB", "paths.audit": "LOCAL_BOT_AUDIT"}

    @property
    def db_path(self) -> Path:
        return self.path("paths.db")

    @property
    def audit_path(self) -> Path:
        return self.path("paths.audit")


def load_settings(root: Path = None, env_file: Path = None) -> Settings:
    root = Path(root) if root else REPO_ROOT
    load_env(env_file)
    merged = _deep_merge(DEFAULTS, _read_yaml(root / "config" / "settings.yaml"))
    return Settings(merged, root)
