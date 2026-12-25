"""Groq API free-tier provider adapter (OpenAI-compatible endpoint)."""

from __future__ import annotations

import time

from backend.providers.base import (
    BaseProvider,
    ChatMessage,
    ProviderError,
    ProviderResult,
    QuotaKind,
)

GROQ_CHAT_URL = "https://api.groq.com/openai/v1/chat/completions"


class GroqProvider(BaseProvider):
    """Adapter for Groq's free-tier OpenAI-compatible chat completions endpoint."""

    async def generate_answer(
        self,
        messages: list[ChatMessage],
        model_override: str | None = None,
    ) -> ProviderResult:
        model = (model_override or self.model).strip()
        if not self.is_configured:
            raise ProviderError(
                self.id,
                "Groq provider is not configured.",
                quota_kind=QuotaKind.AUTH_ERROR,
            )

        payload = {
            "model": model,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
        }
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self._api_key}",
        }

        started_at = time.monotonic()
        response = await self._post_json(GROQ_CHAT_URL, headers, payload)
        return self._parse_openai_compatible_response(response, model, started_at)
