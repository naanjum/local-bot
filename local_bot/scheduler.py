"""Scheduled tasks: "every 30 minutes", "daily at 08:00", "in 10 minutes".

The pure date maths lives here so it is unit-testable; persistence is in
memory.py and execution is in the daemon (server.py)."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from .errors import ToolError


def _utc_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def next_daily(hhmm: str, after: datetime = None) -> datetime:
    """Next local wall-clock occurrence of HH:MM strictly after `after`."""
    match = re.fullmatch(r"(\d{1,2}):(\d{2})", (hhmm or "").strip())
    if not match or int(match.group(1)) > 23 or int(match.group(2)) > 59:
        raise ToolError("daily_at must look like 08:30 (24-hour), got %r" % hhmm)
    after = (after or datetime.now().astimezone()).astimezone()
    candidate = after.replace(hour=int(match.group(1)), minute=int(match.group(2)),
                              second=0, microsecond=0)
    if candidate <= after:
        candidate += timedelta(days=1)
    return candidate


def plan(in_minutes: int = None, every_minutes: int = None, daily_at: str = None,
         at: str = None, now: datetime = None):
    """Validate exactly one schedule form. Returns (kind, spec, next_run_utc_iso)."""
    now = (now or datetime.now().astimezone()).astimezone()
    given = [name for name, value in (("in_minutes", in_minutes), ("every_minutes", every_minutes),
                                      ("daily_at", daily_at), ("at", at)) if value not in (None, "")]
    if len(given) != 1:
        raise ToolError("give exactly one of in_minutes, every_minutes, daily_at, at (got %s)"
                        % (", ".join(given) or "none"))
    if in_minutes is not None:
        minutes = int(in_minutes)
        if minutes < 1:
            raise ToolError("in_minutes must be at least 1")
        return "once", "", _utc_iso(now + timedelta(minutes=minutes))
    if every_minutes is not None:
        minutes = int(every_minutes)
        if minutes < 1:
            raise ToolError("every_minutes must be at least 1")
        return "every", str(minutes), _utc_iso(now + timedelta(minutes=minutes))
    if daily_at:
        return "daily", daily_at.strip(), _utc_iso(next_daily(daily_at, now))
    try:
        when = datetime.strptime(at.strip(), "%Y-%m-%d %H:%M").astimezone()
    except ValueError:
        raise ToolError("at must look like '2026-12-01 08:30' (local time), got %r" % at)
    if when <= now:
        raise ToolError("that time is in the past: %s" % at)
    return "once", "", _utc_iso(when)


def following(kind: str, spec: str, now: datetime = None):
    """UTC ISO of the next run after a task fires, or None for one-shots."""
    now = (now or datetime.now().astimezone()).astimezone()
    if kind == "every":
        return _utc_iso(now + timedelta(minutes=max(1, int(spec))))
    if kind == "daily":
        return _utc_iso(next_daily(spec, now))
    return None
