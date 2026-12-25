"""Minimal client-side session token storage (zero-dep stdlib).

Stores only the short-lived signed bearer token returned by the private backend—
never AI provider API keys and never the shared access password.
"""

from __future__ import annotations

import json
import os
import stat
import sys
import time
from dataclasses import dataclass

from ask_cli.config import get_config_dir, get_credentials_file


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


def save_token(token: str, expires_in: int | None = None) -> str:
    """Persist the short-lived bearer token with restrictive permissions."""
    expires_at = (time.time() + max(0, expires_in)) if expires_in else None
    payload = {"token": token, "expires_at": expires_at}
    config_dir = get_config_dir()
    config_dir.mkdir(parents=True, exist_ok=True)
    cred_path = get_credentials_file()
    cred_path.write_text(json.dumps(payload), encoding="utf-8")
    if sys.platform != "win32":
        try:
            os.chmod(cred_path, stat.S_IRUSR | stat.S_IWUSR)
        except OSError:
            pass
    return "file"


def load_token() -> StoredCredential | None:
    """Load the stored bearer token if present."""
    cred_path = get_credentials_file()
    if not cred_path.is_file():
        return None
    try:
        data = json.loads(cred_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    token = str(data.get("token", "")).strip()
    expires_at = data.get("expires_at")
    if not token:
        return None
    return StoredCredential(
        token=token,
        expires_at=float(expires_at) if expires_at is not None else None,
    )


def clear_token() -> None:
    """Remove stored local session token."""
    cred_path = get_credentials_file()
    if cred_path.exists():
        try:
            cred_path.unlink()
        except OSError:
            pass
