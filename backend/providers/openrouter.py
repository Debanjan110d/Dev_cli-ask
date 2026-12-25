"""OpenRouter free-model provider adapter.

Strictly enforces that ONLY `openrouter/free` or model IDs ending in `:free`
can be requested, so the backend can never accidentally incur paid usage.
"""

from __future__ import annotations

import time

from backend.providers.base import (
    BaseProvider,
    ChatMessage,
    ProviderError,
    ProviderResult,
    QuotaKind,
)

OPENROUTER_CHAT_URL = "https://openrouter.ai/api/v1/chat/completions"


def is_free_openrouter_model(model: str) -> bool:
    """Return True strictly for OpenRouter's free router or `:free` models."""
    normalized = model.strip()
    return normalized == "openrouter/free" or normalized.endswith(":free")


class OpenRouterProvider(BaseProvider):
    """Adapter for OpenRouter free models only."""

    @property
    def is_configured(self) -> bool:
        return super().is_configured and is_free_openrouter_model(self.model)

    async def generate_answer(
        self,
        messages: list[ChatMessage],
        model_override: str | None = None,
    ) -> ProviderResult:
        model = (model_override or self.model).strip()
        if not is_free_openrouter_model(model):
            raise ProviderError(
                self.id,
                "Refused non-free OpenRouter model; only openrouter/free or ':free' models are allowed.",
                quota_kind=QuotaKind.PAYMENT_REQUIRED,
            )
        if not self.is_configured:
            raise ProviderError(
                self.id,
                "OpenRouter provider is not configured.",
                quota_kind=QuotaKind.AUTH_ERROR,
            )

        payload = {
            "model": model,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
        }
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self._api_key}",
            "X-Title": "ASK CLI",
        }

        started_at = time.monotonic()
        response = await self._post_json(OPENROUTER_CHAT_URL, headers, payload)
        return self._parse_openai_compatible_response(response, model, started_at)
