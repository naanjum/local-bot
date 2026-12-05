"""Anthropic Messages API provider (native tool calling)."""
from __future__ import annotations

import os
import uuid

from .base import Provider, Reply, ToolCall, post_json

API_URL = "https://api.anthropic.com/v1/messages"
API_VERSION = "2023-06-01"


class AnthropicProvider(Provider):
    name = "anthropic"

    def __init__(self, model: str = "claude-opus-5-5", max_tokens: int = 8192,
                 temperature: float = 0.2, api_key: str = None):
        self.model = model
        self.max_tokens = max_tokens
        self.temperature = temperature
        self.api_key = api_key or os.environ.get("ANTHROPIC_API_KEY", "")

    def available(self) -> bool:
        return bool(self.api_key)

    def describe(self) -> str:
        return "anthropic:%s" % self.model

    def _to_api(self, messages: list) -> list:
        """Translate canonical messages into Anthropic content blocks."""
        out = []
        for message in messages:
            role = message.get("role")
            if role == "tool":
                out.append({"role": "user", "content": [{
                    "type": "tool_result",
                    "tool_use_id": message.get("tool_call_id") or "unknown",
                    "content": message.get("content") or "",
                    "is_error": bool(message.get("is_error")),
                }]})
            elif role == "assistant":
                blocks = []
                if message.get("content"):
                    blocks.append({"type": "text", "text": message["content"]})
                for call in message.get("tool_calls") or []:
                    blocks.append({
                        "type": "tool_use",
                        "id": call["id"],
                        "name": call["name"],
                        "input": call.get("arguments") or {},
                    })
                out.append({"role": "assistant", "content": blocks or [{"type": "text", "text": ""}]})
            else:
                out.append({"role": "user", "content": message.get("content") or ""})
        return out

    def chat(self, messages: list, tools: list = None, system: str = None) -> Reply:
        payload = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "temperature": self.temperature,
            "messages": self._to_api(messages),
        }
        if system:
            payload["system"] = system
        if tools:
            payload["tools"] = [{
                "name": t["name"],
                "description": t.get("description") or "",
                "input_schema": t.get("parameters") or {"type": "object", "properties": {}},
            } for t in tools]

        data = post_json(API_URL, payload, headers={
            "x-api-key": self.api_key,
            "anthropic-version": API_VERSION,
        })

        text_parts, calls = [], []
        for block in data.get("content") or []:
            if block.get("type") == "text":
                text_parts.append(block.get("text") or "")
            elif block.get("type") == "tool_use":
                calls.append(ToolCall(
                    id=block.get("id") or uuid.uuid4().hex[:8],
                    name=block.get("name") or "",
                    arguments=block.get("input") or {},
                ))
        return Reply(text="\n".join(p for p in text_parts if p).strip(), tool_calls=calls,
                     provider=self.name, model=self.model, raw=data)
