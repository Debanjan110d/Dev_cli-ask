"""Cloudflare Workers AI free-tier provider adapter (OpenAI-compatible endpoint)."""

from __future__ import annotations

import time

import httpx

from backend.config import ProviderSpec
from backend.providers.base import (
    BaseProvider,
    ChatMessage,
    ProviderError,
    ProviderResult,
    QuotaKind,
)

CLOUDFLARE_API_BASE = "https://api.cloudflare.com/client/v4/accounts"


class CloudflareProvider(BaseProvider):
    """Adapter for Cloudflare Workers AI (10,000 free Neurons/day)."""

    def __init__(
        self,
        spec: ProviderSpec,
        api_key: str,
        model: str,
        account_id: str,
        timeout_seconds: float = 45.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        super().__init__(spec, api_key, model, timeout_seconds=timeout_seconds, client=client)
        self._account_id = account_id.strip()

    @property
    def is_configured(self) -> bool:
        return bool(super().is_configured and self._account_id)

    async def generate_answer(
        self,
        messages: list[ChatMessage],
        model_override: str | None = None,
    ) -> ProviderResult:
        model = (model_override or self.model).strip()
        if not self.is_configured:
            raise ProviderError(
                self.id,
                "Cloudflare Workers AI provider is not configured.",
                quota_kind=QuotaKind.AUTH_ERROR,
            )

        url = f"{CLOUDFLARE_API_BASE}/{self._account_id}/ai/v1/chat/completions"
        payload = {
            "model": model,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
        }
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self._api_key}",
        }

        started_at = time.monotonic()
        response = await self._post_json(url, headers, payload)
        return self._parse_openai_compatible_response(response, model, started_at)
