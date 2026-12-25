"""Secure client-side credential storage (OS keyring with hardened file fallback).

Never stores AI provider API keys or the shared access password—only the
short-lived bearer token returned by the private backend.
"""

from __future__ import annotations

import json
import os
import stat
import sys
import time
from dataclasses import dataclass

from ask_cli.config import get_config_dir, get_credentials_file

KEYRING_SERVICE = "ask-cli"
KEYRING_ACCOUNT = "access_token"


@dataclass(frozen=True)
class StoredCredential:
    """Short-lived access token and optional expiry epoch timestamp."""

    token: str
    expires_at: float | None = None

    def is_expired(self, now: float | None = None) -> bool:
        if self.expires_at is None:
            return False
        current = time.time() if now is None else now
        return current >= self.expires_at


def _use_keyring_disabled() -> bool:
    return os.getenv("ASK_CLI_DISABLE_KEYRING", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }


def _try_keyring():
    """Import keyring lazily so CLI startup stays fast when not accessing auth."""
    if _use_keyring_disabled():
        return None
    try:
        import keyring
        from keyring.backends.fail import Keyring as FailKeyring

        backend = keyring.get_keyring()
        if isinstance(backend, FailKeyring):
            return None
        return keyring
    except Exception:
        return None


def _write_fallback_file(payload: dict) -> None:
    config_dir = get_config_dir()
    config_dir.mkdir(parents=True, exist_ok=True)
    cred_path = get_credentials_file()
    cred_path.write_text(json.dumps(payload), encoding="utf-8")
    if sys.platform != "win32":
        try:
            os.chmod(cred_path, stat.S_IRUSR | stat.S_IWUSR)
        except OSError:
            pass


def _read_fallback_file() -> dict | None:
    cred_path = get_credentials_file()
    if not cred_path.is_file():
        return None
    try:
        data = json.loads(cred_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def save_token(token: str, expires_in: int | None = None) -> str:
    """Persist the short-lived bearer token and return storage backend name."""
    expires_at = (time.time() + max(0, expires_in)) if expires_in else None
    payload = {"token": token, "expires_at": expires_at}
    serialized = json.dumps(payload)

    kr = _try_keyring()
    if kr is not None:
        try:
            kr.set_password(KEYRING_SERVICE, KEYRING_ACCOUNT, serialized)
            # Clean up any stale fallback file if keyring succeeded.
            cred_path = get_credentials_file()
            if cred_path.is_file():
                cred_path.unlink(missing_ok=True)
            return "keyring"
        except Exception:
            pass

    _write_fallback_file(payload)
    return "file"


def load_token() -> StoredCredential | None:
    """Load the stored bearer token from keyring or hardened fallback file."""
    kr = _try_keyring()
    if kr is not None:
        try:
            raw = kr.get_password(KEYRING_SERVICE, KEYRING_ACCOUNT)
            if raw:
                data = json.loads(raw)
                token = str(data.get("token", "")).strip()
                expires_at = data.get("expires_at")
                if token:
                    return StoredCredential(
                        token=token,
                        expires_at=float(expires_at) if expires_at is not None else None,
                    )
        except Exception:
            pass

    data = _read_fallback_file()
    if data:
        token = str(data.get("token", "")).strip()
        expires_at = data.get("expires_at")
        if token:
            return StoredCredential(
                token=token,
                expires_at=float(expires_at) if expires_at is not None else None,
            )
    return None


def clear_token() -> None:
    """Remove stored bearer token from both keyring and fallback file."""
    kr = _try_keyring()
    if kr is not None:
        try:
            kr.delete_password(KEYRING_SERVICE, KEYRING_ACCOUNT)
        except Exception:
            pass
    cred_path = get_credentials_file()
    if cred_path.exists():
        try:
            cred_path.unlink()
        except OSError:
            pass
