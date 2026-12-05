"""OpenAI Chat Completions provider (native tool calling)."""
from __future__ import annotations

import json
import os
import uuid

from .base import Provider, Reply, ToolCall, post_json

API_URL = "https://api.openai.com/v1/chat/completions"


class OpenAIProvider(Provider):
    name = "openai"

    def __init__(self, model: str = "gpt-5.6", max_tokens: int = 8192,
                 temperature: float = 0.2, api_key: str = None, base_url: str = None):
        self.model = model
        self.max_tokens = max_tokens
        self.temperature = temperature
        self.api_key = api_key or os.environ.get("OPENAI_API_KEY", "")
        self.base_url = (base_url or os.environ.get("OPENAI_BASE_URL") or API_URL).rstrip("/")
        if not self.base_url.endswith("/chat/completions"):
            self.base_url = self.base_url + "/chat/completions"

    def available(self) -> bool:
        return bool(self.api_key)

    def describe(self) -> str:
        return "openai:%s" % self.model

    def _to_api(self, messages: list, system: str = None) -> list:
        out = []
        if system:
            out.append({"role": "system", "content": system})
        for message in messages:
            role = message.get("role")
            if role == "tool":
                out.append({
                    "role": "tool",
                    "tool_call_id": message.get("tool_call_id") or "unknown",
                    "content": message.get("content") or "",
                })
            elif role == "assistant" and message.get("tool_calls"):
                out.append({
                    "role": "assistant",
                    "content": message.get("content") or None,
                    "tool_calls": [{
                        "id": call["id"],
                        "type": "function",
                        "function": {
                            "name": call["name"],
                            "arguments": json.dumps(call.get("arguments") or {}),
                        },
                    } for call in message["tool_calls"]],
                })
            else:
                out.append({"role": role or "user", "content": message.get("content") or ""})
        return out

    def chat(self, messages: list, tools: list = None, system: str = None) -> Reply:
        payload = {
            "model": self.model,
            "messages": self._to_api(messages, system),
            "temperature": self.temperature,
            "max_completion_tokens": self.max_tokens,
        }
        if tools:
            payload["tools"] = [{
                "type": "function",
                "function": {
                    "name": t["name"],
                    "description": t.get("description") or "",
                    "parameters": t.get("parameters") or {"type": "object", "properties": {}},
                },
            } for t in tools]

        data = post_json(self.base_url, payload,
                         headers={"Authorization": "Bearer %s" % self.api_key})

        choices = data.get("choices") or [{}]
        message = choices[0].get("message") or {}
        calls = []
        for call in message.get("tool_calls") or []:
            function = call.get("function") or {}
            raw_args = function.get("arguments") or "{}"
            try:
                arguments = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            except ValueError:
                arguments = {"_unparsed": raw_args}
            calls.append(ToolCall(
                id=call.get("id") or uuid.uuid4().hex[:8],
                name=function.get("name") or "",
                arguments=arguments,
            ))
        return Reply(text=(message.get("content") or "").strip(), tool_calls=calls,
                     provider=self.name, model=self.model, raw=data)
