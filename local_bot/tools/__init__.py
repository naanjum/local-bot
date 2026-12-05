"""Importing this package registers every built-in tool on the shared registry."""
from . import system  # noqa: F401

OPTIONAL_MODULES = ["mac", "web", "assistant", "schedule", "gmail", "github", "organize", "phd"]


def load_optional(verbose: bool = False) -> dict:
    """Import tool modules that depend on optional packages or later milestones.
    A module that cannot import is reported, never fatal."""
    import importlib
    status = {}
    for name in OPTIONAL_MODULES:
        try:
            importlib.import_module("local_bot.tools.%s" % name)
            status[name] = "loaded"
        except ImportError as exc:
            status[name] = "unavailable: %s" % exc
        except Exception as exc:  # a broken module must not stop the agent
            status[name] = "error: %s: %s" % (type(exc).__name__, exc)
        if verbose:
            print("  tools.%-10s %s" % (name, status[name]))
    return status
