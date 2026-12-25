"""Tests for free AI provider adapters, quota detection, and fallback routing."""

from __future__ import annotations

import json

import httpx
import pytest

from backend.config import load_provider_registry
from backend.providers import (
    ChatMessage,
    CloudflareProvider,
    GeminiProvider,
    GroqProvider,
    OpenRouterProvider,
    ProviderError,
    QuotaKind,
)
from backend.router import ALL_QUOTAS_EXHAUSTED_MESSAGE, AllQuotasExhaustedError, ProviderRouter, RoutingError


def _spec_by_id(provider_id: str):
    _, specs = load_provider_registry()
    for s in specs:
        if s.id == provider_id:
            return s
    raise AssertionError(f"Spec not found: {provider_id}")


async def test_gemini_adapter_sends_header_key_not_query_param():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["api_key_header"] = request.headers.get("x-goog-api-key")
        body = {
            "candidates": [{"content": {"parts": [{"text": "Gemini reply"}]}}]
        }
        return httpx.Response(200, json=body)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = GeminiProvider(
            _spec_by_id("gemini"), api_key="gem-secret", model="gemini-2.5-flash", client=client
        )
        result = await provider.generate_answer(
            [ChatMessage("system", "Be concise."), ChatMessage("user", "Hi")]
        )
    assert result.answer == "Gemini reply"
    assert "gem-secret" not in captured["url"]
    assert captured["api_key_header"] == "gem-secret"


async def test_openrouter_refuses_non_free_model():
    spec = _spec_by_id("openrouter")
    provider = OpenRouterProvider(spec, api_key="sk-or-test", model="openai/gpt-4o")
    assert provider.is_configured is False
    with pytest.raises(ProviderError) as exc_info:
        await provider.generate_answer([ChatMessage("user", "Hello")], model_override="openai/gpt-4o")
    assert exc_info.value.quota_kind == QuotaKind.PAYMENT_REQUIRED


async def test_openrouter_allows_free_router_and_free_suffix():
    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        assert payload["model"] == "openrouter/free"
        return httpx.Response(
            200,
            json={"model": "openrouter/free", "choices": [{"message": {"content": "OR reply"}}]},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = OpenRouterProvider(
            _spec_by_id("openrouter"), api_key="sk-or-test", model="openrouter/free", client=client
        )
        result = await provider.generate_answer([ChatMessage("user", "Hi")])
    assert result.answer == "OR reply"


async def test_cloudflare_adapter_uses_account_endpoint():
    captured_url = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_url.append(str(request.url))
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "CF reply"}}]},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = CloudflareProvider(
            _spec_by_id("cloudflare"),
            api_key="cf-token",
            model="@cf/meta/llama-3.1-8b-instruct",
            account_id="acct123",
            client=client,
        )
        result = await provider.generate_answer([ChatMessage("user", "Hi")])
    assert result.answer == "CF reply"
    assert "/accounts/acct123/ai/v1/chat/completions" in captured_url[0]


async def test_router_falls_back_on_daily_quota_exhaustion():
    def gemini_429(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429,
            json={"error": {"status": "RESOURCE_EXHAUSTED", "message": "Quota exceeded per day"}},
        )

    def groq_ok(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"model": "openai/gpt-oss-120b", "choices": [{"message": {"content": "From Groq"}}]},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(gemini_429)) as c1, httpx.AsyncClient(
        transport=httpx.MockTransport(groq_ok)
    ) as c2:
        gemini = GeminiProvider(_spec_by_id("gemini"), api_key="k1", model="gemini-2.5-flash", client=c1)
        groq = GroqProvider(_spec_by_id("groq"), api_key="k2", model="openai/gpt-oss-120b", client=c2)
        router = ProviderRouter([gemini, groq])
        result = await router.generate_answer([ChatMessage("user", "Explain BFS")])

    assert result.provider_id == "groq"
    assert result.answer == "From Groq"
    assert gemini.is_in_cooldown() is True


async def test_router_reports_all_quotas_exhausted_exact_message():
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"error": {"message": "Rate limit exceeded per day"}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        gemini = GeminiProvider(_spec_by_id("gemini"), api_key="k1", model="gemini-2.5-flash", client=client)
        groq = GroqProvider(_spec_by_id("groq"), api_key="k2", model="openai/gpt-oss-120b", client=client)
        router = ProviderRouter([gemini, groq])
        with pytest.raises(AllQuotasExhaustedError) as exc_info:
            await router.generate_answer([ChatMessage("user", "Hello")])

    assert exc_info.value.message == ALL_QUOTAS_EXHAUSTED_MESSAGE
    assert exc_info.value.status_code == 429


async def test_router_handles_timeout_and_invalid_json_with_fallback():
    def timeout_handler(_: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    def bad_json_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="not-valid-json{{{")

    def ok_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"choices": [{"message": {"content": "Recovered"}}]}
        )

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(timeout_handler)) as c1,
        httpx.AsyncClient(transport=httpx.MockTransport(bad_json_handler)) as c2,
        httpx.AsyncClient(transport=httpx.MockTransport(ok_handler)) as c3,
    ):
        p1 = GeminiProvider(_spec_by_id("gemini"), api_key="k1", model="gemini-2.5-flash", client=c1)
        p2 = GroqProvider(_spec_by_id("groq"), api_key="k2", model="openai/gpt-oss-120b", client=c2)
        p3 = OpenRouterProvider(
            _spec_by_id("openrouter"), api_key="k3", model="openrouter/free", client=c3
        )
        router = ProviderRouter([p1, p2, p3], max_transient_retries=0)
        result = await router.generate_answer([ChatMessage("user", "Test")])

    assert result.provider_id == "openrouter"
    assert result.answer == "Recovered"


async def test_router_reports_unconfigured_providers():
    router = ProviderRouter([GeminiProvider(_spec_by_id("gemini"), api_key="", model="gemini-2.5-flash")])
    with pytest.raises(RoutingError) as exc_info:
        await router.generate_answer([ChatMessage("user", "Hi")])
    assert exc_info.value.status_code == 503
