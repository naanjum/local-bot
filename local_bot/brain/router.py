"""Hybrid brain router: strongest configured provider first, local model as the
offline fallback. A provider that raises BrainNetworkError is skipped and the
next one is tried; a provider with no credentials is never tried at all."""
from __future__ import annotations

from ..errors import BrainNetworkError, BrainUnavailable
from .anthropic import AnthropicProvider
from .base import Reply
from .ollama import OllamaProvider
from .openai import OpenAIProvider

BUILDERS = {
    "anthropic": AnthropicProvider,
    "openai": OpenAIProvider,
    "ollama": OllamaProvider,
}


def build_provider(kind: str, settings) -> object:
    config = dict(settings.get("brain.%s" % kind, {}) or {})
    config.setdefault("temperature", settings.get("brain.temperature", 0.2))
    builder = BUILDERS.get(kind)
    if builder is None:
        raise BrainUnavailable("unknown brain provider %r" % kind)
    return builder(**config)


class Router:
    def __init__(self, providers: list, audit=None):
        """providers: ordered list of Provider instances (strongest first)."""
        self.providers = list(providers)
        self.audit = audit
        self.last_used = None

    @classmethod
    def from_settings(cls, settings, audit=None, offline: bool = False, only: str = None):
        chain = settings.get("brain.chain") or ["ollama"]
        if only:
            chain = [only]
        elif offline:
            chain = [name for name in chain if name == "ollama"] or ["ollama"]
        providers = []
        for name in chain:
            try:
                providers.append(build_provider(name, settings))
            except (BrainUnavailable, TypeError):
                continue
        return cls(providers, audit=audit)

    def status(self) -> list:
        """[(describe, available)] for every provider in the chain."""
        return [(p.describe(), p.available()) for p in self.providers]

    def chat(self, messages: list, tools: list = None, system: str = None) -> Reply:
        attempted, failures = [], []
        for provider in self.providers:
            if not provider.available():
                failures.append("%s: not configured or not running" % provider.describe())
                continue
            attempted.append(provider.describe())
            try:
                reply = provider.chat(messages, tools=tools, system=system)
            except BrainNetworkError as exc:
                failures.append("%s: %s" % (provider.describe(), exc))
                if self.audit:
                    self.audit.write("brain_fallback", provider=provider.describe(), error=str(exc))
                continue
            except BrainUnavailable as exc:
                failures.append("%s: %s" % (provider.describe(), exc))
                continue
            self.last_used = provider.describe()
            return reply
        raise BrainNetworkError(
            "no brain could answer. Tried: %s\n%s" % (
                ", ".join(attempted) or "none",
                "\n".join("  - " + f for f in failures) or "  - no providers configured",
            ))
