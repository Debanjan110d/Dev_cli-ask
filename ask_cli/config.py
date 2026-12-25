"""Cross-platform client configuration paths and runtime thresholds."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from urllib.parse import urlparse

from pydantic import BaseModel, Field

APP_NAME = "ask-cli"
DEFAULT_BACKEND_URL = "https://dev-cli-ask.vercel.app"
DEFAULT_MAX_TERMINAL_CHARS = 4000
DEFAULT_MAX_TERMINAL_LINES = 60
DEFAULT_REQUEST_TIMEOUT_SECONDS = 75.0
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def get_config_dir() -> Path:
    """Return the OS-appropriate per-user directory for ASK CLI local state."""
    override = os.getenv("ASK_CLI_HOME", "").strip()
    if override:
        return Path(override).expanduser().resolve()

    if sys.platform == "win32":
        appdata = os.getenv("APPDATA", "").strip()
        base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
        return base / APP_NAME
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_NAME
    xdg = os.getenv("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / APP_NAME


def get_config_file() -> Path:
    return get_config_dir() / "config.json"


def get_credentials_file() -> Path:
    return get_config_dir() / "credentials.json"


def get_manifest_file() -> Path:
    return get_config_dir() / "manifest.json"


def validate_backend_url(url: str) -> str:
    """Normalize and enforce HTTPS for non-loopback backend URLs."""
    cleaned = url.strip().rstrip("/")
    if not cleaned:
        raise ValueError("Backend URL cannot be empty.")
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("https", "http") or not parsed.netloc:
        raise ValueError("Backend URL must be a valid URL starting with https://.")
    host = (parsed.hostname or "").lower()
    if parsed.scheme == "http" and host not in LOOPBACK_HOSTS:
        raise ValueError(
            "Insecure HTTP is only allowed for localhost/loopback development. "
            "Use https:// for remote backends."
        )
    return cleaned


class ClientConfig(BaseModel):
    """Non-secret user configuration stored locally in config.json."""

    backend_url: str = ""
    max_terminal_chars: int = Field(default=DEFAULT_MAX_TERMINAL_CHARS, ge=200, le=50000)
    max_terminal_lines: int = Field(default=DEFAULT_MAX_TERMINAL_LINES, ge=10, le=500)
    request_timeout_seconds: float = Field(
        default=DEFAULT_REQUEST_TIMEOUT_SECONDS, ge=10.0, le=180.0
    )


def _int_env(name: str, default: int, minimum: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return max(minimum, int(raw))
    except ValueError:
        return default


def load_config() -> ClientConfig:
    """Load config.json if present and apply environment variable overrides."""
    path = get_config_file()
    data: dict = {}
    if path.is_file():
        try:
            # utf-8-sig tolerates UTF-8 BOM written by Windows PowerShell 5.1 tools.
            loaded = json.loads(path.read_text(encoding="utf-8-sig"))
            if isinstance(loaded, dict):
                data = loaded
        except (OSError, ValueError):
            data = {}

    cfg = ClientConfig(**data)

    env_url = os.getenv("ASK_BACKEND_URL", "").strip()
    if env_url:
        cfg.backend_url = validate_backend_url(env_url)
    elif cfg.backend_url:
        cfg.backend_url = validate_backend_url(cfg.backend_url)

    cfg.max_terminal_chars = _int_env(
        "ASK_MAX_TERMINAL_CHARS", cfg.max_terminal_chars, 200
    )
    cfg.max_terminal_lines = _int_env(
        "ASK_MAX_TERMINAL_LINES", cfg.max_terminal_lines, 10
    )
    return cfg


def save_config(cfg: ClientConfig) -> Path:
    """Persist non-secret client configuration safely."""
    if cfg.backend_url:
        cfg.backend_url = validate_backend_url(cfg.backend_url)
    config_dir = get_config_dir()
    config_dir.mkdir(parents=True, exist_ok=True)
    path = get_config_file()
    path.write_text(cfg.model_dump_json(indent=2), encoding="utf-8")
    return path
