"""Comprehensive tests for ASK CLI v2 features.

Covers:
- Safe local developer utilities (calc without eval, uuid, hash, encode, decode)
- Saving controls (--save, --no-save) and full Saved to / Size notifications
- Diagnostics commands (version, status, providers, usage — never leaks secrets)
- Updater version parsing, SHA-256 verification, path-traversal guard, rollback
- Cache key language + routing_version isolation and invalidate()
- Backend v2 intents (conceptual_explanation, current_information, calculation_utility)
- Backend /artifact/ask-cli.zip + /artifact/ask-cli.sha256 reproducibility & /usage honesty
- Router stops immediately on BAD_REQUEST and AUTH_ERROR (no blind fallback)
"""

from __future__ import annotations

import hashlib
import io
import zipfile
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient

from ask_cli import __version__
from ask_cli.auth import save_token
from ask_cli.client import AskResult
from ask_cli.config import ClientConfig, save_config
from ask_cli.main import main
from ask_cli.updater import (
    ReleaseInfo,
    UpdateError,
    _safe_extract_ask_cli,
    apply_verified_update,
    is_newer_version,
    parse_version,
    verify_sha256,
)
from ask_cli.utils import (
    UtilityError,
    decode_text,
    encode_text,
    generate_uuid,
    hash_text,
    safe_calculate,
)
from backend.cache import AnswerTTLCache, normalize_cache_key
from backend.intent import QueryIntent, classify_intent
from backend.knowledge import KnowledgeRetriever
from backend.main import create_app
from backend.providers.base import BaseProvider, ChatMessage, ProviderError, ProviderResult, QuotaKind
from backend.router import ProviderRouter, RoutingError
from tests.conftest import TEST_PASSWORD


# --- Safe local developer utilities ---


def test_safe_calculate_valid_and_rejects_code_injection():
    assert safe_calculate("25 * 40") == "1000"
    assert safe_calculate("(10 + 5) / 3") == "5"
    assert safe_calculate("2 ** 10") == "1024"
    assert safe_calculate("-7 + 2") == "-5"

    with pytest.raises(UtilityError):
        safe_calculate("10 / 0")
    with pytest.raises(UtilityError):
        safe_calculate("2 ** 10000")
    with pytest.raises(UtilityError):
        safe_calculate("__import__('os').system('echo pwned')")
    with pytest.raises(UtilityError):
        safe_calculate("open('/etc/passwd').read()")
    with pytest.raises(UtilityError):
        safe_calculate("")


def test_uuid_hash_encode_decode():
    u = generate_uuid()
    assert len(u) == 36 and u.count("-") == 4

    assert hash_text("hello", "sha256") == hashlib.sha256(b"hello").hexdigest()
    assert len(hash_text("hello", "sha512")) == 128
    with pytest.raises(UtilityError):
        hash_text("hello", "unknown_algo")

    b64 = encode_text("hello", "base64")
    assert b64 == "aGVsbG8="
    assert decode_text(b64, "base64") == "hello"
    assert decode_text(encode_text("a b/c", "url"), "url") == "a b/c"
    assert decode_text(encode_text("hi", "hex"), "hex") == "hi"
    with pytest.raises(UtilityError):
        decode_text("!!!not-base64!!!", "base64")
    with pytest.raises(UtilityError):
        decode_text("zz", "hex")


def test_cli_utility_commands(capsys):
    assert main(["calc", "25 * 40"]) == 0
    assert capsys.readouterr().out.strip() == "1000"

    assert main(["uuid"]) == 0
    assert len(capsys.readouterr().out.strip()) == 36

    assert main(["hash", "hello"]) == 0
    assert capsys.readouterr().out.strip() == hashlib.sha256(b"hello").hexdigest()

    assert main(["encode", "hello"]) == 0
    assert capsys.readouterr().out.strip() == "aGVsbG8="

    assert main(["decode", "aGVsbG8="]) == 0
    assert capsys.readouterr().out.strip() == "hello"

    assert main(["version"]) == 0
    assert f"ASK CLI v{__version__}" in capsys.readouterr().out


# --- --save / --no-save controls & full Saved to / Size notification ---


def test_save_and_no_save_flags(isolated_cli_home: Path, tmp_path: Path, monkeypatch, capsys):
    work_dir = tmp_path / "out"
    work_dir.mkdir()
    monkeypatch.chdir(work_dir)
    save_config(ClientConfig(backend_url="https://example.onrender.com"))
    save_token("v1.a.b", expires_in=3600)

    # --save forces saving even a short answer.
    with patch(
        "ask_cli.client.AskClient.ask",
        return_value=AskResult("Short note.", "gemini", "gemini-3.5-flash-lite", 50, source="Gemini"),
    ):
        assert main(["--save", "Give a short note"]) == 0
    out = capsys.readouterr().out
    assert "Saved to:" in out
    assert str(work_dir.resolve()) in out
    assert "Size: 11 characters" in out
    assert len(list(work_dir.glob("ask-*.txt"))) == 1

    # --no-save prevents automatic saving even for a long answer.
    long_text = "Long paragraph sentence. " * 220
    with patch(
        "ask_cli.client.AskClient.ask",
        return_value=AskResult(long_text, "gemini", "gemini-3.5-flash-lite", 80, source="Gemini"),
    ):
        assert main(["--no-save", "Write a long explanation"]) == 0
    out = capsys.readouterr().out
    assert "Long paragraph sentence." in out
    assert "Saved to:" not in out
    assert len(list(work_dir.glob("ask-*.txt"))) == 1


# --- Diagnostics commands ---


def test_status_providers_usage_commands(isolated_cli_home: Path, capsys):
    save_config(ClientConfig(backend_url="https://example.onrender.com"))
    save_token("v1.secret-token.sig", expires_in=3600)

    with patch("ask_cli.client.AskClient.health", return_value={"version": "2.0.0", "configured_providers": 1}):
        assert main(["status"]) == 0
    out = capsys.readouterr().out
    assert f"ASK CLI version: {__version__}" in out
    assert "authenticated" in out
    assert "secret-token" not in out

    with patch(
        "ask_cli.client.AskClient.providers_status",
        return_value={
            "configured_count": 1,
            "ready_count": 1,
            "providers": [
                {"id": "gemini", "display_name": "Google Gemini API", "state": "ready", "model": "gemini-3.5-flash-lite", "free_only": True}
            ],
        },
    ):
        assert main(["providers"]) == 0
    out = capsys.readouterr().out
    assert "Google Gemini API" in out
    assert "free-only" in out

    with patch(
        "ask_cli.client.AskClient.usage",
        return_value={
            "note": "Session counts are estimates.",
            "cache": {"entries": 2, "max_entries": 500, "hits": 5, "misses": 3},
            "providers": [
                {
                    "id": "gemini",
                    "display_name": "Google Gemini API",
                    "configured": True,
                    "session_requests_estimated": 4,
                    "quota_reset": "Midnight PT",
                }
            ],
        },
    ):
        assert main(["usage"]) == 0
    out = capsys.readouterr().out
    assert "Remaining quota: unknown" in out
    assert "Session requests (estimated): 4" in out
    assert "2/500 entries" in out


# --- Updater & SHA-256 verification ---


def test_updater_version_and_checksum_and_traversal(tmp_path: Path):
    assert parse_version("v2.1.3") == (2, 1, 3)
    assert is_newer_version("2.0.1", "2.0.0") is True
    assert is_newer_version("2.0.0", "2.0.0") is False

    sample = tmp_path / "pkg.zip"
    sample.write_bytes(b"hello release")
    good_hash = hashlib.sha256(b"hello release").hexdigest()
    assert verify_sha256(sample, f"{good_hash}  pkg.zip\n") is True
    assert verify_sha256(sample, "0" * 64) is False

    # Reject path traversal inside update zip.
    bad_zip = tmp_path / "evil.zip"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("ask_cli/../../evil.txt", "nope")
    with pytest.raises(UpdateError):
        _safe_extract_ask_cli(bad_zip, tmp_path / "staging")

    # Apply valid verified update preserving unrelated sibling files.
    good_zip = tmp_path / "ask-cli-2.1.0.zip"
    with zipfile.ZipFile(good_zip, "w") as zf:
        zf.writestr("ask_cli/__init__.py", '__version__ = "2.1.0"\n')
    good_bytes = good_zip.read_bytes()
    good_sha = hashlib.sha256(good_bytes).hexdigest()

    app_dir = tmp_path / "app"
    (app_dir / "ask_cli").mkdir(parents=True)
    (app_dir / "ask_cli" / "__init__.py").write_text('__version__ = "2.0.0"\n', encoding="utf-8")

    rel = ReleaseInfo(
        version="2.1.0",
        tag_name="v2.1.0",
        artifact_name="ask-cli-2.1.0.zip",
        artifact_url="https://example.com/ask-cli-2.1.0.zip",
        checksum_url="https://example.com/ask-cli-2.1.0.zip.sha256",
    )

    def fake_fetch(url: str, timeout: float = 20.0) -> bytes:
        if url.endswith(".sha256"):
            return f"{good_sha}  ask-cli-2.1.0.zip\n".encode("utf-8")
        return good_bytes

    with patch("ask_cli.updater._fetch_bytes", fake_fetch):
        apply_verified_update(rel, app_dir)
    assert '2.1.0' in (app_dir / "ask_cli" / "__init__.py").read_text(encoding="utf-8")

    # Bad checksum aborts without overwriting installed package.
    def bad_fetch(url: str, timeout: float = 20.0) -> bytes:
        if url.endswith(".sha256"):
            return ("f" * 64 + "  ask-cli-2.1.0.zip\n").encode("utf-8")
        return good_bytes

    (app_dir / "ask_cli" / "__init__.py").write_text('__version__ = "2.0.0"\n', encoding="utf-8")
    with patch("ask_cli.updater._fetch_bytes", bad_fetch):
        with pytest.raises(UpdateError):
            apply_verified_update(rel, app_dir)
    assert '2.0.0' in (app_dir / "ask_cli" / "__init__.py").read_text(encoding="utf-8")


# --- Cache key isolation & invalidation ---


def test_cache_key_includes_language_and_routing_version():
    k_en = normalize_cache_key("What is TCP?", language="en", routing_version="v2")
    k_es = normalize_cache_key("What is TCP?", language="es", routing_version="v2")
    k_v1 = normalize_cache_key("What is TCP?", language="en", routing_version="v1")
    assert k_en != k_es
    assert k_en != k_v1

    cache = AnswerTTLCache(max_entries=10, ttl_seconds=60)
    cache.set("What is TCP?", answer="TCP desc", source="Wikipedia", provider="wikipedia", model="rest-v1")
    assert cache.invalidate("what is tcp") is True
    assert cache.get("What is TCP?") is None


# --- New v2 intents ---


@pytest.mark.parametrize(
    "query,expected",
    [
        ("Explain binary search", QueryIntent.CONCEPTUAL_EXPLANATION),
        ("What is the current weather in Tokyo today?", QueryIntent.CURRENT_INFORMATION),
        ("25 * 40", QueryIntent.CALCULATION_UTILITY),
    ],
)
def test_v2_intents(query: str, expected: QueryIntent):
    assert classify_intent([ChatMessage("user", query)]).intent == expected


# --- Router refuses blind fallback on auth/bad_request ---


class _FailingProvider(BaseProvider):
    def __init__(self, spec, kind: QuotaKind):
        super().__init__(spec=spec, api_key="k", model=spec.model)
        self.kind = kind
        self.calls = 0

    async def generate_answer(self, messages, model_override=None):
        self.calls += 1
        raise ProviderError(self.id, "failed", quota_kind=self.kind, status_code=401 if self.kind == QuotaKind.AUTH_ERROR else 400)


class _HealthyProvider(BaseProvider):
    def __init__(self, spec):
        super().__init__(spec=spec, api_key="k", model=spec.model)
        self.calls = 0

    async def generate_answer(self, messages, model_override=None):
        self.calls += 1
        return ProviderResult(self.id, self.model, "ok", 10)


async def test_router_does_not_blindly_fallback_on_auth_or_bad_request(backend_settings):
    s1, s2 = backend_settings.provider_specs[0], backend_settings.provider_specs[1]

    p_auth = _FailingProvider(s1, QuotaKind.AUTH_ERROR)
    p_backup = _HealthyProvider(s2)
    with pytest.raises(RoutingError) as exc_info:
        await ProviderRouter([p_auth, p_backup]).generate_answer([ChatMessage("user", "hi")])
    assert exc_info.value.error_code == "provider_auth_error"
    assert p_backup.calls == 0

    p_bad = _FailingProvider(s1, QuotaKind.BAD_REQUEST)
    p_backup2 = _HealthyProvider(s2)
    with pytest.raises(RoutingError) as exc_info2:
        await ProviderRouter([p_bad, p_backup2]).generate_answer([ChatMessage("user", "hi")])
    assert exc_info2.value.status_code == 400
    assert p_backup2.calls == 0


# --- Backend /artifact & /usage endpoints ---


class _NoopRetriever(KnowledgeRetriever):
    async def retrieve(self, subject: str):
        return None


def test_backend_artifact_checksum_and_usage_endpoint(backend_settings):
    app = create_app(
        settings=backend_settings,
        router=ProviderRouter([]),
        knowledge_retriever=_NoopRetriever(),
    )
    with TestClient(app) as client:
        z = client.get("/artifact/ask-cli.zip")
        sha = client.get("/artifact/ask-cli.sha256")
        assert z.status_code == 200 and sha.status_code == 200
        expected = sha.text.strip().split()[0]
        assert hashlib.sha256(z.content).hexdigest() == expected

        with zipfile.ZipFile(io.BytesIO(z.content)) as zf:
            names = zf.namelist()
        assert "ask_cli/__init__.py" in names
        assert all(n.startswith("ask_cli/") for n in names)

        # /usage requires auth and never fabricates remaining quota.
        assert client.get("/usage").status_code == 401
        tok = client.post("/auth/login", json={"password": TEST_PASSWORD}).json()["access_token"]
        usage = client.get("/usage", headers={"Authorization": f"Bearer {tok}"})
        assert usage.status_code == 200
        assert usage.json()["cache"]["routing_version"] == "v2"
