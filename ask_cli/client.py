"""HTTPX client for communicating exclusively with the private ASK CLI backend.

Supports persistent connection pooling (for interactive chat), cold-start
tolerance, bounded retries, clear user-facing errors, and secret redaction.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

import httpx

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


def _extract_error_detail(response: httpx.Response, fallback: str) -> str:
    try:
        data = response.json()
        if isinstance(data, dict) and isinstance(data.get("detail"), str):
            detail = data["detail"].strip()
            if detail:
                return redact_sensitive(detail)
    except ValueError:
        pass
    return fallback


class AskClient:
    """Reusable HTTPS client targeting the owner's private FastAPI backend."""

    def __init__(
        self,
        backend_url: str,
        timeout_seconds: float = DEFAULT_REQUEST_TIMEOUT_SECONDS,
        transport: httpx.BaseTransport | None = None,
        max_cold_start_retries: int = 1,
    ) -> None:
        self.backend_url = validate_backend_url(backend_url)
        self.timeout_seconds = timeout_seconds
        self.max_cold_start_retries = max(0, min(max_cold_start_retries, 2))
        self._client = httpx.Client(
            base_url=self.backend_url,
            timeout=httpx.Timeout(timeout_seconds, connect=20.0),
            transport=transport,
            headers={"Accept": "application/json"},
            limits=httpx.Limits(max_connections=4, max_keepalive_connections=2),
        )

    def close(self) -> None:
        self._client.close()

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
    ) -> httpx.Response:
        headers: dict[str, str] = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"

        attempts = 1 + (self.max_cold_start_retries if retry_transient else 0)
        for attempt in range(attempts):
            try:
                response = self._client.request(
                    method, path, json=json_body, headers=headers
                )
            except httpx.ConnectError as exc:
                if attempt + 1 < attempts:
                    time.sleep(1.0)
                    continue
                raise ClientError(
                    "Unable to reach the ASK CLI backend. Check your internet connection "
                    "and verify the backend URL."
                ) from exc
            except httpx.TimeoutException as exc:
                if attempt + 1 < attempts:
                    time.sleep(1.0)
                    continue
                raise ClientError(
                    "The request timed out. Free-tier hosting may be waking from a cold start—"
                    "please try again."
                ) from exc
            except httpx.HTTPError as exc:
                raise ClientError(
                    "A network error occurred while contacting the ASK CLI backend."
                ) from exc

            # Retry once on gateway cold-start/temporary unavailability errors.
            if response.status_code in (502, 503, 504) and attempt + 1 < attempts:
                time.sleep(1.0)
                continue
            return response

        raise ClientError("Unable to reach the ASK CLI backend.")

    def health(self) -> dict:
        response = self._request("GET", "/health", retry_transient=False)
        if response.status_code != 200:
            raise ClientError(
                _extract_error_detail(response, "Backend health check failed."),
                status_code=response.status_code,
            )
        try:
            data = response.json()
        except ValueError as exc:
            raise ClientError("Backend returned invalid JSON on /health.") from exc
        if not isinstance(data, dict):
            raise ClientError("Backend returned an unexpected /health response.")
        return data

    def login(self, password: str) -> LoginResult:
        response = self._request(
            "POST",
            "/auth/login",
            json_body={"password": password},
            retry_transient=True,
        )
        if response.status_code == 401:
            raise ClientError("Invalid access password.", status_code=401)
        if response.status_code == 429:
            raise ClientError(
                _extract_error_detail(
                    response, "Too many login attempts. Please wait and try again."
                ),
                status_code=429,
            )
        if response.status_code != 200:
            raise ClientError(
                _extract_error_detail(response, "Login failed."),
                status_code=response.status_code,
            )
        try:
            data = response.json()
            token = str(data["access_token"]).strip()
            expires_in = int(data.get("expires_in", 3600))
        except (ValueError, KeyError, TypeError) as exc:
            raise ClientError("Backend returned a malformed login response.") from exc
        if not token:
            raise ClientError("Backend returned an empty access token.")
        return LoginResult(access_token=token, expires_in=expires_in)

    def logout(self, token: str) -> None:
        response = self._request(
            "POST", "/auth/logout", token=token, retry_transient=False
        )
        # Treat already-expired/revoked tokens as cleanly logged out.
        if response.status_code not in (200, 401):
            raise ClientError(
                _extract_error_detail(response, "Logout request failed on the backend."),
                status_code=response.status_code,
            )

    def ask(
        self,
        token: str,
        *,
        question: str | None = None,
        messages: list[dict[str, str]] | None = None,
        force_ai: bool = False,
    ) -> AskResult:
        body: dict = {}
        if messages is not None:
            body["messages"] = messages
        if question is not None:
            body["question"] = question
        if force_ai:
            body["force_ai"] = True

        response = self._request(
            "POST",
            "/ask",
            json_body=body,
            token=token,
            retry_transient=True,
        )
        if response.status_code == 401:
            raise ClientError(
                _extract_error_detail(
                    response,
                    "Your session has expired or is invalid. Please run `ask login`.",
                ),
                status_code=401,
            )
        if response.status_code == 429:
            raise ClientError(
                _extract_error_detail(
                    response,
                    "All available free AI quotas are currently exhausted.\n\n"
                    "Please try again after the provider's quota resets.",
                ),
                status_code=429,
            )
        if response.status_code != 200:
            raise ClientError(
                _extract_error_detail(
                    response,
                    f"Backend returned an error (HTTP {response.status_code}).",
                ),
                status_code=response.status_code,
            )

        try:
            data = response.json()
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
