"""Tests for the JARVIS layer: wake word, quick intents, scheduling maths, engine
routing, the approval voice flow, the HTTP security model, and the service plist.
No network, no model, no speakers."""
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from local_bot import jarvis, scheduler, service, voice
from local_bot.config import Settings, load_settings
from local_bot.engine import Engine
from local_bot.errors import ToolError
from local_bot.loop import Agent, looks_like_action
from local_bot.memory import Memory
from local_bot.policy import Policy
from local_bot.registry import Registry
from local_bot.audit import AuditLog
from local_bot.brain.base import Reply, ToolCall


class Clock:
    def __init__(self): self.t = 1000.0
    def __call__(self): return self.t


class WakeWordTests(unittest.TestCase):
    def test_variants(self):
        for text, want in [("Jarvis, open Safari", (True, "open Safari")),
                           ("hey jarvis open notes", (True, "open notes")),
                           ("Okay Jarvis what's up", (True, "what's up")),
                           ("open Safari, Jarvis", (True, "open Safari")),
                           ("jarvis", (True, "")),
                           ("travel to paris", (False, "travel to paris")),
                           ("what time is it", (False, "what time is it"))]:
            self.assertEqual(jarvis.parse_wake(text), want, text)

    def test_not_a_substring_match(self):
        self.assertFalse(jarvis.parse_wake("jarvisberg is a town")[0])

    def test_session_routing(self):
        clock = Clock()
        s = jarvis.Session(wake_required=True, window_seconds=20, clock=clock)
        self.assertEqual(s.route("what time is it", "voice")[0], "ignore")
        self.assertEqual(s.route("jarvis", "voice"), ("wake", ""))
        self.assertEqual(s.route("what time is it", "voice"), ("command", "what time is it"))
        clock.t += 21
        self.assertEqual(s.route("what time is it", "voice")[0], "ignore")
        self.assertEqual(s.route("Jarvis open Safari", "voice"), ("command", "open Safari"))
        self.assertEqual(s.route("anything at all", "text"), ("command", "anything at all"))


class QuickIntentTests(unittest.TestCase):
    def test_time_and_date(self):
        now = datetime(2026, 3, 4, 15, 7)
        self.assertEqual(jarvis.quick_intent("What time is it?", now).text, "It is 3:07 PM.")
        self.assertIn("Wednesday, March 4, 2026", jarvis.quick_intent("what's the date", now).text)

    def test_approval_phrases(self):
        self.assertEqual(jarvis.quick_intent("approve 3").action, "approve:3")
        self.assertEqual(jarvis.quick_intent("deny number 12").action, "deny:12")
        self.assertEqual(jarvis.quick_intent("approve it", pending=[9]).action, "approve:9")
        self.assertIn("Nothing", jarvis.quick_intent("approve it", pending=[]).text)
        self.assertIn("2 actions", jarvis.quick_intent("approve", pending=[1, 2]).text)

    def test_real_requests_are_not_swallowed(self):
        for text in ["organize my downloads", "what is the time complexity of quicksort",
                     "approve the budget document and email it", "stop the docker containers"]:
            self.assertIsNone(jarvis.quick_intent(text), text)

    def test_stop_and_sleep(self):
        self.assertEqual(jarvis.quick_intent("stop").action, "stop_speaking")
        self.assertEqual(jarvis.quick_intent("that will be all").action, "sleep")


class SpeakableTests(unittest.TestCase):
    def test_strips_markdown_code_and_urls(self):
        out = voice.speakable("**Done.** See https://x.com/a?b=1 and `ls -la`\n```\nrm -rf /\n```")
        self.assertNotIn("**", out); self.assertNotIn("https", out)
        self.assertNotIn("rm -rf", out); self.assertIn("a link", out)

    def test_long_text_is_trimmed_at_a_sentence(self):
        out = voice.speakable("Sentence one is here. " * 100)
        self.assertLess(len(out), 800); self.assertIn("on screen", out)


class SchedulerTests(unittest.TestCase):
    NOW = datetime(2026, 3, 4, 10, 0).astimezone()

    def test_forms(self):
        kind, spec, nxt = scheduler.plan(in_minutes=10, now=self.NOW)
        self.assertEqual((kind, spec), ("once", ""))
        self.assertEqual(datetime.fromisoformat(nxt), (self.NOW + timedelta(minutes=10)).astimezone(timezone.utc).replace(microsecond=0))
        self.assertEqual(scheduler.plan(every_minutes=30, now=self.NOW)[:2], ("every", "30"))

    def test_daily_rolls_to_tomorrow_when_past(self):
        kind, spec, nxt = scheduler.plan(daily_at="08:30", now=self.NOW)
        got = datetime.fromisoformat(nxt).astimezone()
        self.assertEqual((got.day, got.hour, got.minute), (5, 8, 30))
        got = datetime.fromisoformat(scheduler.plan(daily_at="23:15", now=self.NOW)[2]).astimezone()
        self.assertEqual((got.day, got.hour), (4, 23))

    def test_validation(self):
        for kwargs in [{}, {"in_minutes": 5, "every_minutes": 5}, {"in_minutes": 0},
                       {"daily_at": "25:00"}, {"daily_at": "8am"}, {"at": "2020-01-01 00:00"}, {"at": "tomorrow"}]:
            with self.assertRaises(ToolError, msg=str(kwargs)):
                scheduler.plan(now=self.NOW, **kwargs)

    def test_following(self):
        self.assertIsNone(scheduler.following("once", ""))
        self.assertIsNotNone(scheduler.following("every", "15"))
        self.assertIsNotNone(scheduler.following("daily", "07:00"))


def make_settings(tmp):
    data = {"jarvis": {"speak": True, "wake_required": True, "wake_window": 25, "port": 0,
                       "keep_awake": False, "voice": "Daniel"},
            "paths": {"db": str(Path(tmp) / "t.db"), "audit": str(Path(tmp) / "a.jsonl"),
                      "projects_root": str(Path(tmp) / "p")}}
    return Settings(data, Path(tmp))


class FakeAgent:
    """Stands in for Agent: no model, no tools."""
    def __init__(self, memory, answer="Done.", pending=0, status="done"):
        self.memory, self.answer, self.pending, self.status = memory, answer, pending, status
        self.history_seen = []
        class R: pass
        self.router = R(); self.router.status = lambda: [("fake:model", True)]

    def run(self, goal, history=None):
        self.history_seen.append((goal, list(history or [])))
        class Run: pass
        r = Run(); r.answer, r.status, r.run_id, r.provider = self.answer, self.status, 1, "fake"
        r.steps = [{}]; r.pending_approvals = ["shell"] * self.pending
        return r

    def run_approved(self, approval_id):
        row = self.memory.get_approval(approval_id)
        if row is None or row["status"] != "pending":
            raise ToolError("no approval #%s" % approval_id)
        self.memory.set_approval(approval_id, "executed", "ran it")
        return {"ok": True, "result": "ran it"}


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.settings = make_settings(self.tmp.name)
        self.spoken, self.notes = [], []
        self.agent_kwargs = {}
        self.agents = []

        def factory(on_event):
            mem = Memory(self.settings.db_path)
            agent = FakeAgent(mem, **self.agent_kwargs)
            self.agents.append(agent)
            return agent
        self.engine = Engine(self.settings, agent_factory=factory,
                             speaker=lambda t, voice=None, rate=None: self.spoken.append(t),
                             notifier=lambda t, m: self.notes.append((t, m)))

    def tearDown(self):
        self.tmp.cleanup()

    def test_voice_without_wake_word_is_ignored_and_silent(self):
        out = self.engine.handle("organise my downloads", "voice")
        self.assertEqual(out["kind"], "ignore"); self.assertEqual(self.spoken, [])

    def test_wake_then_followup_uses_window(self):
        self.assertEqual(self.engine.handle("hey jarvis", "voice")["kind"], "wake")
        out = self.engine.handle("what time is it", "voice")
        self.assertEqual(out["kind"], "quick")
        self.assertTrue(out["reply"].startswith("It is"))
        self.assertEqual(len(self.spoken), 2)       # "At your service" + the time

    def test_command_runs_agent_with_history(self):
        patcher = mock.patch("local_bot.skills.dispatch", return_value=None)   # never open real apps in tests
        patcher.start(); self.addCleanup(patcher.stop)
        self.engine.handle("open the notes app", "text", speak=False)
        self.engine.handle("and then close it", "text", speak=False)
        goal, history = self.agents[-1].history_seen[0]
        self.assertEqual(goal, "and then close it")
        self.assertEqual([m["content"] for m in history], ["open the notes app", "Done."])

    def test_agent_crash_does_not_kill_engine(self):
        def boom(on_event): raise RuntimeError("model exploded")
        self.engine._agent_factory = boom
        out = self.engine.handle("do a thing", "text", speak=False)
        self.assertFalse(out["ok"]); self.assertIn("model exploded", out["reply"])
        self.assertEqual(self.engine.handle("what time is it", "text", speak=False)["kind"], "quick")

    def test_failed_brain_is_reported_honestly(self):
        self.agent_kwargs = {"status": "failed", "answer": "No brain available: nothing reachable"}
        out = self.engine.handle("do a thing", "text", speak=False)
        self.assertFalse(out["ok"]); self.assertIn("couldn't do that", out["reply"])

    def test_pending_approvals_notify_and_are_spoken(self):
        self.agent_kwargs = {"pending": 2}
        out = self.engine.handle("delete the old logs", "text")
        self.assertEqual(out["pending"], 2)
        self.assertIn("2 actions that need your approval", out["reply"])
        self.assertTrue(self.notes)

    def test_busy_engine_rejects_second_command(self):
        self.engine.run_lock.acquire()
        try:
            out = self.engine.handle("do another thing", "text", speak=False)
        finally:
            self.engine.run_lock.release()
        self.assertEqual(out["kind"], "busy")

    def test_voice_approve_flow(self):
        mem = Memory(self.settings.db_path)
        a = mem.queue_approval("shell", {"command": "rm -rf x"}, "test")
        out = self.engine.handle("approve it", "text", speak=False)
        self.assertEqual(out["action"], "approve:%d" % a)
        self.assertIn("done", out["reply"])
        self.assertEqual(mem.get_approval(a)["status"], "executed")
        b = mem.queue_approval("shell", {"command": "rm y"}, "test")
        out = self.engine.handle("deny %d" % b, "text", speak=False)
        self.assertEqual(mem.get_approval(b)["status"], "denied")
        self.assertIn("Denied", out["reply"])

    def test_due_tasks_run_once_then_stop(self):
        mem = Memory(self.settings.db_path)
        past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(timespec="seconds")
        once = mem.add_task("check the weather", "once", "", past)
        every = mem.add_task("tidy downloads", "every", "30", past)
        self.assertEqual(self.engine.run_due_tasks(), 2)
        self.assertEqual(self.engine.run_due_tasks(), 0)
        rows = {r["id"]: r for r in mem.list_tasks(include_disabled=True)}
        self.assertEqual(rows[once]["enabled"], 0)
        self.assertEqual(rows[every]["enabled"], 1)
        self.assertGreater(rows[every]["next_run"], past)
        self.assertEqual(rows[once]["last_status"], "done")
        self.assertEqual(self.spoken, [])           # scheduled runs are silent by default

    def test_due_task_waits_while_busy(self):
        mem = Memory(self.settings.db_path)
        past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(timespec="seconds")
        mem.add_task("later", "once", "", past)
        self.engine.run_lock.acquire()
        try:
            self.assertEqual(self.engine.run_due_tasks(), 0)
        finally:
            self.engine.run_lock.release()
        self.assertEqual(self.engine.run_due_tasks(), 1)


class HttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from http.server import ThreadingHTTPServer
        from local_bot import server
        cls.tmp = tempfile.TemporaryDirectory()
        settings = make_settings(cls.tmp.name)

        def factory(on_event):
            return FakeAgent(Memory(settings.db_path))
        cls.engine = Engine(settings, agent_factory=factory, speaker=lambda *a, **k: None,
                            notifier=lambda *a: None)
        cls.token = "t" * 40
        # port 0 -> OS picks; the Host allow-list needs the real port, so bind first
        probe = ThreadingHTTPServer(("127.0.0.1", 0), server.BaseHTTPRequestHandler)
        cls.port = probe.server_address[1]; probe.server_close()
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", cls.port), server.make_handler(cls.engine, cls.token, cls.port))
        cls.httpd.daemon_threads = True
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown(); cls.httpd.server_close(); cls.tmp.cleanup()

    def call(self, path, body=None, token=True, headers=None):
        req = urllib.request.Request("http://127.0.0.1:%d%s" % (self.port, path),
                                     data=None if body is None else json.dumps(body).encode(),
                                     method="GET" if body is None else "POST")
        if token:
            req.add_header("X-Token", self.token)
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()

    def test_health_is_open_state_is_not(self):
        self.assertEqual(self.call("/api/health", token=False)[0], 200)
        self.assertEqual(self.call("/api/state", token=False)[0], 401)
        self.assertEqual(self.call("/api/state")[0], 200)

    def test_wrong_token_rejected(self):
        code, _ = self.call("/api/command", {"text": "hi"}, token=False, headers={"X-Token": "x" * 40})
        self.assertEqual(code, 401)

    def test_dns_rebinding_and_cross_origin_blocked(self):
        self.assertEqual(self.call("/", headers={"Host": "evil.example:%d" % self.port})[0], 403)
        self.assertEqual(self.call("/api/command", {"text": "x"}, headers={"Origin": "http://evil.example"})[0], 403)

    def test_page_carries_token_and_is_escaped_for_dom(self):
        code, page = self.call("/", token=False)
        self.assertEqual(code, 200); self.assertIn(self.token, page); self.assertNotIn("__TOKEN__", page)
        self.assertNotIn("innerHTML", page)       # all dynamic text goes through textContent

    def test_command_round_trip(self):
        code, body = self.call("/api/command", {"text": "what time is it", "wait": True, "speak": False})
        self.assertEqual(code, 200); self.assertTrue(json.loads(body)["reply"].startswith("It is"))

    def test_bad_json_and_oversize(self):
        req = urllib.request.Request("http://127.0.0.1:%d/api/command" % self.port, data=b"{not json", method="POST")
        req.add_header("X-Token", self.token)
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=10)
        self.assertEqual(ctx.exception.code, 400)
        self.assertEqual(self.call("/api/command", {"text": "x" * 70000})[0], 400)

    def test_only_listens_on_loopback(self):
        self.assertEqual(self.httpd.server_address[0], "127.0.0.1")


class ServiceTests(unittest.TestCase):
    def test_plist_keeps_it_alive_and_runs_serve(self):
        plist = service.build_plist(Path("/tmp"))
        self.assertTrue(plist["RunAtLoad"]); self.assertEqual(plist["KeepAlive"], {"SuccessfulExit": False})
        self.assertEqual(plist["ProgramArguments"][1:], ["-m", "local_bot", "serve"])
        self.assertTrue(Path(plist["ProgramArguments"][0]).exists())
        self.assertTrue(Path(plist["WorkingDirectory"]).is_dir())
        self.assertIn("/opt/homebrew/bin", plist["EnvironmentVariables"]["PATH"])


class HonestyGuardTests(unittest.TestCase):
    """A model that claims an action without calling any tool must be pushed back on."""

    class Scripted:
        def __init__(self, replies): self.replies, self.calls, self.last_used = list(replies), [], "scripted"
        def chat(self, messages, tools=None, system=None):
            self.calls.append([m.get("content") for m in messages])
            return self.replies.pop(0)
        def status(self): return [("scripted", True)]

    def agent(self, replies, tmp):
        reg = Registry()
        reg.tool(name="write_file", tier="allow", params={"type": "object", "properties": {}})(lambda: "wrote it")
        return Agent(self.Scripted(replies), reg, Policy(rules={"write_file": "allow"}), Memory(Path(tmp) / "m.db"),
                     AuditLog(Path(tmp) / "a.jsonl"))

    def test_action_words(self):
        self.assertTrue(looks_like_action("create a file called x"))
        self.assertTrue(looks_like_action("writes the word scheduled into a file"))
        self.assertFalse(looks_like_action("why is the sky blue"))

    def test_foreign_language_answer_is_corrected_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = self.agent([Reply(text="คณะกรรมการทำงานเสร็จแล้ว"), Reply(text="All finished.")], tmp)
            r = a.run("why is the sky blue")
            self.assertEqual(r.answer, "All finished.")

    def test_nudge_then_tool(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = self.agent([Reply(text="Done, I created it."),
                            Reply(tool_calls=[ToolCall("1", "write_file", {})]),
                            Reply(text="I wrote it.")], tmp)
            r = a.run("create a file called x")
            self.assertEqual(r.status, "done"); self.assertEqual(len(r.steps), 1)
            self.assertEqual(r.answer, "I wrote it.")

    def test_persistent_hallucination_is_labelled(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = self.agent([Reply(text="Done!"), Reply(text="Really done!")], tmp)
            r = a.run("create a file called x")
            self.assertIn("No action was taken", r.answer); self.assertEqual(len(r.steps), 0)
            self.assertEqual(r.status, "no_action")

    def test_questions_are_not_nudged(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = self.agent([Reply(text="Because of Rayleigh scattering.")], tmp)
            r = a.run("why is the sky blue")
            self.assertEqual(r.answer, "Because of Rayleigh scattering.")
            self.assertEqual(len(a.router.calls), 1)


class ScheduleToolTests(unittest.TestCase):
    def test_tool_round_trip(self):
        from local_bot.tools import schedule
        with tempfile.TemporaryDirectory() as tmp:
            settings = make_settings(tmp)
            with mock.patch.object(schedule, "load_settings", return_value=settings):
                out = schedule.schedule_task("water the plants", every_minutes=60)
                self.assertEqual(out["kind"], "every")
                self.assertEqual(len(schedule.list_tasks()), 1)
                schedule.cancel_task(out["task_id"])
                self.assertEqual(schedule.list_tasks(), "no scheduled tasks")
                with self.assertRaises(ToolError):
                    schedule.cancel_task(999)


if __name__ == "__main__":
    unittest.main()


class JsonToolCallTests(unittest.TestCase):
    def test_bare_json_call_for_known_tool(self):
        from local_bot.brain.ollama import extract_json_calls
        text = 'Sure.\n{"name": "write_file", "arguments": {"path": "a", "content": "b"}}'
        calls = extract_json_calls(text, ["write_file"])
        self.assertEqual(calls[0].name, "write_file"); self.assertEqual(calls[0].arguments["path"], "a")

    def test_unknown_tool_and_plain_json_are_ignored(self):
        from local_bot.brain.ollama import extract_json_calls
        self.assertEqual(extract_json_calls('{"name": "rm_everything", "arguments": {}}', ["write_file"]), [])
        self.assertEqual(extract_json_calls('{"temperature": 3} and { broken', ["write_file"]), [])


class ReviewFixTests(unittest.TestCase):
    def test_policy_protects_own_code_and_launchagents(self):
        from local_bot.policy import is_protected_path
        for p in ["~/LOCAL_BOT/config/policy.yaml", "~/LOCAL_BOT/local_bot/policy.py",
                  "~/Library/LaunchAgents/x.plist", "~/.local_bot/ui_token"]:
            self.assertTrue(is_protected_path(p), p)

    def test_web_fetch_refuses_loopback(self):
        from local_bot.tools import web
        with self.assertRaises(ToolError):
            web.web_fetch("http://127.0.0.1:1/x")

    def test_schedule_needs_approval(self):
        pol = Policy.from_file(Path(__file__).resolve().parent.parent / "config" / "policy.yaml")
        self.assertEqual(pol.decide("schedule_task", {"goal": "x"}).verdict, "approve")

    def test_failed_once_task_is_retried_not_lost(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = make_settings(tmp)
            engine = Engine(settings, agent_factory=lambda cb: FakeAgent(Memory(settings.db_path), status="failed", answer="No brain"),
                            speaker=lambda *a, **k: None, notifier=lambda *a: None)
            mem = Memory(settings.db_path)
            past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(timespec="seconds")
            tid = mem.add_task("remind me", "once", "", past)
            engine.run_due_tasks()
            row = [r for r in mem.list_tasks(include_disabled=True) if r["id"] == tid][0]
            self.assertEqual(row["enabled"], 1); self.assertGreater(row["next_run"], past)


class SkillTests(unittest.TestCase):
    def setUp(self):
        from local_bot import skills
        self.skills = skills
        self.tmp = tempfile.TemporaryDirectory()
        self.settings = make_settings(self.tmp.name)
        patcher = mock.patch.object(skills, "load_settings", return_value=self.settings)
        patcher.start(); self.addCleanup(patcher.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def tasks(self):
        mem = Memory(self.settings.db_path)
        try:
            return [dict(r) for r in mem.list_tasks()]
        finally:
            mem.close()

    def test_timers(self):
        self.assertEqual(self.skills.dispatch("Set a timer for 10 minutes"), "Timer set for 10 minutes.")
        self.assertEqual(self.skills.dispatch("5 minute timer"), "Timer set for 5 minutes.")
        self.assertEqual(self.skills.dispatch("set a 2 hour timer"), "Timer set for 2 hours.")
        self.assertEqual(self.skills.dispatch("timer for thirty seconds"), "Timer set for 30 seconds.")
        t = self.tasks()
        self.assertEqual(len(t), 4)
        self.assertTrue(all(x["goal"].startswith(self.skills.SAY_PREFIX) for x in t))

    def test_reminders_and_alarm(self):
        self.assertIn("20 minutes", self.skills.dispatch("remind me in 20 minutes to call mom"))
        self.assertIn("call mom", self.tasks()[0]["goal"])
        self.assertIn("6:00 PM", self.skills.dispatch("remind me at 6 pm to take out the trash"))
        self.assertIn("7:30 AM", self.skills.dispatch("wake me up at 7:30 am"))
        self.assertIn("take out the trash", [t["goal"] for t in self.tasks()][1])

    def test_list_and_cancel(self):
        self.skills.dispatch("set a timer for 10 minutes")
        self.assertIn("1", self.skills.dispatch("what timers do I have"))
        self.assertEqual(self.skills.dispatch("cancel my timers"), "Cancelled 1.")
        self.assertEqual(self.tasks(), [])

    def test_calc(self):
        self.assertEqual(self.skills.dispatch("what is 15% of 240"), "That's 36.")
        self.assertEqual(self.skills.dispatch("what's 5 plus 3"), "That's 8.")
        self.assertEqual(self.skills.dispatch("what is 12 times 8"), "That's 96.")

    def test_not_swallowed(self):
        for text in ["organize my downloads folder", "who is the president of france", "write a poem about the sea",
                     "open the file report.pdf and summarise it", "what is the capital of peru"]:
            self.assertIsNone(self.skills.dispatch(text), text)

    def test_dispatch_to_tools(self):
        from local_bot.tools import assistant, mac
        with mock.patch.object(assistant, "set_volume", return_value="volume is 55 percent") as vol:
            self.assertEqual(self.skills.dispatch("turn the volume up"), "volume is 55 percent")
            vol.assert_called_with(change=15)
            self.skills.dispatch("set the volume to 30"); vol.assert_called_with(level=30)
        with mock.patch.object(mac, "open_app", return_value="x") as app, mock.patch.object(mac, "open_url", return_value="x") as url:
            self.assertEqual(self.skills.dispatch("open safari"), "Opening Safari.")
            app.assert_called_with("Safari")
            self.skills.dispatch("go to example.com"); url.assert_called_with("https://example.com")
            self.skills.dispatch("open the notes app"); app.assert_called_with("Notes")
        with mock.patch.object(assistant, "weather", return_value={"summary": "Sunny."}) as w:
            self.assertEqual(self.skills.dispatch("what's the weather in Austin"), "Sunny.")
            w.assert_called_with("austin")
            self.skills.dispatch("what's the weather"); w.assert_called_with(None)

    def test_tool_errors_become_polite_answers(self):
        from local_bot.tools import assistant
        with mock.patch.object(assistant, "weather", side_effect=ToolError("no city")):
            self.assertIn("couldn't do that", self.skills.dispatch("weather"))

    def test_remember_city(self):
        self.assertIn("Austin", self.skills.dispatch("remember my city is austin"))
        mem = Memory(self.settings.db_path)
        self.assertEqual(mem.recall("city"), "Austin"); mem.close()

    def test_say_tasks_speak_without_agent(self):
        spoken = []
        engine = Engine(self.settings, agent_factory=lambda cb: self.fail("agent must not run"),
                        speaker=lambda t, voice=None, rate=None: spoken.append(t), notifier=lambda *a: None)
        mem = Memory(self.settings.db_path)
        past = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat(timespec="seconds")
        mem.add_task(self.skills.SAY_PREFIX + "Your 10 minute timer is done.", "once", "", past)
        self.assertEqual(engine.run_due_tasks(), 1)
        self.assertEqual(spoken, ["Your 10 minute timer is done."])
        self.assertEqual(mem.list_tasks(), []); mem.close()


class CalculatorSafetyTests(unittest.TestCase):
    def test_no_code_execution(self):
        from local_bot.tools import assistant
        for bad in ["__import__('os').system('id')", "open('/etc/passwd')", "9**9**9", "1/0", "().__class__"]:
            with self.assertRaises(ToolError, msg=bad):
                assistant.calculate(bad)
        self.assertEqual(assistant.calculate("sqrt(144) + 2"), "14")


class VoiceChoiceTests(unittest.TestCase):
    def test_premium_beats_compact_and_novelty_loses(self):
        r = voice.rank_voice
        self.assertGreater(r("Ava (Premium)", "en_US"), r("Samantha", "en_US"))
        self.assertGreater(r("Zoe (Enhanced)", "en_US"), r("Samantha", "en_US"))
        self.assertGreater(r("Samantha", "en_US"), r("Eddy (English (US))", "en_US"))
        self.assertEqual(r("Thomas", "fr_FR"), -1)

    def test_auto_picks_best_installed(self):
        table = {"Samantha": "en_US", "Zoe (Premium)": "en_US", "Thomas": "fr_FR", "Fred": "en_US"}
        with mock.patch.object(voice, "_voice_table", return_value=table):
            self.assertEqual(voice.best_voice("auto"), "Zoe (Premium)")
            self.assertEqual(voice.best_voice("Fred"), "Fred")
            self.assertEqual(voice.best_voice("NotInstalled"), "Zoe (Premium)")


class NativeAppTests(unittest.TestCase):
    ROOT = Path(__file__).resolve().parent.parent

    def test_app_sources_and_plist(self):
        import plistlib
        info = plistlib.loads((self.ROOT / "app" / "Info.plist").read_bytes())
        self.assertIn("NSMicrophoneUsageDescription", info)
        self.assertIn("NSSpeechRecognitionUsageDescription", info)
        self.assertEqual(info["CFBundleExecutable"], "JARVIS")
        self.assertTrue((self.ROOT / "app" / "main.swift").exists())

    def test_hud_has_native_bridge(self):
        page = (self.ROOT / "local_bot" / "gui" / "index.html").read_text()
        for needle in ("window.NATIVE", "onNativeTranscript", "onNativeStatus", "messageHandlers.native"):
            self.assertIn(needle, page)

    def test_built_app_is_signed_if_present(self):
        app = service.APP
        if not app.exists():
            self.skipTest("JARVIS.app not built")
        import subprocess
        self.assertEqual(subprocess.run(["codesign", "--verify", str(app)], capture_output=True).returncode, 0)


class ReviewRound2Tests(SkillTests):
    """Regressions from the independent review of the skills layer."""

    def test_calculator_cannot_hang(self):
        from local_bot.tools import assistant
        import time as _t
        start = _t.time()
        for bad in ["((9**999)**999)**999", "9**999**9", "10**5000"]:
            with self.assertRaises(ToolError, msg=bad):
                assistant.calculate(bad)
        self.assertLess(_t.time() - start, 2)

    def test_cancel_does_not_create_timers(self):
        self.skills.dispatch("set a timer for 10 minutes")
        self.assertIsNone(self.skills.dispatch("how much is left on the 5 minute timer"))
        self.skills.dispatch("cancel the 5 minute timer")
        self.assertEqual(len(self.tasks()), 0)

    def test_bare_hour_is_not_guessed(self):
        self.assertIn("a m or p m", self.skills.dispatch("remind me at 5 to call mom"))
        self.assertEqual(self.tasks(), [])
        self.assertIn("5:00 PM", self.skills.dispatch("remind me at 5 in the evening to call mom"))
        self.assertIn("12:00 PM", self.skills.dispatch("remind me at 12 pm to eat"))

    def test_compound_durations(self):
        self.assertEqual(self.skills.dispatch("set a timer for 2 hours 30 minutes"), "Timer set for 2 hours and 30 minutes.")
        self.assertEqual(self.skills.dispatch("set a timer for two and a half minutes"), "Timer set for 2.5 minutes.")

    def test_sentences_are_not_hijacked(self):
        for text in ["mute the tv", "I'd turn it up but the neighbours", "tell me about the joke in hamlet",
                     "how do I take a screenshot", "search my files for invoices", "open the pod bay doors",
                     "what is playing at the cinema tonight", "the news about my sister", "my city is a mess"]:
            self.assertIsNone(self.skills.dispatch(text), text)

    def test_open_only_real_apps(self):
        from local_bot.tools import mac
        with mock.patch.object(mac, "open_app") as app:
            self.assertIsNone(self.skills.dispatch("open flux capacitor"))
            app.assert_not_called()

    def test_notes_do_not_overwrite(self):
        self.skills.dispatch("remember that the wifi code is blue")
        self.skills.dispatch("remember that the garage code is red")
        mem = Memory(self.settings.db_path)
        self.assertEqual(len([r for r in mem.all_facts() if r["key"].startswith("note:")]), 2); mem.close()
