"""Wiring: build a ready-to-use Agent from settings."""
from __future__ import annotations

import platform
import shutil
from pathlib import Path

from .audit import AuditLog
from .brain import Router
from .config import load_settings
from .loop import Agent
from .memory import Memory
from .policy import Policy
from .registry import registry
from .tools import load_optional


def environment_summary(settings) -> str:
    lines = [
        "- host: %s %s (%s)" % (platform.system(), platform.mac_ver()[0] or platform.release(),
                                platform.machine()),
        "- python: %s" % platform.python_version(),
        "- home: %s" % Path.home(),
        "- projects root: %s" % settings.path("paths.projects_root"),
        "- repo: %s" % settings.root,
    ]
    for binary in ("git", "gh", "ollama", "brew", "osascript"):
        found = shutil.which(binary)
        lines.append("- %s: %s" % (binary, found or "NOT INSTALLED"))
    return "\n".join(lines)


def build_agent(offline: bool = False, provider: str = None, root=None,
                max_steps: int = None, on_event=None, mode: str = None, persona: str = ""):
    settings = load_settings(root)
    load_optional()
    audit = AuditLog(settings.audit_path)
    memory = Memory(settings.db_path)
    policy = Policy.from_file(settings.root / "config" / "policy.yaml",
                              write_roots=[settings.root, settings.path("paths.projects_root")])
    if mode:
        policy.mode = mode
    router = Router.from_settings(settings, audit=audit, offline=offline, only=provider)
    agent = Agent(
        router=router, registry=registry, policy=policy, memory=memory, audit=audit,
        max_steps=max_steps or settings.get("agent.max_steps", 25),
        environment=environment_summary(settings), on_event=on_event,
    )
    agent.persona = persona
    return agent, settings
