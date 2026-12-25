"""Logging configuration with sensitive-data redaction for the backend."""

from __future__ import annotations

import logging
import re

_REDACT_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(Bearer\s+)[A-Za-z0-9._\-+/=]+", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"(x-goog-api-key[\"']?\s*[:=]\s*[\"']?)[^\s\"',}]+", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"(api[_-]?key[\"']?\s*[:=]\s*[\"']?)[^\s\"',}&]+", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"(key=)[^&\s\"']+", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"(password[\"']?\s*[:=]\s*[\"']?)[^\s\"',}]+", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"(\$argon2id\$[^\s\"',}]+)", re.IGNORECASE), "[REDACTED_HASH]"),
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}\b"), "[REDACTED_GEMINI_KEY]"),
    (re.compile(r"\bgsk_[0-9A-Za-z_\-]{20,}\b"), "[REDACTED_GROQ_KEY]"),
    (re.compile(r"\bsk-or-v1-[0-9A-Za-z_\-]{20,}\b"), "[REDACTED_OPENROUTER_KEY]"),
    (re.compile(r"\bv1\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\b"), "[REDACTED_TOKEN]"),
]


def redact_sensitive(text: str) -> str:
    """Replace known credential and secret patterns with redaction markers."""
    sanitized = text
    for pattern, replacement in _REDACT_PATTERNS:
        sanitized = pattern.sub(replacement, sanitized)
    return sanitized


class RedactingFilter(logging.Filter):
    """Logging filter that strips secrets from formatted log messages."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:
            message = str(record.msg)
        record.msg = redact_sensitive(message)
        record.args = ()
        return True


def configure_logging(level: str = "INFO") -> logging.Logger:
    """Configure minimal operational logging with secret redaction."""
    logger = logging.getLogger("ask_cli_backend")
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
        )
        handler.addFilter(RedactingFilter())
        logger.addHandler(handler)
    logger.propagate = False
    return logger
