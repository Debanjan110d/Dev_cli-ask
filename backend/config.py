"""Environment-based configuration and provider registry loader."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

BACKEND_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BACKEND_DIR.parent
DEFAULT_PROVIDERS_FILE = BACKEND_DIR / "providers.json"


def _load_env_file() -> None:
    """Load local .env file if present without overriding real environment variables."""
    env_path = PROJECT_ROOT / ".env"
    if env_path.is_file():
        load_dotenv(env_path, override=False)


def _parse_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_int(value: str | None, default: int, minimum: int = 1) -> int:
    if value is None or not value.strip():
        return default
    try:
        parsed = int(value.strip())
    except ValueError:
        return default
    return max(parsed, minimum)


@dataclass(frozen=True)
class ProviderSpec:
    """Static definition of a free-tier AI provider from providers.json."""

    id: str
    display_name: str
    enabled: bool
    priority: int
    free_only: bool
    model: str
    fallback_models: list[str]
    env_key: str
    model_env: str
    quota_reset: str
    limits_note: str
    docs_url: str
    privacy_note: str
    account_env: str | None = None
    default_cooldown_daily_seconds: int = 3600
    default_cooldown_minute_seconds: int = 60


@dataclass(frozen=True)
class BackendSettings:
    """Runtime settings for the ASK CLI backend service."""

    password_hash: str
    token_secret: str
    token_ttl_seconds: int = 3600
    require_https: bool = False
    trust_proxy_headers: bool = False
    max_request_bytes: int = 65536
    max_question_chars: int = 16000
    max_messages: int = 20
    max_total_chars: int = 32000
    login_rate_limit: int = 5
    login_rate_window_seconds: int = 60
    query_rate_limit: int = 30
    query_rate_window_seconds: int = 60
    provider_timeout_seconds: float = 45.0
    knowledge_enabled: bool = True
    knowledge_timeout_seconds: float = 4.0
    knowledge_min_confidence: float = 0.65
    cache_max_entries: int = 500
    cache_ttl_seconds: int = 21600
    provider_order_override: list[str] = field(default_factory=list)
    log_level: str = "INFO"
    providers_file: Path = DEFAULT_PROVIDERS_FILE
    system_prompt: str = (
        "You are ASK CLI, a concise, accurate, technical command-line assistant. "
        "Respond in clear Markdown. Preserve code indentation and include complete "
        "implementations when asked."
    )
    provider_specs: list[ProviderSpec] = field(default_factory=list)


def load_provider_registry(path: Path = DEFAULT_PROVIDERS_FILE) -> tuple[str, list[ProviderSpec]]:
    """Read provider definitions and system prompt from providers.json."""
    raw: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    system_prompt = str(raw.get("system_prompt") or "").strip()
    specs: list[ProviderSpec] = []
    for item in raw.get("providers", []):
        if not item.get("free_only", False):
            # Hard safeguard: never load non-free provider entries.
            continue
        specs.append(
            ProviderSpec(
                id=str(item["id"]),
                display_name=str(item["display_name"]),
                enabled=bool(item.get("enabled", True)),
                priority=int(item.get("priority", 100)),
                free_only=True,
                model=str(item["model"]),
                fallback_models=[str(m) for m in item.get("fallback_models", [])],
                env_key=str(item["env_key"]),
                model_env=str(item["model_env"]),
                quota_reset=str(item.get("quota_reset", "Unknown")),
                limits_note=str(item.get("limits_note", "")),
                docs_url=str(item.get("docs_url", "")),
                privacy_note=str(item.get("privacy_note", "")),
                account_env=str(item["account_env"]) if item.get("account_env") else None,
                default_cooldown_daily_seconds=int(
                    item.get("default_cooldown_daily_seconds", 3600)
                ),
                default_cooldown_minute_seconds=int(
                    item.get("default_cooldown_minute_seconds", 60)
                ),
            )
        )
    specs.sort(key=lambda s: s.priority)
    return system_prompt, specs


def load_settings(providers_file: Path = DEFAULT_PROVIDERS_FILE) -> BackendSettings:
    """Construct BackendSettings from environment variables and providers.json."""
    _load_env_file()
    system_prompt, specs = load_provider_registry(providers_file)
    order_raw = os.getenv("ASK_PROVIDER_ORDER", "")
    provider_order = [p.strip().lower() for p in order_raw.split(",") if p.strip()]
    timeout_raw = os.getenv("ASK_PROVIDER_TIMEOUT_SECONDS", "45")
    try:
        provider_timeout = max(5.0, min(120.0, float(timeout_raw)))
    except ValueError:
        provider_timeout = 45.0

    knowledge_timeout_raw = os.getenv("ASK_KNOWLEDGE_TIMEOUT_SECONDS", "4")
    try:
        knowledge_timeout = max(1.0, min(15.0, float(knowledge_timeout_raw)))
    except ValueError:
        knowledge_timeout = 4.0

    knowledge_conf_raw = os.getenv("ASK_KNOWLEDGE_MIN_CONFIDENCE", "0.65")
    try:
        knowledge_min_conf = max(0.3, min(1.0, float(knowledge_conf_raw)))
    except ValueError:
        knowledge_min_conf = 0.65

    return BackendSettings(
        password_hash=os.getenv("ASK_PASSWORD_HASH", "").strip(),
        token_secret=os.getenv("ASK_TOKEN_SECRET", "").strip(),
        token_ttl_seconds=_parse_int(os.getenv("ASK_TOKEN_TTL_SECONDS"), 3600, minimum=60),
        require_https=_parse_bool(os.getenv("ASK_REQUIRE_HTTPS"), False),
        trust_proxy_headers=_parse_bool(os.getenv("ASK_TRUST_PROXY_HEADERS"), False),
        max_request_bytes=_parse_int(os.getenv("ASK_MAX_REQUEST_BYTES"), 65536, minimum=1024),
        login_rate_limit=_parse_int(os.getenv("ASK_LOGIN_RATE_LIMIT"), 5, minimum=1),
        login_rate_window_seconds=_parse_int(
            os.getenv("ASK_LOGIN_RATE_WINDOW_SECONDS"), 60, minimum=10
        ),
        query_rate_limit=_parse_int(os.getenv("ASK_QUERY_RATE_LIMIT"), 30, minimum=1),
        query_rate_window_seconds=_parse_int(
            os.getenv("ASK_QUERY_RATE_WINDOW_SECONDS"), 60, minimum=10
        ),
        provider_timeout_seconds=provider_timeout,
        knowledge_enabled=_parse_bool(os.getenv("ASK_KNOWLEDGE_ENABLED"), True),
        knowledge_timeout_seconds=knowledge_timeout,
        knowledge_min_confidence=knowledge_min_conf,
        cache_max_entries=_parse_int(os.getenv("ASK_CACHE_MAX_ENTRIES"), 500, minimum=1),
        cache_ttl_seconds=_parse_int(os.getenv("ASK_CACHE_TTL_SECONDS"), 21600, minimum=60),
        provider_order_override=provider_order,
        log_level=os.getenv("ASK_LOG_LEVEL", "INFO").strip() or "INFO",
        providers_file=providers_file,
        system_prompt=system_prompt
        or "You are ASK CLI, a concise, accurate, technical command-line assistant.",
        provider_specs=specs,
    )
