"""Ollama provider for fully-offline operation.

Local models vary in how well they do native tool calling, so this provider
accepts BOTH shapes: the native `tool_calls` field that /api/chat returns for
models that support it, and a <tool_call>{...}</tool_call> text block for models
that do not. The text protocol is described to the model in the system prompt
only when native support has not been confirmed for the running model.
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
import uuid

from .base import Provider, Reply, ToolCall, post_json

TOOL_BLOCK = re.compile(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", re.S)

TEXT_PROTOCOL = """When you need a tool, reply with ONLY this block and nothing else:
<tool_call>{"name": "tool_name", "arguments": {"arg": "value"}}</tool_call>
Call one tool at a time and wait for its result. When the task is done, reply with
plain text and no tool_call block."""


def extract_json_calls(text: str, tool_names) -> list:
    """Some local models print the call as bare JSON ({"name": "write_file",
    "arguments": {...}}) instead of using the tool_calls field. Accept that, but only
    for a known tool name, so ordinary JSON in an answer is never executed."""
    names = set(tool_names or [])
    calls, decoder, index = [], json.JSONDecoder(), 0
    while True:
        index = text.find("{", index)
        if index < 0:
            return calls
        try:
            obj, end = decoder.raw_decode(text, index)
        except ValueError:
            index += 1
            continue
        index = end
        if isinstance(obj, dict) and obj.get("name") in names and isinstance(
                obj.get("arguments", obj.get("parameters", {})), dict):
            calls.append(ToolCall(id=uuid.uuid4().hex[:8], name=obj["name"],
                                  arguments=obj.get("arguments", obj.get("parameters", {}))))


class OllamaProvider(Provider):
    name = "ollama"

    def __init__(self, host: str = "http://localhost:11434", model: str = "qwen2.5:14b",
                 max_tokens: int = 4096, temperature: float = 0.2, timeout: int = 300,
                 num_ctx: int = None):
        self.host = host.rstrip("/")
        self.model = model
        self.max_tokens = max_tokens
        self.temperature = temperature
        self.timeout = timeout
        self.num_ctx = num_ctx
        self._native_tools = None  # None = unknown, True/False once observed

    def describe(self) -> str:
        return "ollama:%s" % self.model

    def available(self) -> bool:
        """Ollama is available when the local daemon answers. Cheap check, short timeout."""
        try:
            with urllib.request.urlopen(self.host + "/api/tags", timeout=3) as response:
                json.loads(response.read().decode("utf-8"))
            return True
        except Exception:
            return False

    def installed_models(self) -> list:
        try:
            with urllib.request.urlopen(self.host + "/api/tags", timeout=5) as response:
                data = json.loads(response.read().decode("utf-8"))
            return [m.get("name") for m in data.get("models") or [] if m.get("name")]
        except Exception:
            return []

    def _to_api(self, messages: list, system: str = None, tools: list = None) -> list:
        out = []
        if system:
            preamble = system
            if tools and self._native_tools is not True:
                catalog = "\n".join(
                    "- %s(%s): %s" % (
                        t["name"],
                        ", ".join((t.get("parameters") or {}).get("properties", {}).keys()),
                        (t.get("description") or "").split("\n")[0],
                    ) for t in tools
                )
                preamble = "%s\n\nAvailable tools:\n%s\n\n%s" % (system, catalog, TEXT_PROTOCOL)
            out.append({"role": "system", "content": preamble})
        for message in messages:
            role = message.get("role")
            if role == "tool":
                out.append({"role": "tool", "content": message.get("content") or ""})
            elif role == "assistant":
                content = message.get("content") or ""
                for call in message.get("tool_calls") or []:
                    content += "\n<tool_call>%s</tool_call>" % json.dumps(
                        {"name": call["name"], "arguments": call.get("arguments") or {}})
                out.append({"role": "assistant", "content": content.strip() or "(thinking)"})
            else:
                out.append({"role": "user", "content": message.get("content") or ""})
        return out

    def _detect_native(self):
        """Ask Ollama whether this model advertises native tool support, so we do not
        also bolt a text-protocol catalog onto the prompt (it confuses capable models)."""
        try:
            data = post_json(self.host + "/api/show", {"model": self.model}, timeout=10)
            caps = data.get("capabilities")
            if isinstance(caps, list):
                self._native_tools = "tools" in caps
        except Exception:
            pass   # unknown stays None: both protocols are offered

    def chat(self, messages: list, tools: list = None, system: str = None) -> Reply:
        if tools and self._native_tools is None:
            self._detect_native()
        payload = {
            "model": self.model,
            "messages": self._to_api(messages, system, tools),
            "stream": False,
            "options": {"temperature": self.temperature, "num_predict": self.max_tokens},
        }
        if self.num_ctx:
            payload["options"]["num_ctx"] = int(self.num_ctx)
        if tools and self._native_tools is not False:
            payload["tools"] = [{
                "type": "function",
                "function": {
                    "name": t["name"],
                    "description": t.get("description") or "",
                    "parameters": t.get("parameters") or {"type": "object", "properties": {}},
                },
            } for t in tools]

        data = post_json(self.host + "/api/chat", payload, timeout=self.timeout)
        message = data.get("message") or {}
        calls = []

        native = message.get("tool_calls") or []
        if native:
            self._native_tools = True
            for call in native:
                function = call.get("function") or {}
                arguments = function.get("arguments")
                if isinstance(arguments, str):
                    try:
                        arguments = json.loads(arguments)
                    except ValueError:
                        arguments = {"_unparsed": arguments}
                calls.append(ToolCall(
                    id=call.get("id") or uuid.uuid4().hex[:8],
                    name=function.get("name") or "",
                    arguments=arguments or {},
                ))

        text = message.get("content") or ""
        if not calls:
            for match in TOOL_BLOCK.finditer(text):
                try:
                    parsed = json.loads(match.group(1))
                except ValueError:
                    continue
                name = parsed.get("name") or parsed.get("tool")
                if not name:
                    continue
                calls.append(ToolCall(
                    id=uuid.uuid4().hex[:8],
                    name=name,
                    arguments=parsed.get("arguments") or parsed.get("args") or {},
                ))
            if calls:
                self._native_tools = False
                text = TOOL_BLOCK.sub("", text).strip()

        if not calls and tools:
            calls = extract_json_calls(text, [t["name"] for t in tools])
            if calls:
                text = ""
        return Reply(text=text.strip(), tool_calls=calls, provider=self.name,
                     model=self.model, raw=data)
