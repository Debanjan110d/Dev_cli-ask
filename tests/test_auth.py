"""Tests for backend authentication, tokens, revocation, throttling, and security."""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from backend.auth import AuthError, TokenManager, hash_password, verify_password
from backend.knowledge import KnowledgeRetriever
from backend.logging_utils import redact_sensitive
from backend.main import create_app
from backend.providers.base import BaseProvider, ChatMessage, ProviderResult
from backend.router import ProviderRouter
from tests.conftest import TEST_PASSWORD, TEST_PASSWORD_HASH, TEST_TOKEN_SECRET


class _StubProvider(BaseProvider):
    async def generate_answer(
        self, messages: list[ChatMessage], model_override: str | None = None
    ) -> ProviderResult:
        return ProviderResult(
            provider_id=self.id,
            model=model_override or self.model,
            answer="Stub answer",
            latency_ms=12,
        )


class _NoopRetriever(KnowledgeRetriever):
    async def retrieve(self, subject: str):
        return None


def _make_stub_app(backend_settings):
    spec = backend_settings.provider_specs[0]
    provider = _StubProvider(spec=spec, api_key="test-secret-key-value", model=spec.model)
    router = ProviderRouter([provider], system_prompt=backend_settings.system_prompt)
    return create_app(
        settings=backend_settings,
        router=router,
        knowledge_retriever=_NoopRetriever(),
    )


def test_argon2id_hash_and_verify():
    pw = "SuperSecret!123"
    hashed = hash_password(pw)
    assert hashed.startswith("$argon2id$")
    assert verify_password(pw, hashed) is True
    assert verify_password("wrong-password", hashed) is False
    assert verify_password("", hashed) is False


def test_token_expiry_revocation_and_password_rotation():
    mgr = TokenManager(TEST_TOKEN_SECRET, TEST_PASSWORD_HASH, ttl_seconds=60)
    token, expires_in = mgr.issue_token(now=1000)
    assert expires_in == 60

    claims = mgr.verify_token(token, now=1030)
    assert claims.exp == 1060

    with pytest.raises(AuthError):
        mgr.verify_token(token, now=1061)

    mgr.revoke_token(claims, now=1030)
    with pytest.raises(AuthError):
        mgr.verify_token(token, now=1031)

    # Rotating the backend password invalidates all existing tokens immediately.
    new_hash = hash_password("new-owner-password")
    rotated_mgr = TokenManager(TEST_TOKEN_SECRET, new_hash, ttl_seconds=60)
    fresh_token, _ = mgr.issue_token(now=2000)
    with pytest.raises(AuthError):
        rotated_mgr.verify_token(fresh_token, now=2005)


def test_backend_login_ask_logout_flow(backend_settings):
    app = _make_stub_app(backend_settings)
    with TestClient(app) as client:
        # Unauthenticated /ask rejected.
        assert client.post("/ask", json={"question": "Hello"}).status_code == 401

        # Health endpoint exposes no secrets.
        health = client.get("/health")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"
        assert "test-secret-key-value" not in health.text

        # Wrong password rejected.
        bad = client.post("/auth/login", json={"password": "wrong"})
        assert bad.status_code == 401

        # Valid login issues bearer token.
        ok = client.post("/auth/login", json={"password": TEST_PASSWORD})
        assert ok.status_code == 200
        token = ok.json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}

        # Authenticated /providers/status never leaks API keys.
        status_resp = client.get("/providers/status", headers=headers)
        assert status_resp.status_code == 200
        assert "test-secret-key-value" not in status_resp.text

        # Authenticated /ask succeeds.
        ask_resp = client.post("/ask", json={"question": "Explain recursion"}, headers=headers)
        assert ask_resp.status_code == 200
        assert ask_resp.json()["answer"] == "Stub answer"

        # Logout revokes the token.
        out = client.post("/auth/logout", headers=headers)
        assert out.status_code == 200
        assert client.post("/ask", json={"question": "Again"}, headers=headers).status_code == 401


def test_backend_login_rate_limiting(backend_settings):
    app = _make_stub_app(backend_settings)
    with TestClient(app) as client:
        for _ in range(backend_settings.login_rate_limit):
            resp = client.post("/auth/login", json={"password": "wrong"})
            assert resp.status_code == 401
        throttled = client.post("/auth/login", json={"password": "wrong"})
        assert throttled.status_code == 429
        assert "Retry-After" in throttled.headers


def test_backend_rejects_oversized_payload(backend_settings):
    app = _make_stub_app(backend_settings)
    with TestClient(app) as client:
        big_payload = {"question": "a" * (backend_settings.max_request_bytes + 100)}
        resp = client.post("/ask", json=big_payload)
        assert resp.status_code == 413


def test_backend_requires_https_when_enabled(backend_settings):
    https_settings = backend_settings.__class__(
        **{**backend_settings.__dict__, "require_https": True}
    )
    app = _make_stub_app(https_settings)
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        assert client.post("/auth/login", json={"password": TEST_PASSWORD}).status_code == 403
        ok = client.post(
            "/auth/login",
            json={"password": TEST_PASSWORD},
            headers={"x-forwarded-proto": "https"},
        )
        assert ok.status_code == 200


def test_secret_redaction():
    raw = "Authorization: Bearer v1.abc.def key=AIza123456789012345678901234 gsk_1234567890123456789012345"
    cleaned = redact_sensitive(raw)
    assert "v1.abc.def" not in cleaned
    assert "AIza123456789012345678901234" not in cleaned
    assert "gsk_1234567890123456789012345" not in cleaned
    assert "[REDACTED" in cleaned
