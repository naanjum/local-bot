"""Exception types shared across the runtime."""


class LocalBotError(Exception):
    """Base class for all runtime errors."""


class ConfigError(LocalBotError):
    """Configuration is missing or malformed."""


class BrainUnavailable(LocalBotError):
    """A brain provider cannot be used at all (no key, not installed)."""


class BrainNetworkError(LocalBotError):
    """A brain provider was reachable in principle but the call failed in a way
    that another provider might survive (offline, timeout, 5xx, rate limit)."""


class ToolError(LocalBotError):
    """A tool failed. The message is returned to the model so it can adapt."""


class PolicyDenied(LocalBotError):
    """Policy forbids this action outright."""
