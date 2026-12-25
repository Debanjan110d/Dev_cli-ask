"""Google Gemini API (Google AI Studio) free-tier provider adapter."""

from __future__ import annotations

import time
from typing import Any, Mapping

from backend.providers.base import (
    BaseProvider,
    ChatMessage,
    ProviderError,
    ProviderResult,
    QuotaKind,
)

GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/models"


class GeminiProvider(BaseProvider):
    """Adapter for the Gemini REST generateContent endpoint.

    Passes the API key in the `x-goog-api-key` header (never in the query string)
    so keys cannot accidentally appear in HTTP request URL logs.
    """

    async def generate_answer(
        self,
        messages: list[ChatMessage],
        model_override: str | None = None,
    ) -> ProviderResult:
        model = (model_override or self.model).strip()
        if not self.is_configured:
            raise ProviderError(
                self.id,
                "Google Gemini provider is not configured.",
                quota_kind=QuotaKind.AUTH_ERROR,
            )

        system_parts: list[dict[str, str]] = []
        contents: list[dict[str, Any]] = []
        for msg in messages:
            if msg.role == "system":
                system_parts.append({"text": msg.content})
            elif msg.role == "assistant":
                contents.append({"role": "model", "parts": [{"text": msg.content}]})
            else:
                contents.append({"role": "user", "parts": [{"text": msg.content}]})

        payload: dict[str, Any] = {"contents": contents}
        if system_parts:
            payload["systemInstruction"] = {"parts": system_parts}

        url = f"{GEMINI_BASE_URL}/{model}:generateContent"
        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": self._api_key,
        }

        started_at = time.monotonic()
        response = await self._post_json(url, headers, payload)

        if response.status_code != 200:
            raise self.check_provider_error(
                response.status_code, response.text, response.headers
            )

        try:
            data = response.json()
        except ValueError as exc:
            raise ProviderError(
                self.id,
                "Google Gemini returned invalid JSON.",
                quota_kind=QuotaKind.INVALID_RESPONSE,
            ) from exc

        candidates = data.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            raise ProviderError(
                self.id,
                "Google Gemini returned no candidates.",
                quota_kind=QuotaKind.INVALID_RESPONSE,
            )

        content = candidates[0].get("content") if isinstance(candidates[0], dict) else None
        parts = content.get("parts") if isinstance(content, dict) else None
        if not isinstance(parts, list):
            raise ProviderError(
                self.id,
                "Google Gemini returned a malformed response.",
                quota_kind=QuotaKind.INVALID_RESPONSE,
            )

        text_chunks = [
            str(part["text"])
            for part in parts
            if isinstance(part, dict) and isinstance(part.get("text"), str)
        ]
        answer = "\n".join(text_chunks).strip()
        if not answer:
            raise ProviderError(
                self.id,
                "Google Gemini returned an empty answer.",
                quota_kind=QuotaKind.INVALID_RESPONSE,
            )

        latency_ms = int((time.monotonic() - started_at) * 1000)
        return ProviderResult(
            provider_id=self.id,
            model=model,
            answer=answer,
            latency_ms=latency_ms,
        )

    def check_provider_error(
        self,
        status_code: int,
        body_text: str,
        headers: Mapping[str, str],
    ) -> ProviderError:
        """Handle Gemini's RESOURCE_EXHAUSTED error structure cleanly."""
        if status_code == 429 or "RESOURCE_EXHAUSTED" in body_text:
            return super().check_provider_error(429, body_text, headers)
        return super().check_provider_error(status_code, body_text, headers)
