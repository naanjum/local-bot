"""Tool registry.

A tool is a plain Python function decorated with @tool. The decorator records a
JSON schema the model can read, a risk tier the policy engine enforces, and
whether the tool needs network access (so the router can hide it when offline).
"""
from __future__ import annotations

import inspect
import json
from dataclasses import dataclass, field

from .errors import ToolError
from .policy import ALLOW, APPROVE, DENY

_PY_TO_JSON = {
    str: "string", int: "integer", float: "number", bool: "boolean",
    list: "array", dict: "object",
}


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict
    func: object
    tier: str = APPROVE
    needs_network: bool = False
    tags: list = field(default_factory=list)

    def schema(self) -> dict:
        return {"name": self.name, "description": self.description, "parameters": self.parameters}

    def __call__(self, **kwargs):
        return self.func(**kwargs)


class Registry:
    def __init__(self):
        self._tools = {}

    def register(self, tool: Tool):
        if tool.name in self._tools:
            raise ToolError("tool %r is already registered" % tool.name)
        self._tools[tool.name] = tool
        return tool

    def tool(self, name=None, description="", tier=APPROVE, needs_network=False,
             tags=None, params=None):
        """Decorator. `params` is an optional explicit JSON-schema properties dict;
        when omitted it is inferred from the signature and type hints."""

        def wrap(func):
            tool_name = name or func.__name__
            doc = description or (inspect.getdoc(func) or "").strip()
            schema = params if params is not None else _infer_params(func)
            self.register(Tool(
                name=tool_name, description=doc, parameters=schema, func=func,
                tier=tier, needs_network=needs_network, tags=list(tags or []),
            ))
            return func

        return wrap

    def get(self, name: str) -> Tool:
        if name not in self._tools:
            raise ToolError("unknown tool %r. Available: %s" % (name, ", ".join(sorted(self._tools))))
        return self._tools[name]

    def names(self) -> list:
        return sorted(self._tools)

    def all(self) -> list:
        return [self._tools[n] for n in self.names()]

    def schemas(self, include_network: bool = True) -> list:
        return [t.schema() for t in self.all() if include_network or not t.needs_network]

    def invoke(self, name: str, arguments: dict):
        tool = self.get(name)
        if not isinstance(arguments, dict):
            raise ToolError("arguments for %s must be an object, got %r" % (name, type(arguments).__name__))
        signature = inspect.signature(tool.func)
        accepted = set(signature.parameters)
        unexpected = set(arguments) - accepted
        if unexpected and not any(
            p.kind is inspect.Parameter.VAR_KEYWORD for p in signature.parameters.values()
        ):
            raise ToolError("%s does not accept %s. Accepts: %s" % (
                name, ", ".join(sorted(unexpected)), ", ".join(sorted(accepted)) or "no arguments"))
        for param_name, param in signature.parameters.items():
            if param.default is inspect.Parameter.empty and param_name not in arguments:
                if param.kind not in (inspect.Parameter.VAR_KEYWORD, inspect.Parameter.VAR_POSITIONAL):
                    raise ToolError("%s requires the %r argument" % (name, param_name))
        return tool.func(**arguments)


def _infer_params(func) -> dict:
    """Build a JSON schema from the signature. Type hints drive the types;
    the docstring is NOT parsed, so pass `params=` when you need descriptions."""
    properties, required = {}, []
    hints = getattr(func, "__annotations__", {}) or {}
    for param_name, param in inspect.signature(func).parameters.items():
        if param.kind in (inspect.Parameter.VAR_KEYWORD, inspect.Parameter.VAR_POSITIONAL):
            continue
        hint = hints.get(param_name, str)
        json_type = _PY_TO_JSON.get(hint, "string")
        properties[param_name] = {"type": json_type}
        if param.default is inspect.Parameter.empty:
            required.append(param_name)
    return {"type": "object", "properties": properties, "required": required}


def result_to_text(value, limit: int = 12000) -> str:
    """Normalize any tool return value into text for the model."""
    if value is None:
        return "ok (no output)"
    if isinstance(value, str):
        text = value
    else:
        try:
            text = json.dumps(value, indent=2, default=str, ensure_ascii=False)
        except (TypeError, ValueError):
            text = str(value)
    if len(text) > limit:
        head = text[: limit // 2]
        tail = text[-limit // 2:]
        return "%s\n...<%d characters omitted>...\n%s" % (head, len(text) - limit, tail)
    return text


registry = Registry()
tool = registry.tool
__all__ = ["Registry", "Tool", "registry", "tool", "result_to_text", "ALLOW", "APPROVE", "DENY"]
