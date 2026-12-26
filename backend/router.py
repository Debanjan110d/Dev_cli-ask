"""Free-tier AI provider router with safe fallback, cooldowns, and quota detection."""

from __future__ import annotations

import logging
import os

import httpx

from backend.config import BackendSettings, ProviderSpec
from backend.providers import (
    BaseProvider,
    ChatMessage,
    CloudflareProvider,
    GeminiProvider,
    GroqProvider,
    OpenRouterProvider,
    ProviderError,
    ProviderResult,
    QuotaKind,
)

ALL_QUOTAS_EXHAUSTED_MESSAGE = (
    "All available free AI quotas are currently exhausted.\n\n"
    "Please try again after the provider's quota resets."
)

logger = logging.getLogger("ask_cli_backend")


class RoutingError(Exception):
    """Raised when the router cannot obtain an answer from any free provider."""

    def __init__(self, message: str, status_code: int = 503, error_code: str = "unavailable") -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.error_code = error_code


class AllQuotasExhaustedError(RoutingError):
    """Raised when every configured free provider is rate-limited or quota-exhausted."""

    def __init__(self) -> None:
        super().__init__(
            ALL_QUOTAS_EXHAUSTED_MESSAGE,
            status_code=429,
            error_code="quota_exhausted",
        )


def _build_provider(
    spec: ProviderSpec,
    timeout_seconds: float,
    client: httpx.AsyncClient | None = None,
) -> BaseProvider | None:
    """Instantiate a provider adapter from its static spec and environment variables."""
    api_key = os.getenv(spec.env_key, "")
    model = os.getenv(spec.model_env, "").strip() or spec.model

    if spec.id == "gemini":
        return GeminiProvider(spec, api_key=api_key, model=model, timeout_seconds=timeout_seconds, client=client)
    if spec.id == "groq":
        return GroqProvider(spec, api_key=api_key, model=model, timeout_seconds=timeout_seconds, client=client)
    if spec.id == "openrouter":
        return OpenRouterProvider(spec, api_key=api_key, model=model, timeout_seconds=timeout_seconds, client=client)
    if spec.id == "cloudflare":
        account_id = os.getenv(spec.account_env or "", "")
        return CloudflareProvider(
            spec,
            api_key=api_key,
            model=model,
            account_id=account_id,
            timeout_seconds=timeout_seconds,
            client=client,
        )
    logger.warning("Unknown provider id '%s' in providers.json; skipping.", spec.id)
    return None


def build_providers_from_settings(
    settings: BackendSettings,
    client: httpx.AsyncClient | None = None,
) -> list[BaseProvider]:
    """Create ordered provider instances respecting ASK_PROVIDER_ORDER if set."""
    by_id: dict[str, BaseProvider] = {}
    ordered: list[BaseProvider] = []
    for spec in settings.provider_specs:
        if not spec.free_only:
            continue
        provider = _build_provider(spec, timeout_seconds=settings.provider_timeout_seconds, client=client)
        if provider is None:
            continue
        by_id[provider.id] = provider
        ordered.append(provider)

    if not settings.provider_order_override:
        return ordered

    reordered: list[BaseProvider] = []
    seen: set[str] = set()
    for pid in settings.provider_order_override:
        if pid in by_id and pid not in seen:
            reordered.append(by_id[pid])
            seen.add(pid)
    for provider in ordered:
        if provider.id not in seen:
            reordered.append(provider)
    return reordered


class ProviderRouter:
    """Selects eligible free-tier providers and falls back safely on quota or outage."""

    def __init__(
        self,
        providers: list[BaseProvider],
        system_prompt: str = "",
        max_transient_retries: int = 1,
    ) -> None:
        self.providers = providers
        self.system_prompt = system_prompt.strip()
        self.max_transient_retries = max(0, min(max_transient_retries, 2))
        self._request_counts: dict[str, int] = {}

    def get_usage_summary(self) -> list[dict]:
        """Return honest per-provider usage info (estimated session count + documented limit notes).

        Never fabricates remaining quotas when providers do not expose live quota APIs.
        """
        summary: list[dict] = []
        for p in self.providers:
            summary.append(
                {
                    "id": p.id,
                    "display_name": p.spec.display_name,
                    "configured": p.is_configured,
                    "free_only": True,
                    "quota_visibility": "unknown",
                    "session_requests_estimated": self._request_counts.get(p.id, 0),
                    "quota_reset": p.spec.quota_reset,
                    "limits_note": p.spec.limits_note,
                    "docs_url": p.spec.docs_url,
                }
            )
        return summary

    def get_status(self) -> list[dict]:
        """Return safe status entries for all known providers (never includes secrets)."""
        return [provider.get_provider_status() for provider in self.providers]

    def _prepare_messages(self, messages: list[ChatMessage]) -> list[ChatMessage]:
        has_system = any(m.role == "system" for m in messages)
        if self.system_prompt and not has_system:
            return [ChatMessage(role="system", content=self.system_prompt), *messages]
        return messages

    def _apply_cooldown(self, provider: BaseProvider, error: ProviderError) -> None:
        kind = error.quota_kind
        if kind == QuotaKind.QUOTA_EXHAUSTED_DAILY:
            cooldown = error.retry_after_seconds or provider.spec.default_cooldown_daily_seconds
            provider.set_cooldown(cooldown, kind, error.message)
        elif kind == QuotaKind.RATE_LIMIT_MINUTE:
            cooldown = error.retry_after_seconds or provider.spec.default_cooldown_minute_seconds
            provider.set_cooldown(min(cooldown, 600), kind, error.message)
        elif kind == QuotaKind.PAYMENT_REQUIRED:
            # Never auto-retry a provider demanding payment.
            provider.set_cooldown(3600 * 6, kind, error.message)
        elif kind == QuotaKind.AUTH_ERROR:
            provider.set_cooldown(300, kind, error.message)
        elif kind in (QuotaKind.TIMEOUT, QuotaKind.TRANSIENT):
            provider.set_cooldown(20, kind, error.message)

    async def generate_answer(self, messages: list[ChatMessage]) -> ProviderResult:
        """Route a request across configured free providers until one succeeds."""
        configured = [p for p in self.providers if p.is_configured]
        if not configured:
            raise RoutingError(
                "No free AI providers are configured on the backend yet. "
                "Add at least one provider API key in the backend environment.",
                status_code=503,
                error_code="no_providers_configured",
            )

        eligible = [p for p in configured if not p.is_in_cooldown()]
        if not eligible:
            quota_kinds = {
                QuotaKind.QUOTA_EXHAUSTED_DAILY,
                QuotaKind.RATE_LIMIT_MINUTE,
                QuotaKind.PAYMENT_REQUIRED,
            }
            if all(p._last_error_kind in quota_kinds for p in configured):
                raise AllQuotasExhaustedError()
            if all(p._last_error_kind == QuotaKind.AUTH_ERROR for p in configured):
                raise RoutingError(
                    "AI provider authentication failed on the backend. "
                    "Verify the configured API key and service permissions.",
                    status_code=503,
                    error_code="provider_auth_error",
                )
            raise RoutingError(
                "All configured AI providers are temporarily unavailable. Please try again shortly.",
                status_code=503,
                error_code="providers_unavailable",
            )

        prepared_messages = self._prepare_messages(messages)
        errors: list[ProviderError] = []

        for provider in eligible:
            candidate_models = [provider.model, *[m for m in provider.spec.fallback_models if m != provider.model]]
            provider_quota_failed = False

            for model_idx, model_name in enumerate(candidate_models):
                attempts = 1 + (self.max_transient_retries if model_idx == 0 else 0)
                for attempt in range(attempts):
                    try:
                        result = await provider.generate_answer(
                            prepared_messages, model_override=model_name
                        )
                        provider.clear_error()
                        self._request_counts[provider.id] = self._request_counts.get(provider.id, 0) + 1
                        logger.info(
                            "Answered via provider=%s model=%s latency_ms=%d",
                            result.provider_id,
                            result.model,
                            result.latency_ms,
                        )
                        return result
                    except ProviderError as err:
                        errors.append(err)
                        logger.warning(
                            "Provider failure provider=%s model=%s kind=%s status=%s",
                            provider.id,
                            model_name,
                            err.quota_kind.value,
                            err.status_code,
                        )
                        if err.quota_kind == QuotaKind.BAD_REQUEST:
                            # Do not retry or fall back blindly on malformed/oversized requests.
                            raise RoutingError(
                                err.message,
                                status_code=400,
                                error_code="bad_request",
                            ) from err
                        if err.quota_kind == QuotaKind.AUTH_ERROR:
                            # Permanent configuration/auth error — stop instead of blindly falling back.
                            self._apply_cooldown(provider, err)
                            raise RoutingError(
                                "AI provider authentication failed on the backend. "
                                "Verify the configured API key and service permissions.",
                                status_code=503,
                                error_code="provider_auth_error",
                            ) from err
                        if err.quota_kind == QuotaKind.PAYMENT_REQUIRED:
                            self._apply_cooldown(provider, err)
                            provider_quota_failed = True
                            break
                        if err.quota_kind in (
                            QuotaKind.QUOTA_EXHAUSTED_DAILY,
                            QuotaKind.RATE_LIMIT_MINUTE,
                        ):
                            # Try fallback free model (if any) before cooling down the whole provider.
                            if model_idx == len(candidate_models) - 1:
                                self._apply_cooldown(provider, err)
                                provider_quota_failed = True
                            break
                        # TRANSIENT / TIMEOUT / INVALID_RESPONSE: retry briefly at most once on primary model.
                        if attempt + 1 >= attempts:
                            if model_idx == len(candidate_models) - 1:
                                self._apply_cooldown(provider, err)
                            break

                if provider_quota_failed:
                    break

        quota_error_kinds = {
            QuotaKind.QUOTA_EXHAUSTED_DAILY,
            QuotaKind.RATE_LIMIT_MINUTE,
            QuotaKind.PAYMENT_REQUIRED,
        }
        if errors and all(e.quota_kind in quota_error_kinds for e in errors):
            raise AllQuotasExhaustedError()

        if errors and all(e.quota_kind == QuotaKind.AUTH_ERROR for e in errors):
            raise RoutingError(
                "AI provider authentication failed on the backend. "
                "Verify the configured API key and service permissions.",
                status_code=503,
                error_code="provider_auth_error",
            )

        if any(e.quota_kind == QuotaKind.TIMEOUT for e in errors) and len(errors) == sum(
            1 for e in errors if e.quota_kind in {QuotaKind.TIMEOUT, *quota_error_kinds}
        ):
            raise RoutingError(
                "AI provider requests timed out. Please try again.",
                status_code=504,
                error_code="provider_timeout",
            )

        raise RoutingError(
            "Unable to reach any available free AI provider right now. Please try again shortly.",
            status_code=503,
            error_code="providers_unavailable",
        )
