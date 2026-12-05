"""Provider-neutral message and reply types, plus a tiny JSON-over-HTTP helper.

Deliberately stdlib-only (urllib) so the core runtime needs no pip installs.
"""
from __future__ import annotations

import json
import socket
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from ..errors import BrainNetworkError, BrainUnavailable

# Errors that mean "try the next provider" rather than "this request is wrong".
RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504, 529}


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict


@dataclass
class Reply:
    text: str = ""
    tool_calls: list = field(default_factory=list)
    provider: str = ""
    model: str = ""
    raw: dict = field(default_factory=dict)

    @property
    def wants_tools(self) -> bool:
        return bool(self.tool_calls)


def ssl_context():
    """TLS context that works on python.org / Homebrew Pythons, which ship without
    a CA bundle and otherwise fail with CERTIFICATE_VERIFY_FAILED. Tries certifi,
    then the macOS system bundle. Verification is never disabled."""
    import ssl
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        pass
    context = ssl.create_default_context()
    if not (ssl.get_default_verify_paths().cafile and
            __import__("os").path.exists(ssl.get_default_verify_paths().cafile)):
        for candidate in ("/etc/ssl/cert.pem", "/opt/homebrew/etc/ca-certificates/cert.pem",
                          "/usr/local/etc/openssl/cert.pem"):
            try:
                context.load_verify_locations(cafile=candidate)
                break
            except (OSError, ssl.SSLError):
                continue
    return context


def post_json(url: str, payload: dict, headers: dict = None, timeout: int = 180) -> dict:
    """POST JSON, return parsed JSON. Raises BrainNetworkError for anything a
    different provider could plausibly survive."""
    body = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(url, data=body, method="POST")
    request.add_header("Content-Type", "application/json")
    for key, value in (headers or {}).items():
        request.add_header(key, value)
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=ssl_context()) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "ignore")[:600]
        except Exception:
            pass
        if exc.code in RETRYABLE_STATUS:
            raise BrainNetworkError("%s returned HTTP %s: %s" % (url, exc.code, detail)) from exc
        if exc.code in (401, 403):
            raise BrainUnavailable("%s rejected the credentials (HTTP %s): %s" % (url, exc.code, detail)) from exc
        raise BrainNetworkError("%s returned HTTP %s: %s" % (url, exc.code, detail)) from exc
    except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError, OSError) as exc:
        raise BrainNetworkError("could not reach %s: %s" % (url, exc)) from exc
    except ValueError as exc:
        raise BrainNetworkError("%s returned invalid JSON: %s" % (url, exc)) from exc


class Provider:
    """Interface every brain provider implements."""

    name = "base"

    def available(self) -> bool:
        """True if this provider is configured enough to try (key present, etc.)."""
        raise NotImplementedError

    def chat(self, messages: list, tools: list = None, system: str = None) -> Reply:
        """messages: canonical dicts with role in user|assistant|tool.
        tools: list of {name, description, parameters}. Returns a Reply."""
        raise NotImplementedError

    def describe(self) -> str:
        return self.name
