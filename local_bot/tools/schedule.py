"""Let the agent schedule its own future work. The always-on daemon runs due tasks."""
from __future__ import annotations

from ..config import load_settings
from ..errors import ToolError
from ..memory import Memory
from ..registry import tool
from .. import scheduler


def _memory() -> Memory:
    return Memory(load_settings().db_path)


@tool(name="schedule_task", tier="allow", tags=["schedule"], params={
    "type": "object",
    "properties": {
        "goal": {"type": "string", "description": "The instruction to carry out later, written as a complete imperative command, e.g. 'Write the word hello into ~/notes.txt' (not 'writes hello')."},
        "in_minutes": {"type": "integer", "description": "Run once, this many minutes from now."},
        "every_minutes": {"type": "integer", "description": "Repeat at this interval."},
        "daily_at": {"type": "string", "description": "Repeat every day at HH:MM (24h, local)."},
        "at": {"type": "string", "description": "Run once at 'YYYY-MM-DD HH:MM' (local)."},
    },
    "required": ["goal"]})
def schedule_task(goal: str, in_minutes: int = None, every_minutes: int = None,
                  daily_at: str = None, at: str = None):
    """Schedule a goal to run later or repeatedly. Give exactly ONE of
    in_minutes, every_minutes, daily_at, at. Runs go through the same policy as live commands."""
    if not (goal or "").strip():
        raise ToolError("a goal is required")
    kind, spec, next_run = scheduler.plan(in_minutes, every_minutes, daily_at, at)
    mem = _memory()
    try:
        task_id = mem.add_task(goal.strip(), kind, spec, next_run)
    finally:
        mem.close()
    return {"task_id": task_id, "kind": kind, "spec": spec, "next_run_utc": next_run}


@tool(name="list_tasks", tier="allow", tags=["schedule"], params={"type": "object", "properties": {}})
def list_tasks():
    """List active scheduled tasks."""
    mem = _memory()
    try:
        rows = [dict(r) for r in mem.list_tasks()]
    finally:
        mem.close()
    return rows or "no scheduled tasks"


@tool(name="cancel_task", tier="allow", tags=["schedule"], params={
    "type": "object", "properties": {"task_id": {"type": "integer"}}, "required": ["task_id"]})
def cancel_task(task_id: int):
    """Cancel a scheduled task by id."""
    mem = _memory()
    try:
        done = mem.cancel_task(int(task_id))
    finally:
        mem.close()
    if not done:
        raise ToolError("no active task #%s" % task_id)
    return "cancelled task #%s" % task_id
