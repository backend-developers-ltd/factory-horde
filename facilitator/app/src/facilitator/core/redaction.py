"""Removal of secrets from factory-provided text before it is stored, shown to users or logged."""

import re

REDACTED = "[redacted]"

_PROVIDER_KEY = r"(?<![A-Za-z0-9])sk-(?:ant-)?[A-Za-z0-9_-]{16,}"
# Words joined by `-` or `_`, such as package names and URL paths, never form an unbroken run of 32
# letters and digits; keys and other credentials usually do.
_ALPHANUMERIC_RUN = r"(?<![A-Za-z0-9])(?=[A-Za-z0-9]*[0-9])(?=[A-Za-z0-9]*[A-Za-z])[A-Za-z0-9]{32,}(?![A-Za-z0-9])"
_SECRET_PATTERN = re.compile(f"{_PROVIDER_KEY}|{_ALPHANUMERIC_RUN}")


def redact_secrets(text: str, *known_secrets: str) -> str:
    """Replace `known_secrets` verbatim, then provider API keys (`sk-…`, `sk-ant-…`) and long token-like runs.

    Pass the secret a request carried whenever it is at hand: the patterns miss keys of other formats.
    """
    for secret in known_secrets:
        # an empty string would match between every pair of characters
        if secret:
            text = text.replace(secret, REDACTED)
    return _SECRET_PATTERN.sub(REDACTED, text)


def redacted_repr(error: Exception, *known_secrets: str) -> str:
    """`ErrorType('message')` with secrets redacted, for logging an error whose message may come from the runner."""
    # redact before quoting: repr escapes backslashes and control characters, so a key would no longer match
    return f"{type(error).__name__}({redact_secrets(str(error), *known_secrets)!r})"
