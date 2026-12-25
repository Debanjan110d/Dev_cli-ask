"""Authentication, Argon2id password verification, signed tokens, and throttling.

Run `python -m backend.auth hash-password` locally to generate an Argon2id hash
for `ASK_PASSWORD_HASH` without leaving the plaintext password in shell history.
"""

from __future__ import annotations

import base64
import getpass
import hashlib
import hmac
import json
import secrets
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

_HASHER = PasswordHasher(type=Type.ID)


class AuthError(Exception):
    """Raised when authentication or token validation fails."""


def hash_password(plain_password: str) -> str:
    """Hash a password with Argon2id."""
    if not plain_password:
        raise ValueError("Password must not be empty.")
    return _HASHER.hash(plain_password)


def verify_password(plain_password: str, password_hash: str) -> bool:
    """Verify a plaintext password against a stored Argon2id hash."""
    if not plain_password or not password_hash:
        return False
    try:
        return _HASHER.verify(password_hash, plain_password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode((data + padding).encode("ascii"))


@dataclass(frozen=True)
class TokenClaims:
    """Validated claims extracted from a signed access token."""

    jti: str
    iat: int
    exp: int
    pwd_ver: str


class SlidingWindowRateLimiter:
    """Thread-safe in-memory sliding-window rate limiter.

    Note: In-memory state resets on process restart and is per worker process.
    For v1 single-instance free-tier deployments this provides immediate protection;
    for multi-instance hosting, pair with an edge rate limiter or shared store.
    """

    def __init__(self, limit: int, window_seconds: int) -> None:
        self.limit = limit
        self.window_seconds = window_seconds
        self._lock = threading.Lock()
        self._events: dict[str, deque[float]] = {}

    def allow(self, key: str, now: float | None = None) -> tuple[bool, int]:
        """Return (allowed, retry_after_seconds)."""
        current = time.monotonic() if now is None else now
        cutoff = current - self.window_seconds
        with self._lock:
            bucket = self._events.get(key)
            if bucket is None:
                bucket = deque()
                self._events[key] = bucket
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self.limit:
                retry_after = max(1, int(self.window_seconds - (current - bucket[0])) + 1)
                return False, retry_after
            bucket.append(current)
            # Periodically prune stale keys to keep memory bounded.
            if len(self._events) > 1024:
                stale = [k for k, v in self._events.items() if not v or v[-1] <= cutoff]
                for k in stale:
                    del self._events[k]
            return True, 0


class TokenManager:
    """Issues, verifies, and revokes short-lived HMAC-SHA256 access tokens.

    Each token embeds a truncated SHA-256 fingerprint of `ASK_PASSWORD_HASH`, so
    changing the backend password immediately invalidates all issued tokens even
    across restarts without requiring a database.
    """

    VERSION = "v1"

    def __init__(self, secret: str, password_hash: str, ttl_seconds: int = 3600) -> None:
        self._secret = secret.encode("utf-8")
        self._password_hash = password_hash
        self._ttl_seconds = ttl_seconds
        self._pwd_ver = self._compute_pwd_version(password_hash)
        self._lock = threading.Lock()
        self._revoked: dict[str, int] = {}

    @property
    def is_configured(self) -> bool:
        return len(self._secret) >= 32 and self._password_hash.startswith("$argon2id$")

    @staticmethod
    def _compute_pwd_version(password_hash: str) -> str:
        return hashlib.sha256(password_hash.encode("utf-8")).hexdigest()[:16]

    def _sign(self, signing_input: str) -> str:
        digest = hmac.new(
            self._secret, signing_input.encode("ascii"), hashlib.sha256
        ).digest()
        return _b64encode(digest)

    def issue_token(self, now: int | None = None) -> tuple[str, int]:
        """Issue a new signed access token and return (token, expires_in_seconds)."""
        if not self.is_configured:
            raise AuthError("Backend authentication is not configured.")
        iat = int(time.time()) if now is None else now
        exp = iat + self._ttl_seconds
        payload = {
            "jti": secrets.token_urlsafe(16),
            "iat": iat,
            "exp": exp,
            "pwd_ver": self._pwd_ver,
        }
        payload_b64 = _b64encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
        signing_input = f"{self.VERSION}.{payload_b64}"
        sig_b64 = self._sign(signing_input)
        return f"{signing_input}.{sig_b64}", self._ttl_seconds

    def verify_token(self, token: str, now: int | None = None) -> TokenClaims:
        """Validate token format, signature, expiry, password version, and revocation."""
        if not self.is_configured:
            raise AuthError("Backend authentication is not configured.")
        parts = token.strip().split(".")
        if len(parts) != 3 or parts[0] != self.VERSION:
            raise AuthError("Invalid authentication token.")
        version, payload_b64, sig_b64 = parts
        expected_sig = self._sign(f"{version}.{payload_b64}")
        if not hmac.compare_digest(sig_b64, expected_sig):
            raise AuthError("Invalid authentication token.")
        try:
            payload = json.loads(_b64decode(payload_b64).decode("utf-8"))
            jti = str(payload["jti"])
            iat = int(payload["iat"])
            exp = int(payload["exp"])
            pwd_ver = str(payload["pwd_ver"])
        except Exception as exc:
            raise AuthError("Malformed authentication token.") from exc

        current = int(time.time()) if now is None else now
        if exp <= current:
            raise AuthError("Authentication token has expired. Please run `ask login`.")
        if not hmac.compare_digest(pwd_ver, self._pwd_ver):
            raise AuthError("Authentication token is no longer valid. Please run `ask login`.")

        with self._lock:
            self._prune_revoked(current)
            if jti in self._revoked:
                raise AuthError("Authentication token has been revoked. Please run `ask login`.")

        return TokenClaims(jti=jti, iat=iat, exp=exp, pwd_ver=pwd_ver)

    def revoke_token(self, claims: TokenClaims, now: int | None = None) -> None:
        """Mark a token's jti as revoked until its expiration timestamp."""
        current = int(time.time()) if now is None else now
        with self._lock:
            self._prune_revoked(current)
            self._revoked[claims.jti] = claims.exp

    def _prune_revoked(self, current: int) -> None:
        expired = [jti for jti, exp in self._revoked.items() if exp <= current]
        for jti in expired:
            del self._revoked[jti]


def _cli_main(argv: list[str]) -> int:
    if len(argv) >= 2 and argv[1] == "hash-password":
        pw = getpass.getpass("Enter new ASK CLI access password: ")
        if not pw:
            print("Error: password cannot be empty.", file=sys.stderr)
            return 1
        confirm = getpass.getpass("Confirm password: ")
        if pw != confirm:
            print("Error: passwords do not match.", file=sys.stderr)
            return 1
        print("\nSet ASK_PASSWORD_HASH in your backend environment to:\n")
        print(hash_password(pw))
        return 0
    print("Usage: python -m backend.auth hash-password", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(_cli_main(sys.argv))
