"""Bounded in-memory TTL cache for public factual answers.

Stores normalized SHA-256 query digests incorporating language and routing
version (never raw questions) and enforces strict LRU eviction and TTL
expiration. Never used for coding, debugging, custom implementations, or
multi-turn conversation responses.
"""

from __future__ import annotations

import hashlib
import re
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass

DEFAULT_CACHE_MAX_ENTRIES = 500
DEFAULT_CACHE_TTL_SECONDS = 6 * 3600  # 6 hours
DEFAULT_CACHE_LANGUAGE = "en"
ROUTING_VERSION = "v2"

_WS_RE = re.compile(r"\s+")
_EDGE_PUNCT_RE = re.compile(r"^[\s?!.,;:\"'()\[\]]+|[\s?!.,;:\"'()\[\]]+$")


def normalize_cache_key(
    question: str,
    *,
    language: str = DEFAULT_CACHE_LANGUAGE,
    routing_version: str = ROUTING_VERSION,
) -> str:
    """Return a deterministic SHA-256 digest of a normalized factual query."""
    lowered = question.lower().strip()
    collapsed = _WS_RE.sub(" ", lowered)
    stripped = _EDGE_PUNCT_RE.sub("", collapsed)
    composite = f"{routing_version}|{language.lower().strip()}|{stripped}"
    return hashlib.sha256(composite.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class CachedAnswer:
    """Cached non-private factual response payload."""

    answer: str
    source: str
    provider: str
    model: str
    expires_at: float


class AnswerTTLCache:
    """Thread-safe bounded LRU + TTL cache for public factual lookups."""

    def __init__(
        self,
        max_entries: int = DEFAULT_CACHE_MAX_ENTRIES,
        ttl_seconds: int = DEFAULT_CACHE_TTL_SECONDS,
        routing_version: str = ROUTING_VERSION,
    ) -> None:
        self.max_entries = max(1, max_entries)
        self.ttl_seconds = max(1, ttl_seconds)
        self.routing_version = routing_version
        self._lock = threading.Lock()
        self._store: OrderedDict[str, CachedAnswer] = OrderedDict()
        self._hits = 0
        self._misses = 0

    def get(
        self,
        question: str,
        *,
        language: str = DEFAULT_CACHE_LANGUAGE,
        now: float | None = None,
    ) -> CachedAnswer | None:
        """Return a valid non-expired cache entry or None."""
        key = normalize_cache_key(
            question, language=language, routing_version=self.routing_version
        )
        current = time.monotonic() if now is None else now
        with self._lock:
            entry = self._store.get(key)
            if entry is None:
                self._misses += 1
                return None
            if entry.expires_at <= current:
                del self._store[key]
                self._misses += 1
                return None
            self._store.move_to_end(key)
            self._hits += 1
            return entry

    def set(
        self,
        question: str,
        *,
        answer: str,
        source: str,
        provider: str,
        model: str,
        language: str = DEFAULT_CACHE_LANGUAGE,
        now: float | None = None,
    ) -> None:
        """Insert or refresh a factual answer, evicting expired or oldest entries."""
        if not answer.strip():
            return
        key = normalize_cache_key(
            question, language=language, routing_version=self.routing_version
        )
        current = time.monotonic() if now is None else now
        entry = CachedAnswer(
            answer=answer,
            source=source,
            provider=provider,
            model=model,
            expires_at=current + self.ttl_seconds,
        )
        with self._lock:
            if len(self._store) >= self.max_entries:
                expired_keys = [k for k, v in self._store.items() if v.expires_at <= current]
                for k in expired_keys:
                    del self._store[k]

            if key in self._store:
                self._store.move_to_end(key)
            self._store[key] = entry

            while len(self._store) > self.max_entries:
                self._store.popitem(last=False)

    def invalidate(
        self,
        question: str,
        *,
        language: str = DEFAULT_CACHE_LANGUAGE,
    ) -> bool:
        """Remove a single cached entry safely if present."""
        key = normalize_cache_key(
            question, language=language, routing_version=self.routing_version
        )
        with self._lock:
            return self._store.pop(key, None) is not None

    def clear(self) -> None:
        with self._lock:
            self._store.clear()

    def stats(self, *, now: float | None = None) -> dict[str, int | str]:
        current = time.monotonic() if now is None else now
        with self._lock:
            expired_keys = [k for k, v in self._store.items() if v.expires_at <= current]
            for k in expired_keys:
                del self._store[k]
            return {
                "entries": len(self._store),
                "max_entries": self.max_entries,
                "ttl_seconds": self.ttl_seconds,
                "routing_version": self.routing_version,
                "hits": self._hits,
                "misses": self._misses,
            }
