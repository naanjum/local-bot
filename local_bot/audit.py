"""Append-only audit log. Every tool call is recorded BEFORE it executes, so a
crash mid-action still leaves a trace of what was attempted."""
from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path

REDACT_HINTS = ("key", "token", "secret", "password", "passwd", "credential", "authorization")


def _redact(value, depth: int = 0):
    """Replace anything that looks like a secret with a placeholder."""
    if depth > 6:
        return "<deep>"
    if isinstance(value, dict):
        out = {}
        for key, inner in value.items():
            if any(hint in str(key).lower() for hint in REDACT_HINTS):
                out[key] = "<redacted>"
            else:
                out[key] = _redact(inner, depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [_redact(item, depth + 1) for item in value]
    if isinstance(value, str) and len(value) > 4000:
        return value[:4000] + "...<truncated %d chars>" % (len(value) - 4000)
    return value


class AuditLog:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def write(self, event: str, **fields) -> dict:
        record = {
            "id": uuid.uuid4().hex[:12],
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime()),
            "event": event,
            "pid": os.getpid(),
        }
        record.update(_redact(fields))
        line = json.dumps(record, default=str, ensure_ascii=False)
        with open(self.path, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
        return record

    def tail(self, limit: int = 20) -> list:
        if not self.path.exists():
            return []
        lines = self.path.read_text(encoding="utf-8").splitlines()
        out = []
        for line in lines[-limit:]:
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
        return out
