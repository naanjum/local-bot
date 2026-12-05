"""The JARVIS daemon: a loopback-only HTTP server that serves the GUI and API.

Security model (this process can run shell commands, so it is locked down):
- binds 127.0.0.1 only, never a network interface
- every API call needs a random token (~/.local_bot/ui_token, chmod 600)
- Host header must be loopback (blocks DNS rebinding); a browser Origin must match
"""
from __future__ import annotations

import json
import os
import queue
import secrets
import signal
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .config import HOME_DIR, load_settings
from .engine import Engine

TOKEN_FILE = HOME_DIR / "ui_token"
GUI_DIR = Path(__file__).resolve().parent / "gui"
MAX_BODY = 64 * 1024


def load_token(create: bool = True) -> str:
    if TOKEN_FILE.exists():
        return TOKEN_FILE.read_text().strip()
    if not create:
        return ""
    HOME_DIR.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(32)
    fd = os.open(str(TOKEN_FILE), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(token)
    return token


def make_handler(engine: Engine, token: str, port: int):
    allowed_hosts = {"127.0.0.1:%d" % port, "localhost:%d" % port}

    class Handler(BaseHTTPRequestHandler):
        server_version = "JARVIS"
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # keep launchd logs quiet
            pass

        # -- helpers
        def _send(self, code, body, ctype="application/json", extra=None):
            data = body if isinstance(body, bytes) else (
                body.encode("utf-8") if isinstance(body, str) else json.dumps(body).encode("utf-8"))
            self.send_response(code)
            self.send_header("Content-Type", ctype + ("; charset=utf-8" if ctype.startswith("text") or ctype == "application/json" else ""))
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            for key, value in (extra or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(data)

        def _host_ok(self) -> bool:
            return (self.headers.get("Host") or "") in allowed_hosts

        def _origin_ok(self) -> bool:
            origin = self.headers.get("Origin")
            if not origin:
                return True
            return origin.replace("http://", "") in allowed_hosts

        def _authed(self, query=None) -> bool:
            supplied = self.headers.get("X-Token") or (query or {}).get("t", [""])[0]
            return bool(supplied) and secrets.compare_digest(supplied.encode("utf-8", "replace"), token.encode())

        def _body(self) -> dict:
            length = int(self.headers.get("Content-Length") or 0)
            if length < 0 or length > MAX_BODY:
                raise ValueError("body too large")
            raw = self.rfile.read(length) if length else b"{}"
            data = json.loads(raw.decode("utf-8") or "{}")
            if not isinstance(data, dict):
                raise ValueError("body must be a JSON object")
            return data

        # -- routes
        def do_GET(self):
            url = urlparse(self.path)
            query = parse_qs(url.query)
            if not self._host_ok():
                return self._send(403, {"error": "bad host"})
            if url.path == "/api/health":
                return self._send(200, {"ok": True, "name": "jarvis", "pid": os.getpid()})
            if url.path in ("/", "/index.html"):
                page = (GUI_DIR / "index.html").read_text(encoding="utf-8").replace("__TOKEN__", token)
                return self._send(200, page, "text/html",
                                  {"Content-Security-Policy": "default-src 'self' 'unsafe-inline'; frame-ancestors 'none'; connect-src 'self'; img-src 'self' data:"})
            if not self._authed(query):
                return self._send(401, {"error": "unauthorized"})
            if url.path == "/api/state":
                return self._send(200, engine.status())
            if url.path == "/api/events":
                return self._stream()
            return self._send(404, {"error": "not found"})

        def do_POST(self):
            url = urlparse(self.path)
            if not (self._host_ok() and self._origin_ok()):
                return self._send(403, {"error": "forbidden"})
            if not self._authed():
                return self._send(401, {"error": "unauthorized"})
            try:
                body = self._body()
            except (ValueError, json.JSONDecodeError) as exc:
                return self._send(400, {"error": str(exc)})
            if url.path == "/api/command":
                text = str(body.get("text", ""))[:4000]
                source = "voice" if body.get("source") == "voice" else "text"
                speak = bool(body.get("speak", True))
                if body.get("wait"):
                    return self._send(200, engine.handle(text, source, speak))
                threading.Thread(target=engine.handle, args=(text, source, speak), daemon=True).start()
                return self._send(202, {"accepted": True})
            if url.path in ("/api/approve", "/api/deny"):
                try:
                    number = int(body.get("id"))
                except (TypeError, ValueError):
                    return self._send(400, {"error": "id required"})
                result = engine.resolve_approval(number, approve=url.path.endswith("approve"))
                engine.bus.publish({"type": "reply", "text": result["reply"], "status": "done", "pending": 0})
                return self._send(200, result)
            if url.path == "/api/stop_speaking":
                from . import voice
                voice.stop_speaking()
                engine.set_state("idle")
                return self._send(200, {"ok": True})
            return self._send(404, {"error": "not found"})

        def _stream(self):
            q = engine.bus.subscribe()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            try:
                for event in list(engine.bus.backlog):
                    self.wfile.write(("data: %s\n\n" % json.dumps(event)).encode())
                self.wfile.write(("data: %s\n\n" % json.dumps({"type": "state", "state": engine.state})).encode())
                self.wfile.flush()
                while True:
                    try:
                        event = q.get(timeout=15)
                        self.wfile.write(("data: %s\n\n" % json.dumps(event)).encode())
                    except queue.Empty:
                        self.wfile.write(b": keep-alive\n\n")
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                engine.bus.unsubscribe(q)

    return Handler


def serve(settings=None, engine: Engine = None, announce: bool = True) -> int:
    settings = settings or load_settings()
    cfg = settings.get("jarvis", {}) or {}
    host, port = "127.0.0.1", int(cfg.get("port", 7777))     # host is not configurable on purpose
    engine = engine or Engine(settings)
    token = load_token()
    try:
        httpd = ThreadingHTTPServer((host, port), make_handler(engine, token, port))
    except OSError as exc:
        print("cannot listen on %s:%d (%s). Is JARVIS already running? Try: local_bot status" % (host, port, exc),
              file=sys.stderr)
        from .service import health
        return 0 if health() else 2   # already running: exit cleanly so launchd does not respawn-loop
    httpd.daemon_threads = True
    engine.start_background()

    def shutdown(*_):
        engine.stop()
        threading.Thread(target=httpd.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)

    print("JARVIS online at http://%s:%d (pid %d)" % (host, port, os.getpid()), flush=True)
    if announce and cfg.get("speak", True) and not os.environ.get("LOCAL_BOT_QUIET"):
        engine.say("JARVIS online.")
    httpd.serve_forever()
    return 0
