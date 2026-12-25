"""Shared pytest fixtures with strict isolation from user config and real APIs."""

from __future__ import annotations

import secrets
from pathlib import Path

import pytest

from backend.auth import hash_password
from backend.config import BackendSettings, load_provider_registry

TEST_PASSWORD = "correct-horse-battery-staple"
TEST_PASSWORD_HASH = hash_password(TEST_PASSWORD)
TEST_TOKEN_SECRET = secrets.token_urlsafe(48)


@pytest.fixture
def isolated_cli_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Isolate ASK CLI local state and disable OS keyring during tests."""
    home = tmp_path / "ask_cli_home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ASK_CLI_HOME", str(home))
    monkeypatch.setenv("ASK_CLI_DISABLE_KEYRING", "1")
    monkeypatch.delenv("ASK_BACKEND_URL", raising=False)
    monkeypatch.delenv("ASK_MAX_TERMINAL_CHARS", raising=False)
    monkeypatch.delenv("ASK_MAX_TERMINAL_LINES", raising=False)
    return home


@pytest.fixture
def backend_settings() -> BackendSettings:
    """Deterministic backend settings using a fast local Argon2id test hash."""
    system_prompt, specs = load_provider_registry()
    return BackendSettings(
        password_hash=TEST_PASSWORD_HASH,
        token_secret=TEST_TOKEN_SECRET,
        token_ttl_seconds=300,
        require_https=False,
        trust_proxy_headers=False,
        max_request_bytes=4096,
        login_rate_limit=3,
        login_rate_window_seconds=60,
        query_rate_limit=10,
        query_rate_window_seconds=60,
        provider_timeout_seconds=10.0,
        system_prompt=system_prompt,
        provider_specs=specs,
    )
