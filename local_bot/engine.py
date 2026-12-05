"""The always-on engine: owns the JARVIS session, runs commands through the agent,
runs scheduled tasks, and publishes events for the GUI.

It is deliberately independent of HTTP so it can be tested directly."""
from __future__ import annotations

import queue
import re
import subprocess
import threading
import time
from datetime import datetime, timedelta

from . import scheduler, voice
from .app import build_agent
from .config import load_settings
from .jarvis import PERSONA, Quick, Session, quick_intent
from .memory import Memory


class EventBus:
    def __init__(self):
        self._subs = []
        self._lock = threading.Lock()
        self.backlog = []          # last events, replayed to a GUI that just connected

    def subscribe(self):
        q = queue.Queue(maxsize=500)
        with self._lock:
            self._subs.append(q)
        return q

    def unsubscribe(self, q):
        with self._lock:
            if q in self._subs:
                self._subs.remove(q)

    def publish(self, event: dict):
        event = dict(event, ts=time.strftime("%H:%M:%S"))
        with self._lock:
            if event.get("type") in ("user", "reply", "approval", "task", "error"):
                self.backlog = (self.backlog + [event])[-40:]
            for q in list(self._subs):
                try:
                    q.put_nowait(event)
                except queue.Full:
                    pass


def _close(agent):
    """Agents are built per command; release their SQLite handle so a process that
    runs for months does not leak file descriptors."""
    try:
        agent.memory.close()
    except Exception:
        pass


class Engine:
    def __init__(self, settings=None, agent_factory=None, speaker=None, notifier=None):
        self.settings = settings or load_settings()
        self.cfg = self.settings.get("jarvis", {}) or {}
        self.bus = EventBus()
        self.session = Session(wake_required=bool(self.cfg.get("wake_required", True)),
                               window_seconds=float(self.cfg.get("wake_window", 25)))
        self.run_lock = threading.Lock()
        self.started = time.time()
        self.state = "idle"
        self._agent_factory = agent_factory or self._default_agent
        self._speaker = speaker or voice.say
        self._notifier = notifier or self._notify
        self._stop = threading.Event()
        self._threads = []

    # ---- plumbing ---------------------------------------------------------
    def _default_agent(self, on_event):
        agent, _ = build_agent(on_event=on_event,
                               persona=PERSONA if self.cfg.get("persona") else "")
        return agent

    def _notify(self, title, message):
        try:
            argv = ["osascript", "-e", "on run argv", "-e",
                    "display notification (item 2 of argv) with title (item 1 of argv)",
                    "-e", "end run", title, message[:200]]
            subprocess.run(argv, capture_output=True, timeout=10)
        except Exception:
            pass

    def set_state(self, state: str):
        self.state = state
        self.bus.publish({"type": "state", "state": state})

    def say(self, text: str, force: bool = False):
        """Speak out loud (if enabled) and keep the GUI informed so it can mute its mic."""
        if not (text and (force or self.cfg.get("speak", True))):
            return
        proc = self._speaker(text, voice=self.cfg.get("voice"), rate=self.cfg.get("rate"))
        if proc is None:
            return
        self.set_state("speaking")

        def watch():
            try:
                proc.wait()
            except Exception:
                pass
            if self.state == "speaking" and not voice.is_speaking():
                self.set_state("idle")      # a newer utterance may already have taken over
        threading.Thread(target=watch, daemon=True).start()

    # ---- commands -----------------------------------------------------------
    def pending_ids(self):
        mem = Memory(self.settings.db_path)
        try:
            return [row["id"] for row in mem.pending_approvals()]
        finally:
            mem.close()

    def handle(self, text: str, source: str = "text", speak: bool = True) -> dict:
        """Process one utterance. Always returns a dict; never raises."""
        text = (text or "").strip()
        if not text:
            return {"ok": False, "kind": "ignore", "reply": ""}
        kind, command = self.session.route(text, source)
        if kind == "ignore":
            return {"ok": True, "kind": "ignore", "reply": ""}
        self.bus.publish({"type": "user", "text": command or text, "source": source})
        if kind == "wake":
            reply = "At your service."
            self._reply(reply, speak)
            return {"ok": True, "kind": "wake", "reply": reply}

        quick = quick_intent(command, pending=self.pending_ids())
        if quick is not None:
            outcome = self._do_quick(quick, command, speak)
        elif (skill := self._try_skill(command)) is not None:
            self.session.remember(command, skill)
            self._reply(skill, speak)
            outcome = {"ok": True, "kind": "skill", "reply": skill}
        elif not self.run_lock.acquire(blocking=False):
            reply = "I'm still working on your previous request."
            self._reply(reply, speak)
            return {"ok": False, "kind": "busy", "reply": reply}
        else:
            try:
                outcome = self._run_agent(command, speak)
            finally:
                self.run_lock.release()
        if source == "voice" and outcome.get("action") != "sleep":
            self.session.open_window()   # a long task must not use up the follow-up window
        return outcome

    def _reply(self, text, speak, status="done", run_id=None, pending=0):
        self.bus.publish({"type": "reply", "text": text, "status": status,
                          "run_id": run_id, "pending": pending})
        if speak:
            self.say(text)
        else:
            self.set_state("idle")

    def _do_quick(self, quick: Quick, command: str, speak: bool) -> dict:
        action = quick.action or ""
        if action == "stop_speaking":
            voice.stop_speaking()
            self.set_state("idle")
            return {"ok": True, "kind": "quick", "reply": "", "action": action}
        if action == "sleep":
            self.session._awake_until = 0.0
        if action.startswith(("approve:", "deny:")):
            verb, _, number = action.partition(":")
            result = self.resolve_approval(int(number), approve=(verb == "approve"))
            self._reply(result["reply"], speak)
            return {"ok": result["ok"], "kind": "quick", "reply": result["reply"], "action": action}
        self._reply(quick.text, speak)
        self.session.remember(command, quick.text)
        return {"ok": True, "kind": "quick", "reply": quick.text, "action": action}

    def _try_skill(self, command: str):
        from . import skills
        return skills.dispatch(command)

    ACKS = ("On it.", "Right away.", "Let me take care of that.", "One moment.", "Working on it.")

    def _run_agent(self, command: str, speak: bool, ack: bool = True) -> dict:
        self.set_state("thinking")
        if speak and ack and self.cfg.get("speak", True):
            import random
            self.say(random.choice(self.ACKS))
            self.state = "thinking"

        def on_event(kind, **info):
            if kind == "tool":
                self.bus.publish({"type": "step", "name": info.get("name"), "step": info.get("step"),
                                  "arguments": str(info.get("arguments"))[:200]})
            elif kind == "result":
                self.bus.publish({"type": "result", "name": info.get("name"), "ok": info.get("ok"),
                                  "text": (info.get("text") or "")[:300]})
        agent = None
        try:
            agent = self._agent_factory(on_event)
            result = agent.run(command, history=list(self.session.history))
            _close(agent)
        except Exception as exc:
            if agent is not None:
                _close(agent)  # the daemon must outlive any single failure
            reply = "Something went wrong on my side: %s." % exc
            self.bus.publish({"type": "error", "text": str(exc)})
            self._reply(reply, speak, status="failed")
            return {"ok": False, "kind": "agent", "reply": reply, "status": "failed"}

        answer = result.answer or ""
        if result.status == "failed":
            answer = ("I can't reach any of my language models right now, so I couldn't do that. "
                      + answer.splitlines()[0][:160])
        if result.pending_approvals:
            n = len(result.pending_approvals)
            answer = (answer + " " if answer else "") + (
                "I've queued %d action%s that need%s your approval." % (n, "" if n == 1 else "s", "s" if n == 1 else ""))
            self._notifier("JARVIS needs approval", "%d action(s) waiting" % n)
            self._publish_approvals()
        self.session.remember(command, answer)
        self._reply(answer, speak, status=result.status, run_id=result.run_id,
                    pending=len(result.pending_approvals))
        return {"ok": result.status == "done", "kind": "agent", "reply": answer,
                "status": result.status, "run_id": result.run_id, "provider": result.provider,
                "steps": len(result.steps), "pending": len(result.pending_approvals)}

    # ---- approvals ----------------------------------------------------------
    def approvals(self) -> list:
        mem = Memory(self.settings.db_path)
        try:
            return [{"id": r["id"], "tool": r["tool"], "reason": r["reason"],
                     "arguments": r["arguments"], "created": r["created"]}
                    for r in mem.pending_approvals()]
        finally:
            mem.close()

    def _publish_approvals(self):
        self.bus.publish({"type": "approval", "items": self.approvals()})

    def resolve_approval(self, approval_id: int, approve: bool) -> dict:
        agent = None
        try:
            agent = self._agent_factory(None)
            if approve:
                outcome = agent.run_approved(approval_id)
                detail = str(outcome["result"])
                if detail.lstrip().startswith("{"):      # raw tool JSON is not for human ears
                    detail = ""
                reply = ("Approved and done. " if outcome["ok"] else "That failed. ") + detail[:200]
                ok = outcome["ok"]
            else:
                row = agent.memory.get_approval(approval_id)
                if row is None or row["status"] != "pending":
                    return {"ok": False, "reply": "There is no pending approval number %d." % approval_id}
                agent.memory.set_approval(approval_id, "denied", "denied by user")
                reply, ok = "Understood. Denied number %d." % approval_id, True
        except Exception as exc:
            return {"ok": False, "reply": "I couldn't do that: %s" % exc}
        finally:
            if agent is not None:
                _close(agent)
        self._publish_approvals()
        return {"ok": ok, "reply": reply}

    # ---- scheduled tasks ----------------------------------------------------
    def run_due_tasks(self) -> int:
        """Run every due task once. Returns how many ran."""
        mem = Memory(self.settings.db_path)
        ran = 0
        try:
            for task in mem.due_tasks():
                from .skills import SAY_PREFIX
                if task["goal"].startswith(SAY_PREFIX):       # timers & reminders: speak, no agent
                    text = task["goal"][len(SAY_PREFIX):]
                    self.bus.publish({"type": "reply", "text": text, "status": "done", "pending": 0})
                    self.say(text, force=True)
                    self._notifier("JARVIS", text)
                    mem.finish_task(task["id"], "done", scheduler.following(task["kind"], task["spec"]))
                    ran += 1
                    continue
                if not self.run_lock.acquire(blocking=False):
                    break          # busy with a live command; try again next tick
                status = "failed"
                # Advance first: if this run kills the daemon, the task must not
                # fire again on every restart (crash loop).
                mem.finish_task(task["id"], "started", scheduler.following(task["kind"], task["spec"])
                                or scheduler._utc_iso(datetime.now().astimezone() + timedelta(minutes=30)))
                try:
                    self.bus.publish({"type": "task", "text": "Running scheduled task #%d: %s" % (task["id"], task["goal"])})
                    outcome = self._run_agent(task["goal"], speak=bool(self.cfg.get("speak_scheduled", False))
                                              and bool(self.cfg.get("speak", True)), ack=False)
                    status = outcome.get("status", "failed")
                    self._notifier("JARVIS: scheduled task %s" % status, task["goal"][:120])
                except Exception as exc:
                    self.bus.publish({"type": "error", "text": "task #%d crashed: %s" % (task["id"], exc)})
                finally:
                    self.run_lock.release()
                    retry = None
                    if task["kind"] == "once" and status == "failed":
                        retry = scheduler._utc_iso(datetime.now().astimezone() + timedelta(minutes=5))
                    mem.finish_task(task["id"], status, scheduler.following(task["kind"], task["spec"]) or retry)
                ran += 1
        finally:
            mem.close()
        return ran

    def _scheduler_loop(self):
        while not self._stop.wait(15):
            try:
                self.run_due_tasks()
            except Exception as exc:
                self.bus.publish({"type": "error", "text": "scheduler: %s" % exc})

    def start_background(self):
        thread = threading.Thread(target=self._scheduler_loop, name="scheduler", daemon=True)
        thread.start()
        self._threads.append(thread)
        if self.cfg.get("keep_awake", True):
            self._keep_awake()

    def _keep_awake(self):
        import os, shutil
        if shutil.which("caffeinate"):
            try:
                self._caffeinate = subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())],
                                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError:
                pass

    def stop(self):
        self._stop.set()

    # ---- status -------------------------------------------------------------
    def status(self) -> dict:
        mem = Memory(self.settings.db_path)
        try:
            runs = [{"id": r["id"], "goal": r["goal"], "status": r["status"]} for r in mem.recent_runs(8)]
            tasks = [{"id": t["id"], "goal": t["goal"], "kind": t["kind"], "spec": t["spec"],
                      "next_run": t["next_run"]} for t in mem.list_tasks()]
        finally:
            mem.close()
        brains = []
        try:
            agent = self._agent_factory(None)
            brains = [{"name": n, "ready": bool(ok)} for n, ok in agent.router.status()]
            _close(agent)
        except Exception:
            pass
        return {"name": self.cfg.get("name", "JARVIS"), "state": self.state,
                "uptime_s": int(time.time() - self.started), "brains": brains, "runs": runs,
                "tasks": tasks, "approvals": self.approvals(),
                "wake_required": self.session.wake_required, "awake": self.session.awake(),
                "speak": bool(self.cfg.get("speak", True))}
