"""LOCAL_BOT command line.

  local_bot "organize my Downloads folder by file type"
  local_bot doctor
  local_bot tools
  local_bot approvals | approve <id> | deny <id>
  local_bot history | audit
"""
from __future__ import annotations

import argparse
import json
import os
import sys

from .app import build_agent, environment_summary
from .config import ENV_FILE, load_settings
from .errors import LocalBotError

COMMANDS = {"eval", "model", "app", "run", "doctor", "tools", "approvals", "approve", "deny", "history", "audit", "remember",
            "recall", "serve", "start", "stop", "restart", "status", "ask", "gui", "tasks"}


def _c(text, code):
    return "\033[%sm%s\033[0m" % (code, text) if sys.stdout.isatty() else text


def bold(t): return _c(t, "1")
def green(t): return _c(t, "32")
def yellow(t): return _c(t, "33")
def red(t): return _c(t, "31")
def dim(t): return _c(t, "2")


def _on_event(kind, **info):
    if kind == "tool":
        args = info.get("arguments") or {}
        preview = json.dumps(args, default=str)
        if len(preview) > 160:
            preview = preview[:160] + "..."
        print("%s %s %s" % (dim("step %d" % info["step"]), bold(info["name"]), dim(preview)))
    elif kind == "result":
        text = (info.get("text") or "").strip().replace("\n", " ")
        if len(text) > 200:
            text = text[:200] + "..."
        marker = green("  ok") if info.get("ok") else red("  !!")
        print("%s %s" % (marker, dim(text)))


def cmd_run(args):
    agent, _ = build_agent(offline=args.offline, provider=args.provider,
                           max_steps=args.max_steps,
                           on_event=None if args.quiet else _on_event,
                           mode="auto" if args.yes else None)
    print(dim("brain chain: %s" % ", ".join(
        "%s%s" % (name, "" if ok else " (unavailable)") for name, ok in agent.router.status())))
    result = agent.run(args.goal)
    print()
    print(bold("── answer ──"))
    print(result.answer)
    if result.pending_approvals:
        print()
        print(yellow("%d action(s) are waiting for approval. Run: local_bot approvals"
                     % len(result.pending_approvals)))
    print(dim("\nrun #%d · %s · %d step(s) · brain: %s"
              % (result.run_id, result.status, len(result.steps), result.provider or "n/a")))
    return 0 if result.status == "done" else 1


def cmd_doctor(args):
    settings = load_settings()
    print(bold("environment"))
    print(environment_summary(settings))
    print()
    print(bold("secrets"))
    print("- env file: %s %s" % (ENV_FILE, "(found)" if ENV_FILE.exists() else "(missing)"))
    import os
    for key in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "BRAVE_API_KEY"):
        print("- %s: %s" % (key, "set" if os.environ.get(key) else "not set"))
    print()
    print(bold("brains"))
    try:
        agent, _ = build_agent()
        for name, ok in agent.router.status():
            print("- %s: %s" % (name, green("ready") if ok else red("unavailable")))
    except Exception as exc:
        print(red("- could not build the agent: %s: %s" % (type(exc).__name__, exc)))
    try:
        from .brain.ollama import OllamaProvider
        local = OllamaProvider(**(settings.get("brain.ollama") or {}))
        models = local.installed_models()
        print("- ollama models installed: %s" % (", ".join(models) if models else "none found"))
        want = settings.get("brain.ollama.model")
        if models and want not in models:
            print(yellow("  configured model %r is not installed. Run: ollama pull %s" % (want, want)))
    except Exception as exc:
        print("- ollama probe failed: %s" % exc)
    print()
    print(bold("tools"))
    from .tools import load_optional
    from .registry import registry
    load_optional(verbose=True)
    print("- registered: %s" % ", ".join(registry.names()))
    print()
    print(bold("storage"))
    print("- database: %s" % settings.db_path)
    print("- audit log: %s" % settings.audit_path)
    print("- policy: %s" % (settings.root / "config" / "policy.yaml"))
    return 0


def cmd_tools(args):
    from .registry import registry
    from .tools import load_optional
    load_optional()
    for item in registry.all():
        net = " [network]" if item.needs_network else ""
        print("%s  %s%s" % (bold(item.name.ljust(18)), dim("tier=" + item.tier), net))
        first_line = (item.description or "").strip().split("\n")[0]
        if first_line:
            print("    %s" % first_line)
    return 0


def cmd_approvals(args):
    agent, _ = build_agent()
    rows = agent.memory.pending_approvals()
    if not rows:
        print("Nothing waiting for approval.")
        return 0
    for row in rows:
        print("%s %s" % (bold("#%d" % row["id"]), row["tool"]))
        print("   reason : %s" % (row["reason"] or "-"))
        print("   args   : %s" % row["arguments"])
        print("   created: %s" % row["created"])
    print(dim("\nlocal_bot approve <id>   or   local_bot deny <id>"))
    return 0


def cmd_approve(args):
    agent, _ = build_agent()
    outcome = agent.run_approved(args.id)
    print(green("executed") if outcome["ok"] else red("failed"))
    print(outcome["result"])
    return 0 if outcome["ok"] else 1


def cmd_deny(args):
    agent, _ = build_agent()
    row = agent.memory.get_approval(args.id)
    if row is None:
        print(red("no approval #%s" % args.id))
        return 1
    agent.memory.set_approval(args.id, "denied", "denied by user")
    print("denied #%d (%s)" % (args.id, row["tool"]))
    return 0


def cmd_history(args):
    agent, _ = build_agent()
    for row in agent.memory.recent_runs(args.limit):
        status = row["status"]
        paint = green if status == "done" else (red if status == "failed" else yellow)
        print("%s %s %s" % (dim("#%-4d" % row["id"]), paint(status.ljust(8)), row["goal"][:90]))
    return 0


def cmd_audit(args):
    settings = load_settings()
    from .audit import AuditLog
    for record in AuditLog(settings.audit_path).tail(args.limit):
        print("%s %-16s %s" % (dim(record.get("ts", "")), record.get("event", ""),
                               json.dumps({k: v for k, v in record.items()
                                           if k not in ("ts", "event", "id", "pid")},
                                          default=str)[:200]))
    return 0


def cmd_remember(args):
    agent, _ = build_agent()
    agent.memory.remember(args.key, args.value, source="user")
    print("remembered %s" % args.key)
    return 0


def cmd_recall(args):
    agent, _ = build_agent()
    if args.key:
        value = agent.memory.recall(args.key)
        print(value if value is not None else "(nothing stored for %s)" % args.key)
    else:
        for row in agent.memory.all_facts():
            print("%s = %s" % (bold(row["key"]), row["value"]))
    return 0


def cmd_serve(args):
    """Run JARVIS in the foreground (this is what the LaunchAgent runs)."""
    from .server import serve
    return serve()


def cmd_start(args):
    """One command: install the always-on service, start it, open the GUI."""
    from . import service
    if not args.no_service:
        plist = service.install()
        print("service: installed %s" % plist)
    else:
        import subprocess
        subprocess.Popen([service.python_path(), "-m", "local_bot", "serve"], cwd=str(service.REPO_ROOT),
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    info = service.wait_healthy()
    if not info:
        print(red("JARVIS did not come up. Check logs/jarvis.err.log"))
        return 1
    print(green("JARVIS is online") + " · pid %s · %s" % (info.get("pid"), service.base_url()))
    if not args.no_gui and load_settings().get("jarvis.open_gui_on_start", True):
        service.open_gui()
        if not args.no_service and service.APP.exists():
            service.install_app_login()
    if not args.no_service:
        print(dim("It restarts automatically if it crashes and starts again whenever you log in.\n"
                  "Turn it off with: local_bot stop"))
    return 0


def cmd_stop(args):
    from . import service
    was = service.uninstall()
    # a foreground/--no-service instance has no LaunchAgent to boot out
    if service.health():
        import signal
        pid = service.health().get("pid")
        if pid:
            try:
                os.kill(int(pid), signal.SIGTERM)
            except OSError:
                pass
    import time
    for _ in range(20):
        if not service.health():
            break
        time.sleep(0.25)
    if service.health():
        print(red("JARVIS is still answering on %s" % service.base_url()))
        return 1
    print("JARVIS is off." + ("" if was else " (it was not installed as a service)"))
    return 0


def cmd_restart(args):
    from . import service
    service.install()
    info = service.wait_healthy()
    print(green("restarted") if info else red("did not come back"))
    return 0 if info else 1


def cmd_status(args):
    from . import service
    info = service.health()
    print("service installed : %s" % ("yes" if service.PLIST.exists() else "no"))
    print("launchd loaded    : %s" % ("yes" if service.is_loaded() else "no"))
    print("answering         : %s" % (green("yes · pid %s · %s" % (info.get("pid"), service.base_url())) if info else red("no")))
    if info:
        from .server import load_token
        import urllib.request
        req = urllib.request.Request(service.base_url() + "/api/state", headers={"X-Token": load_token(False)})
        try:
            state = json.loads(urllib.request.urlopen(req, timeout=5).read().decode())
            print("state             : %s, up %ds" % (state["state"], state["uptime_s"]))
            print("brains            : %s" % ", ".join("%s%s" % (b["name"], "" if b["ready"] else " (down)") for b in state["brains"]))
            print("waiting approvals : %d · scheduled tasks: %d" % (len(state["approvals"]), len(state["tasks"])))
        except Exception as exc:
            print("state             : unavailable (%s)" % exc)
    return 0 if info else 1


def cmd_eval(args):
    """Score one or more Ollama models on this bot's real tasks."""
    from .evalmodel import run_model
    models = args.model or [load_settings().get("brain.ollama.model")]

    def show(model, r):
        print("  %s %-22s %5.1fs  %s" % (green("PASS") if r["ok"] else red("FAIL"), r["case"], r["seconds"], dim(r["note"])),
              flush=True)
    board = []
    for model in models:
        print(bold(model))
        board.append(run_model(model, num_ctx=args.ctx, on_case=show))
    print()
    for b in sorted(board, key=lambda x: (-x["passed"], x["seconds"])):
        print("%-24s %d/%d passed  %ds" % (b["model"], b["passed"], b["total"], b["seconds"]))
    return 0


def cmd_model(args):
    """Build the custom `jarvis` model in Ollama from models/Modelfile.jarvis."""
    import subprocess
    path = load_settings().root / "models" / ("Modelfile." + args.name)
    if not path.exists():
        print(red("no such Modelfile: %s" % path)); return 1
    result = subprocess.run(["ollama", "create", args.name, "-f", str(path)])
    return result.returncode


def cmd_app(args):
    """(Re)build the native JARVIS.app."""
    from . import service
    ok = service.build_app()
    print(green("built %s" % service.APP) if ok else red("build failed"))
    return 0 if ok else 1


def cmd_gui(args):
    from . import service
    if not service.health():
        print(red("JARVIS is not running. Start it with: local_bot start"))
        return 1
    service.open_gui()
    return 0


def cmd_ask(args):
    """Talk to JARVIS from the terminal. Uses the running daemon when there is one."""
    from . import service
    text = " ".join(args.text)
    if service.health():
        import urllib.request
        from .server import load_token
        body = json.dumps({"text": text, "source": "text", "speak": not args.silent, "wait": True}).encode()
        req = urllib.request.Request(service.base_url() + "/api/command", data=body, method="POST",
                                     headers={"Content-Type": "application/json", "X-Token": load_token(False)})
        result = json.loads(urllib.request.urlopen(req, timeout=600).read().decode())
    else:
        from .engine import Engine
        result = Engine().handle(text, "text", speak=not args.silent)
    print(result.get("reply", ""))
    return 0 if result.get("ok") else 1


def cmd_tasks(args):
    agent, _ = build_agent()
    rows = agent.memory.list_tasks()
    if not rows:
        print("No scheduled tasks.")
    for row in rows:
        when = {"every": "every %s min" % row["spec"], "daily": "daily at %s" % row["spec"]}.get(row["kind"], "once")
        print("%s %s  %s  %s" % (bold("#%d" % row["id"]), when, dim("next " + row["next_run"]), row["goal"]))
    return 0


def build_parser():
    parser = argparse.ArgumentParser(prog="local_bot", description="Your local AI employee.")
    sub = parser.add_subparsers(dest="command")

    run = sub.add_parser("run", help="give the agent a goal")
    run.add_argument("goal")
    run.add_argument("--offline", action="store_true", help="use the local model only")
    run.add_argument("--provider", help="force one brain: anthropic | openai | ollama")
    run.add_argument("--max-steps", type=int, dest="max_steps")
    run.add_argument("--quiet", action="store_true", help="hide per-step output")
    run.add_argument("--yes", action="store_true",
                     help="auto-approve everything except hard-denied actions")
    run.set_defaults(func=cmd_run)

    start = sub.add_parser("start", help="turn JARVIS on: service + GUI, stays on until `stop`")
    start.add_argument("--no-gui", action="store_true", help="do not open the window")
    start.add_argument("--no-service", action="store_true", help="run once without the login/restart service")
    start.set_defaults(func=cmd_start)
    sub.add_parser("stop", help="turn JARVIS off (and stop it coming back at login)").set_defaults(func=cmd_stop)
    sub.add_parser("restart", help="restart the service").set_defaults(func=cmd_restart)
    sub.add_parser("status", help="is JARVIS running?").set_defaults(func=cmd_status)
    ev = sub.add_parser("eval", help="score Ollama models on this bot's real tasks")
    ev.add_argument("--model", action="append", help="model name (repeatable)")
    ev.add_argument("--ctx", type=int, help="num_ctx to test with")
    ev.set_defaults(func=cmd_eval)
    mb = sub.add_parser("model", help="build a custom Ollama model from models/Modelfile.<name>")
    mb.add_argument("name", nargs="?", default="jarvis")
    mb.set_defaults(func=cmd_model)
    sub.add_parser("app", help="(re)build the native JARVIS.app").set_defaults(func=cmd_app)
    sub.add_parser("gui", help="open the JARVIS window").set_defaults(func=cmd_gui)
    sub.add_parser("serve", help="run in the foreground (used by the service)").set_defaults(func=cmd_serve)
    sub.add_parser("tasks", help="list scheduled tasks").set_defaults(func=cmd_tasks)
    ask = sub.add_parser("ask", help="talk to JARVIS from the terminal")
    ask.add_argument("text", nargs="+")
    ask.add_argument("--silent", action="store_true", help="do not speak the reply")
    ask.set_defaults(func=cmd_ask)

    sub.add_parser("doctor", help="check the environment").set_defaults(func=cmd_doctor)
    sub.add_parser("tools", help="list registered tools").set_defaults(func=cmd_tools)
    sub.add_parser("approvals", help="list actions waiting for approval").set_defaults(func=cmd_approvals)

    approve = sub.add_parser("approve", help="run a queued action")
    approve.add_argument("id", type=int)
    approve.set_defaults(func=cmd_approve)

    deny = sub.add_parser("deny", help="reject a queued action")
    deny.add_argument("id", type=int)
    deny.set_defaults(func=cmd_deny)

    history = sub.add_parser("history", help="recent runs")
    history.add_argument("--limit", type=int, default=15)
    history.set_defaults(func=cmd_history)

    audit = sub.add_parser("audit", help="tail the audit log")
    audit.add_argument("--limit", type=int, default=25)
    audit.set_defaults(func=cmd_audit)

    remember = sub.add_parser("remember", help="store a durable fact")
    remember.add_argument("key")
    remember.add_argument("value")
    remember.set_defaults(func=cmd_remember)

    recall = sub.add_parser("recall", help="read stored facts")
    recall.add_argument("key", nargs="?")
    recall.set_defaults(func=cmd_recall)
    return parser


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    # Bare goal: `local_bot "do the thing"` behaves as `local_bot run "do the thing"`
    # Leading flags work too: `local_bot --offline "do the thing"`.
    if argv and argv[0] not in COMMANDS and argv[0] not in ("-h", "--help"):
        argv.insert(0, "run")
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 1
    try:
        return args.func(args)
    except LocalBotError as exc:
        print(red("error: %s" % exc))
        return 1
    except KeyboardInterrupt:
        print("\ninterrupted")
        return 130
    except Exception as exc:  # never dump a raw traceback at the user
        if os.environ.get("LOCAL_BOT_DEBUG"):
            raise
        print(red("unexpected error: %s: %s" % (type(exc).__name__, exc)))
        print(dim("re-run with LOCAL_BOT_DEBUG=1 for the full traceback"))
        return 1


if __name__ == "__main__":
    sys.exit(main())
