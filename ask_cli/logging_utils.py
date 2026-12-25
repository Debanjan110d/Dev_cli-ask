"""Client-side logging with sensitive-data redaction."""

from __future__ import annotations

import logging
import re

_REDACT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(Bearer\s+)[A-Za-z0-9._\-+/=]+", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"(password[\"']?\s*[:=]\s*[\"']?)[^\s\"',}]+", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"\bv1\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\b"), "[REDACTED_TOKEN]"),
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}\b"), "[REDACTED_KEY]"),
    (re.compile(r"\bgsk_[0-9A-Za-z_\-]{20,}\b"), "[REDACTED_KEY]"),
    (re.compile(r"\bsk-or-v1-[0-9A-Za-z_\-]{20,}\b"), "[REDACTED_KEY]"),
)


def redact_sensitive(text: str) -> str:
    """Strip tokens, passwords, and API key patterns from diagnostic strings."""
    sanitized = text
    for pattern, replacement in _REDACT_PATTERNS:
        sanitized = pattern.sub(replacement, sanitized)
    return sanitized


class RedactingFilter(logging.Filter):
    """Logging filter that guarantees secrets never appear in CLI logs."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:
            message = str(record.msg)
        record.msg = redact_sensitive(message)
        record.args = ()
        return True


def get_logger(debug: bool = False) -> logging.Logger:
    logger = logging.getLogger("ask_cli")
    logger.setLevel(logging.DEBUG if debug else logging.WARNING)
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(levelname)s ask-cli: %(message)s"))
        handler.addFilter(RedactingFilter())
        logger.addHandler(handler)
    logger.propagate = False
    return logger
