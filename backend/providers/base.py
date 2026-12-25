"""Common provider adapter interface, quota classification, and helpers."""

from __future__ import annotations

import abc
import time
from dataclasses import dataclass
from enum import Enum
from typing import Any, Mapping

import httpx

from backend.config import ProviderSpec


class QuotaKind(str, Enum):
    """Classification of provider errors to drive safe fallback decisions."""

    NONE = "none"
    RATE_LIMIT_MINUTE = "rate_limit_minute"
    QUOTA_EXHAUSTED_DAILY = "quota_exhausted_daily"
    PAYMENT_REQUIRED = "payment_required"
    AUTH_ERROR = "auth_error"
    TIMEOUT = "timeout"
    TRANSIENT = "transient"
    INVALID_RESPONSE = "invalid_response"
    BAD_REQUEST = "bad_request"


@dataclass(frozen=True)
class ChatMessage:
    """Single message turn passed to a provider adapter."""

    role: str  # "system" | "user" | "assistant"
    content: str


@dataclass(frozen=True)
class ProviderResult:
    """Successful response from a free-tier AI provider."""

    provider_id: str
    model: str
    answer: str
    latency_ms: int


class ProviderError(Exception):
    """Structured error raised by a provider adapter (never contains API keys)."""

    def __init__(
        self,
        provider_id: str,
        message: str,
        quota_kind: QuotaKind = QuotaKind.TRANSIENT,
        status_code: int | None = None,
        retry_after_seconds: int | None = None,
    ) -> None:
        super().__init__(message)
        self.provider_id = provider_id
        self.message = message
        self.quota_kind = quota_kind
        self.status_code = status_code
        self.retry_after_seconds = retry_after_seconds


def parse_retry_after(headers: Mapping[str, str]) -> int | None:
    """Extract an integer Retry-After delay (in seconds), clamped safely."""
    raw = headers.get("retry-after") or headers.get("Retry-After")
    if not raw:
        return None
    try:
        seconds = int(float(raw.strip()))
    except ValueError:
        return None
    return max(1, min(seconds, 86400))


def classify_message_for_daily_quota(text: str) -> bool:
    """Heuristically distinguish daily/monthly exhaustion from per-minute limits."""
    lower = text.lower()
    daily_markers = (
        "per day",
        "perday",
        "daily",
        "requests per day",
        "tokens per day",
        "rpd",
        "tpd",
        "neurons",
        "quota exceeded",
        "exhausted your capacity",
        "limit: 0",
        "insufficient_quota",
    )
    return any(marker in lower for marker in daily_markers)


class BaseProvider(abc.ABC):
    """Abstract base class implemented by every free-tier AI provider adapter."""

    def __init__(
        self,
        spec: ProviderSpec,
        api_key: str,
        model: str,
        timeout_seconds: float = 45.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.spec = spec
        self._api_key = api_key.strip()
        self.model = model.strip()
        self.timeout_seconds = timeout_seconds
        self._client = client

        # Runtime cooldown state (never persisted; resets on restart)
        self._cooldown_until: float = 0.0
        self._last_error_kind: QuotaKind = QuotaKind.NONE
        self._last_error_message: str = ""
        self._last_checked_at: float | None = None

    @property
    def id(self) -> str:
        return self.spec.id

    @property
    def is_configured(self) -> bool:
        return bool(self.spec.enabled and self._api_key and self.model)

    def is_in_cooldown(self, now: float | None = None) -> bool:
        current = time.monotonic() if now is None else now
        return current < self._cooldown_until

    def set_cooldown(self, seconds: int, kind: QuotaKind, message: str) -> None:
        now = time.monotonic()
        self._cooldown_until = max(self._cooldown_until, now + max(1, seconds))
        self._last_error_kind = kind
        self._last_error_message = message[:240]
        self._last_checked_at = time.time()

    def clear_error(self) -> None:
        self._cooldown_until = 0.0
        self._last_error_kind = QuotaKind.NONE
        self._last_error_message = ""
        self._last_checked_at = time.time()

    @abc.abstractmethod
    async def generate_answer(
        self,
        messages: list[ChatMessage],
        model_override: str | None = None,
    ) -> ProviderResult:
        """Send chat messages to the provider and return a normalized ProviderResult."""

    def check_provider_error(
        self,
        status_code: int,
        body_text: str,
        headers: Mapping[str, str],
    ) -> ProviderError:
        """Inspect an HTTP error response and return a structured ProviderError."""
        retry_after = parse_retry_after(headers)
        short_body = body_text[:500].strip()

        if status_code == 402:
            return ProviderError(
                self.id,
                f"{self.spec.display_name} requires payment or credits (disabled for free-only mode).",
                quota_kind=QuotaKind.PAYMENT_REQUIRED,
                status_code=status_code,
            )
        if status_code in (401, 403):
            return ProviderError(
                self.id,
                f"{self.spec.display_name} authentication failed.",
                quota_kind=QuotaKind.AUTH_ERROR,
                status_code=status_code,
            )
        if status_code == 429:
            kind = self.classify_quota_error(status_code, short_body, retry_after)
            msg = (
                f"{self.spec.display_name} daily free quota exhausted."
                if kind == QuotaKind.QUOTA_EXHAUSTED_DAILY
                else f"{self.spec.display_name} rate limit reached."
            )
            return ProviderError(
                self.id,
                msg,
                quota_kind=kind,
                status_code=status_code,
                retry_after_seconds=retry_after,
            )
        if status_code in (408, 504):
            return ProviderError(
                self.id,
                f"{self.spec.display_name} request timed out.",
                quota_kind=QuotaKind.TIMEOUT,
                status_code=status_code,
            )
        if 500 <= status_code < 600:
            return ProviderError(
                self.id,
                f"{self.spec.display_name} is temporarily unavailable (HTTP {status_code}).",
                quota_kind=QuotaKind.TRANSIENT,
                status_code=status_code,
            )
        return ProviderError(
            self.id,
            f"{self.spec.display_name} rejected the request (HTTP {status_code}).",
            quota_kind=QuotaKind.BAD_REQUEST,
            status_code=status_code,
        )

    def classify_quota_error(
        self,
        status_code: int,
        body_text: str,
        retry_after_seconds: int | None = None,
    ) -> QuotaKind:
        """Classify whether an error represents daily exhaustion vs a short rate limit."""
        if status_code == 402:
            return QuotaKind.PAYMENT_REQUIRED
        if retry_after_seconds is not None and retry_after_seconds >= 300:
            return QuotaKind.QUOTA_EXHAUSTED_DAILY
        if classify_message_for_daily_quota(body_text):
            return QuotaKind.QUOTA_EXHAUSTED_DAILY
        if status_code == 429:
            return QuotaKind.RATE_LIMIT_MINUTE
        return QuotaKind.TRANSIENT

    def get_provider_status(self) -> dict[str, Any]:
        """Return safe, non-secret status metadata for /providers/status."""
        now = time.monotonic()
        cooldown_remaining = max(0, int(self._cooldown_until - now))
        if not self.spec.enabled:
            state = "disabled"
        elif not self.is_configured:
            state = "unconfigured"
        elif cooldown_remaining > 0:
            state = "cooldown"
        else:
            state = "ready"

        return {
            "id": self.id,
            "display_name": self.spec.display_name,
            "priority": self.spec.priority,
            "free_only": True,
            "configured": self.is_configured,
            "state": state,
            "model": self.model,
            "quota_reset": self.spec.quota_reset,
            "cooldown_seconds_remaining": cooldown_remaining,
            "last_error_kind": self._last_error_kind.value,
            "docs_url": self.spec.docs_url,
        }

    async def _post_json(
        self,
        url: str,
        headers: dict[str, str],
        payload: dict[str, Any],
    ) -> httpx.Response:
        """Execute a JSON POST using an injected AsyncClient or a short-lived client."""
        try:
            if self._client is not None:
                return await self._client.post(
                    url,
                    headers=headers,
                    json=payload,
                    timeout=self.timeout_seconds,
                )
            async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                return await client.post(url, headers=headers, json=payload)
        except httpx.TimeoutException as exc:
            raise ProviderError(
                self.id,
                f"{self.spec.display_name} request timed out.",
                quota_kind=QuotaKind.TIMEOUT,
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(
                self.id,
                f"{self.spec.display_name} connection failed.",
                quota_kind=QuotaKind.TRANSIENT,
            ) from exc

    def _parse_openai_compatible_response(
        self,
        response: httpx.Response,
        model: str,
        started_at: float,
    ) -> ProviderResult:
        """Shared parser for OpenAI-compatible /chat/completions providers."""
        if response.status_code != 200:
            raise self.check_provider_error(
                response.status_code, response.text, response.headers
            )
        try:
            data = response.json()
        except ValueError as exc:
            raise ProviderError(
                self.id,
                f"{self.spec.display_name} returned invalid JSON.",
                quota_kind=QuotaKind.INVALID_RESPONSE,
            ) from exc

        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise ProviderError(
                self.id,
                f"{self.spec.display_name} returned an empty response.",
                quota_kind=QuotaKind.INVALID_RESPONSE,
            )
        message = choices[0].get("message") if isinstance(choices[0], dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str) or not content.strip():
            raise ProviderError(
                self.id,
                f"{self.spec.display_name} returned empty message content.",
                quota_kind=QuotaKind.INVALID_RESPONSE,
            )
        latency_ms = int((time.monotonic() - started_at) * 1000)
        return ProviderResult(
            provider_id=self.id,
            model=str(data.get("model") or model),
            answer=content.strip(),
            latency_ms=latency_ms,
        )
