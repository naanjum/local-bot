"""Tiered risk policy.

Every tool declares a default risk tier at registration. config/policy.yaml can
override any tool, and a set of always-on guards catch dangerous shell commands
and writes outside the allowed roots regardless of what the model asks for.

Decisions:
  ALLOW   - run it now
  APPROVE - queue it; a human runs `local_bot approve <id>`
  DENY    - refuse; tell the model why so it can find another route
"""
from __future__ import annotations

import fnmatch
import re
from pathlib import Path

ALLOW = "allow"
APPROVE = "approve"
DENY = "deny"

TIER_ORDER = {ALLOW: 0, APPROVE: 1, DENY: 2}

# Shell patterns that must never run unattended, whatever the policy file says.
# Each entry: (compiled regex, decision, human-readable reason)
SHELL_GUARDS = [
    (re.compile(r"\brm\s+(-[a-zA-Z]*\s+)*-?[a-zA-Z]*[rf]", re.I), APPROVE, "recursive/forced delete"),
    (re.compile(r"\bsudo\b"), DENY, "sudo is never run by the agent"),
    (re.compile(r"\bdiskutil\b|\bmkfs|\bfdisk\b|\bdd\s+if="), DENY, "disk-level operation"),
    (re.compile(r":\(\)\s*\{.*\}\s*;?\s*:"), DENY, "fork bomb pattern"),
    (re.compile(r"\bchmod\s+-R\s+777\b"), DENY, "world-writable recursive chmod"),
    (re.compile(r"\bgit\s+push\b.*--force|\bgit\s+push\b.*\s-f\b"), APPROVE, "force push"),
    (re.compile(r"\bgit\s+reset\s+--hard\b"), APPROVE, "destructive git reset"),
    (re.compile(r"\bcurl\b.*\|\s*(ba)?sh|\bwget\b.*\|\s*(ba)?sh"), DENY, "piping a download into a shell"),
    (re.compile(r"\blaunchctl\s+(load|unload|bootstrap|bootout)\b"), APPROVE, "changes background services"),
    (re.compile(r"\bdefaults\s+write\b"), APPROVE, "changes system preferences"),
    (re.compile(r"\bkillall\b|\bshutdown\b|\breboot\b"), APPROVE, "stops processes or the machine"),
    (re.compile(r"\bpip\s+install\b|\bbrew\s+(install|uninstall)\b|\bnpm\s+i(nstall)?\b"), APPROVE,
     "installs a dependency"),
]

# Paths the agent must never touch, even if a granted root contains them.
PROTECTED_GLOBS = [
    "~/.ssh/*", "~/.ssh", "~/.aws/*", "~/.gnupg/*", "~/Library/Keychains/*",
    "~/.local_bot/*", "~/LOCAL_BOT/local_bot/*", "~/LOCAL_BOT/config/*", "~/LOCAL_BOT/bin/*", "~/LOCAL_BOT/data/*",
    "~/Library/LaunchAgents/*", "/etc/*", "/System/*", "/Library/LaunchDaemons/*",
    "*/id_rsa*", "*/.env", "*/credentials.json", "*/token.json",
]


class Decision:
    def __init__(self, verdict: str, reason: str = "", source: str = ""):
        self.verdict = verdict
        self.reason = reason
        self.source = source

    @property
    def allowed(self) -> bool:
        return self.verdict == ALLOW

    def __repr__(self):
        return "Decision(%s, %r, from=%s)" % (self.verdict, self.reason, self.source)


def _expand(pattern: str) -> str:
    return str(Path(pattern).expanduser()) if pattern.startswith("~") else pattern


def is_protected_path(candidate) -> bool:
    """True if a path matches a protected glob. Compared on the resolved path so
    that symlinks and ../ cannot sneak past."""
    try:
        resolved = str(Path(candidate).expanduser().resolve())
    except (OSError, RuntimeError):
        resolved = str(candidate)
    for glob in PROTECTED_GLOBS:
        if fnmatch.fnmatch(resolved, _expand(glob)):
            return True
    return False


class Policy:
    def __init__(self, rules: dict = None, write_roots=None, mode: str = "tiered"):
        """rules: {tool_name: 'allow'|'approve'|'deny'}
        write_roots: paths the agent may modify without approval
        mode: 'tiered' (default), 'auto' (everything allowed), 'paranoid' (everything queued)"""
        self.rules = dict(rules or {})
        self.mode = mode
        roots = write_roots or ["~/LOCAL_BOT", "~/Projects"]
        self.write_roots = [Path(str(p)).expanduser().resolve() for p in roots]

    @classmethod
    def from_file(cls, path, write_roots=None):
        import yaml
        path = Path(path)
        if not path.exists():
            return cls(write_roots=write_roots)
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return cls(
            rules=data.get("tools") or {},
            write_roots=data.get("write_roots") or write_roots,
            mode=data.get("mode", "tiered"),
        )

    def path_allowed(self, candidate) -> bool:
        """True if a write to this path stays inside an allowed root."""
        if is_protected_path(candidate):
            return False
        try:
            target = Path(candidate).expanduser().resolve()
        except (OSError, RuntimeError):
            return False
        for root in self.write_roots:
            try:
                target.relative_to(root)
                return True
            except ValueError:
                continue
        return False

    def check_shell(self, command: str) -> Decision:
        """Evaluate EVERY guard and return the strictest match. First-match-wins
        would let `sudo rm -rf /` through as merely 'approve', because the rm
        pattern is listed before the sudo pattern."""
        matches = [
            Decision(verdict, reason, source="shell_guard")
            for pattern, verdict, reason in SHELL_GUARDS
            if pattern.search(command or "")
        ]
        if not matches:
            return Decision(ALLOW, source="shell_guard")
        strictest = max(matches, key=lambda d: TIER_ORDER[d.verdict])
        same_tier = [m.reason for m in matches if m.verdict == strictest.verdict]
        return Decision(strictest.verdict, "; ".join(same_tier), source="shell_guard")

    def decide(self, tool_name: str, arguments: dict, default_tier: str = APPROVE) -> Decision:
        """Resolve the strictest applicable verdict."""
        if self.mode == "paranoid":
            return Decision(APPROVE, "paranoid mode: every action is reviewed", "mode")
        candidates = []

        configured = self.rules.get(tool_name)
        if configured in TIER_ORDER:
            candidates.append(Decision(configured, "policy.yaml rule for %s" % tool_name, "policy.yaml"))
        elif self.mode == "auto":
            candidates.append(Decision(ALLOW, "auto mode", "mode"))
        else:
            candidates.append(Decision(default_tier, "default tier for %s" % tool_name, "tool_default"))

        # Guards apply on top of the configured tier and can only make it stricter.
        command = (arguments or {}).get("command")
        if isinstance(command, str):
            candidates.append(self.check_shell(command))

        for key in ("path", "target", "destination", "file", "directory"):
            value = (arguments or {}).get(key)
            if isinstance(value, str) and value:
                if is_protected_path(value):
                    candidates.append(Decision(DENY, "%s is a protected location" % value, "protected_path"))
                elif not self.path_allowed(value):
                    candidates.append(
                        Decision(APPROVE, "%s is outside the allowed write roots" % value, "write_root"))

        return max(candidates, key=lambda d: TIER_ORDER[d.verdict])
