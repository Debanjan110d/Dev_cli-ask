"""Zero-dependency stdlib HTTPS client for the private ASK CLI backend.

Supports persistent HTTP keep-alive connection pooling (fast follow-ups in
`ask chat`), cold-start retry tolerance, clear errors, and secret redaction.
"""

from __future__ import annotations

import http.client
import json
import socket
import ssl
import time
from dataclasses import dataclass
from urllib.parse import urlparse

from ask_cli.config import DEFAULT_REQUEST_TIMEOUT_SECONDS, validate_backend_url
from ask_cli.logging_utils import redact_sensitive


class ClientError(Exception):
    """User-friendly error returned by AskClient (never contains secrets)."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(redact_sensitive(message))
        self.message = redact_sensitive(message)
        self.status_code = status_code


@dataclass(frozen=True)
class LoginResult:
    access_token: str
    expires_in: int


@dataclass(frozen=True)
class AskResult:
    answer: str
    provider: str
    model: str
    latency_ms: int
    source: str = ""
    intent: str = "unknown"
    cached: bool = False


def _extract_error_detail(raw_body: str, fallback: str) -> str:
    try:
        data = json.loads(raw_body)
        if isinstance(data, dict) and isinstance(data.get("detail"), str):
            detail = data["detail"].strip()
            if detail:
                return redact_sensitive(detail)
    except ValueError:
        pass
    return fallback


class AskClient:
    """Reusable stdlib HTTPS client targeting the owner's private FastAPI backend."""

    def __init__(
        self,
        backend_url: str,
        timeout_seconds: float = DEFAULT_REQUEST_TIMEOUT_SECONDS,
        max_cold_start_retries: int = 1,
    ) -> None:
        self.backend_url = validate_backend_url(backend_url)
        self.timeout_seconds = timeout_seconds
        self.max_cold_start_retries = max(0, min(max_cold_start_retries, 2))
        parsed = urlparse(self.backend_url)
        self._scheme = parsed.scheme
        self._host = parsed.hostname or ""
        self._port = parsed.port or (443 if self._scheme == "https" else 80)
        self._base_path = parsed.path.rstrip("/")
        self._ssl_ctx = ssl.create_default_context() if self._scheme == "https" else None
        self._conn: http.client.HTTPConnection | None = None

    def _get_conn(self) -> http.client.HTTPConnection:
        if self._conn is not None:
            return self._conn
        if self._scheme == "https":
            self._conn = http.client.HTTPSConnection(
                self._host,
                self._port,
                timeout=self.timeout_seconds,
                context=self._ssl_ctx,
            )
        else:
            self._conn = http.client.HTTPConnection(
                self._host,
                self._port,
                timeout=self.timeout_seconds,
            )
        return self._conn

    def _reset_conn(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except OSError:
                pass
            self._conn = None

    def close(self) -> None:
        self._reset_conn()

    def __enter__(self) -> "AskClient":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict | None = None,
        token: str | None = None,
        retry_transient: bool = True,
    ) -> tuple[int, str]:
        full_path = f"{self._base_path}{path}"
        headers = {
            "Accept": "application/json",
            "Connection": "keep-alive",
        }
        payload_bytes: bytes | None = None
        if json_body is not None:
            payload_bytes = json.dumps(json_body).encode("utf-8")
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(payload_bytes))
        if token:
            headers["Authorization"] = f"Bearer {token}"

        attempts = 1 + (self.max_cold_start_retries if retry_transient else 0)
        for attempt in range(attempts):
            try:
                conn = self._get_conn()
                conn.request(method, full_path, body=payload_bytes, headers=headers)
                resp = conn.getresponse()
                raw_text = resp.read().decode("utf-8", errors="replace")
                status_code = resp.status
            except (socket.timeout, TimeoutError) as exc:
                self._reset_conn()
                if attempt + 1 < attempts:
                    time.sleep(1.0)
                    continue
                raise ClientError(
                    "The request timed out. Free-tier hosting may be waking from a cold start—"
                    "please try again."
                ) from exc
            except (OSError, http.client.HTTPException) as exc:
                self._reset_conn()
                if attempt + 1 < attempts:
                    time.sleep(0.5)
                    continue
                raise ClientError(
                    "Unable to reach the ASK CLI backend. Check your internet connection "
                    "and verify the backend URL."
                ) from exc

            if status_code in (502, 503, 504) and attempt + 1 < attempts:
                time.sleep(1.0)
                continue
            return status_code, raw_text

        raise ClientError("Unable to reach the ASK CLI backend.")

    def health(self) -> dict:
        status_code, body = self._request("GET", "/health", retry_transient=False)
        if status_code != 200:
            raise ClientError(
                _extract_error_detail(body, "Backend health check failed."),
                status_code=status_code,
            )
        try:
            data = json.loads(body)
        except ValueError as exc:
            raise ClientError("Backend returned invalid JSON on /health.") from exc
        if not isinstance(data, dict):
            raise ClientError("Backend returned an unexpected /health response.")
        return data

    def login(self, password: str) -> LoginResult:
        status_code, body = self._request(
            "POST",
            "/auth/login",
            json_body={"password": password},
            retry_transient=True,
        )
        if status_code == 401:
            raise ClientError("Invalid access password.", status_code=401)
        if status_code == 429:
            raise ClientError(
                _extract_error_detail(
                    body, "Too many login attempts. Please wait and try again."
                ),
                status_code=429,
            )
        if status_code != 200:
            raise ClientError(
                _extract_error_detail(body, "Login failed."),
                status_code=status_code,
            )
        try:
            data = json.loads(body)
            token = str(data["access_token"]).strip()
            expires_in = int(data.get("expires_in", 3600))
        except (ValueError, KeyError, TypeError) as exc:
            raise ClientError("Backend returned a malformed login response.") from exc
        if not token:
            raise ClientError("Backend returned an empty access token.")
        return LoginResult(access_token=token, expires_in=expires_in)

    def logout(self, token: str) -> None:
        status_code, body = self._request(
            "POST", "/auth/logout", token=token, retry_transient=False
        )
        if status_code not in (200, 401):
            raise ClientError(
                _extract_error_detail(body, "Logout request failed on the backend."),
                status_code=status_code,
            )

    def providers_status(self, token: str) -> dict:
        status_code, body = self._request(
            "GET", "/providers/status", token=token, retry_transient=False
        )
        if status_code == 401:
            raise ClientError(
                _extract_error_detail(
                    body, "Your session has expired or is invalid. Please run `ask login`."
                ),
                status_code=401,
            )
        if status_code != 200:
            raise ClientError(
                _extract_error_detail(body, "Failed to retrieve provider status."),
                status_code=status_code,
            )
        try:
            data = json.loads(body)
        except ValueError as exc:
            raise ClientError("Backend returned invalid JSON on /providers/status.") from exc
        if not isinstance(data, dict):
            raise ClientError("Unexpected /providers/status payload.")
        return data

    def usage(self, token: str) -> dict:
        status_code, body = self._request(
            "GET", "/usage", token=token, retry_transient=False
        )
        if status_code == 401:
            raise ClientError(
                _extract_error_detail(
                    body, "Your session has expired or is invalid. Please run `ask login`."
                ),
                status_code=401,
            )
        if status_code != 200:
            raise ClientError(
                _extract_error_detail(body, "Failed to retrieve usage info."),
                status_code=status_code,
            )
        try:
            data = json.loads(body)
        except ValueError as exc:
            raise ClientError("Backend returned invalid JSON on /usage.") from exc
        if not isinstance(data, dict):
            raise ClientError("Unexpected /usage payload.")
        return data

    def ask(
        self,
        token: str,
        *,
        question: str | None = None,
        messages: list[dict[str, str]] | None = None,
        force_ai: bool = False,
    ) -> AskResult:
        req_body: dict = {}
        if messages is not None:
            req_body["messages"] = messages
        if question is not None:
            req_body["question"] = question
        if force_ai:
            req_body["force_ai"] = True

        status_code, body = self._request(
            "POST",
            "/ask",
            json_body=req_body,
            token=token,
            retry_transient=True,
        )
        if status_code == 401:
            raise ClientError(
                _extract_error_detail(
                    body,
                    "Your session has expired or is invalid. Please run `ask login`.",
                ),
                status_code=401,
            )
        if status_code == 429:
            raise ClientError(
                _extract_error_detail(
                    body,
                    "All available free AI quotas are currently exhausted.\n\n"
                    "Please try again after the provider's quota resets.",
                ),
                status_code=429,
            )
        if status_code != 200:
            raise ClientError(
                _extract_error_detail(
                    body,
                    f"Backend returned an error (HTTP {status_code}).",
                ),
                status_code=status_code,
            )

        try:
            data = json.loads(body)
            answer = str(data["answer"])
            provider = str(data.get("provider", "unknown"))
            model = str(data.get("model", "unknown"))
            latency_ms = int(data.get("latency_ms", 0))
            source = str(data.get("source") or provider.title())
            intent = str(data.get("intent") or "unknown")
            cached = bool(data.get("cached", False))
        except (ValueError, KeyError, TypeError) as exc:
            raise ClientError("Backend returned an invalid answer payload.") from exc

        if not answer.strip():
            raise ClientError("Backend returned an empty answer.")

        return AskResult(
            answer=answer,
            provider=provider,
            model=model,
            latency_ms=latency_ms,
            source=source,
            intent=intent,
            cached=cached,
        )
