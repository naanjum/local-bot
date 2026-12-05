"""SQLite persistence: run history, step-by-step tool calls, the approval queue,
and durable facts the agent may recall in later runs."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .errors import ConfigError

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  goal TEXT NOT NULL,
  started TEXT NOT NULL,
  finished TEXT,
  status TEXT NOT NULL DEFAULT 'running',   -- running | done | failed | stopped
  provider TEXT,
  steps INTEGER DEFAULT 0,
  summary TEXT
);
CREATE TABLE IF NOT EXISTS steps (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id INTEGER NOT NULL REFERENCES runs(id),
  idx INTEGER NOT NULL,
  tool TEXT,
  arguments TEXT,
  decision TEXT,
  result TEXT,
  ok INTEGER,
  ts TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS approvals (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id INTEGER REFERENCES runs(id),
  tool TEXT NOT NULL,
  arguments TEXT NOT NULL,
  reason TEXT,
  status TEXT NOT NULL DEFAULT 'pending',   -- pending | approved | denied | executed | failed
  created TEXT NOT NULL,
  resolved TEXT,
  result TEXT
);
CREATE TABLE IF NOT EXISTS facts (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL,
  source TEXT,
  updated TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tasks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  goal TEXT NOT NULL,
  kind TEXT NOT NULL,                       -- once | every | daily
  spec TEXT NOT NULL,                       -- minutes for 'every', HH:MM for 'daily', '' for 'once'
  next_run TEXT NOT NULL,                   -- UTC ISO timestamp
  last_run TEXT,
  last_status TEXT,
  enabled INTEGER NOT NULL DEFAULT 1,
  created TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_steps_run ON steps(run_id);
CREATE INDEX IF NOT EXISTS idx_approvals_status ON approvals(status);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Memory:
    def __init__(self, db_path):
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.con = sqlite3.connect(str(self.path), timeout=30)
            self.con.row_factory = sqlite3.Row
            self.con.executescript(SCHEMA)
            self.con.commit()
        except sqlite3.Error as exc:
            raise ConfigError(
                "could not open the database at %s (%s).\n"
                "SQLite needs a filesystem that supports locking. If this path is on "
                "iCloud/Dropbox/a network or virtual mount, point it elsewhere:\n"
                "  export LOCAL_BOT_DB=\"$HOME/.local_bot/local_bot.db\"" % (self.path, exc)
            ) from exc

    def close(self):
        self.con.close()

    # ---- runs ----------------------------------------------------------
    def start_run(self, goal: str, provider: str = None) -> int:
        cur = self.con.execute(
            "INSERT INTO runs (goal, started, provider) VALUES (?,?,?)", (goal, now(), provider))
        self.con.commit()
        return cur.lastrowid

    def finish_run(self, run_id: int, status: str, summary: str = None, steps: int = None):
        self.con.execute(
            "UPDATE runs SET finished=?, status=?, summary=?, steps=COALESCE(?, steps) WHERE id=?",
            (now(), status, summary, steps, run_id))
        self.con.commit()

    def recent_runs(self, limit: int = 10) -> list:
        return self.con.execute(
            "SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()

    # ---- steps ---------------------------------------------------------
    def add_step(self, run_id: int, idx: int, tool: str, arguments: dict,
                 decision: str, result: str, ok: bool):
        self.con.execute(
            "INSERT INTO steps (run_id, idx, tool, arguments, decision, result, ok, ts)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (run_id, idx, tool, json.dumps(arguments, default=str), decision,
             (result or "")[:20000], int(bool(ok)), now()))
        self.con.execute("UPDATE runs SET steps=? WHERE id=?", (idx, run_id))
        self.con.commit()

    def steps_for(self, run_id: int) -> list:
        return self.con.execute(
            "SELECT * FROM steps WHERE run_id=? ORDER BY idx", (run_id,)).fetchall()

    # ---- approvals -----------------------------------------------------
    def queue_approval(self, tool: str, arguments: dict, reason: str, run_id: int = None) -> int:
        cur = self.con.execute(
            "INSERT INTO approvals (run_id, tool, arguments, reason, created) VALUES (?,?,?,?,?)",
            (run_id, tool, json.dumps(arguments, default=str), reason, now()))
        self.con.commit()
        return cur.lastrowid

    def pending_approvals(self) -> list:
        return self.con.execute(
            "SELECT * FROM approvals WHERE status='pending' ORDER BY id").fetchall()

    def get_approval(self, approval_id: int):
        return self.con.execute("SELECT * FROM approvals WHERE id=?", (approval_id,)).fetchone()

    def set_approval(self, approval_id: int, status: str, result: str = None):
        self.con.execute(
            "UPDATE approvals SET status=?, resolved=?, result=? WHERE id=?",
            (status, now(), (result or "")[:20000], approval_id))
        self.con.commit()

    # ---- facts ---------------------------------------------------------
    def remember(self, key: str, value: str, source: str = "agent"):
        self.con.execute(
            "INSERT INTO facts (key, value, source, updated) VALUES (?,?,?,?)"
            " ON CONFLICT(key) DO UPDATE SET value=excluded.value,"
            " source=excluded.source, updated=excluded.updated",
            (key, value, source, now()))
        self.con.commit()

    def recall(self, key: str):
        row = self.con.execute("SELECT value FROM facts WHERE key=?", (key,)).fetchone()
        return row["value"] if row else None

    def search_facts(self, term: str, limit: int = 20) -> list:
        like = "%%%s%%" % term
        return self.con.execute(
            "SELECT * FROM facts WHERE key LIKE ? OR value LIKE ? ORDER BY updated DESC LIMIT ?",
            (like, like, limit)).fetchall()

    def all_facts(self) -> list:
        return self.con.execute("SELECT * FROM facts ORDER BY key").fetchall()

    # ---- scheduled tasks -------------------------------------------------
    def add_task(self, goal: str, kind: str, spec: str, next_run: str) -> int:
        cur = self.con.execute(
            "INSERT INTO tasks (goal, kind, spec, next_run, created) VALUES (?,?,?,?,?)",
            (goal, kind, spec, next_run, now()))
        self.con.commit()
        return cur.lastrowid

    def list_tasks(self, include_disabled: bool = False) -> list:
        sql = "SELECT * FROM tasks %s ORDER BY next_run" % ("" if include_disabled else "WHERE enabled=1")
        return self.con.execute(sql).fetchall()

    def due_tasks(self, as_of: str = None) -> list:
        return self.con.execute(
            "SELECT * FROM tasks WHERE enabled=1 AND next_run<=? ORDER BY next_run",
            (as_of or now(),)).fetchall()

    def finish_task(self, task_id: int, status: str, next_run: str = None):
        """Record a run. next_run=None disables the task (a one-shot that has fired)."""
        if next_run:
            self.con.execute("UPDATE tasks SET last_run=?, last_status=?, next_run=? WHERE id=?",
                             (now(), status, next_run, task_id))
        else:
            self.con.execute("UPDATE tasks SET last_run=?, last_status=?, enabled=0 WHERE id=?",
                             (now(), status, task_id))
        self.con.commit()

    def cancel_task(self, task_id: int) -> bool:
        cur = self.con.execute("UPDATE tasks SET enabled=0 WHERE id=? AND enabled=1", (task_id,))
        self.con.commit()
        return cur.rowcount > 0
