"""ASK CLI Private FastAPI Backend.

Endpoints:
  POST /auth/login
  POST /auth/logout
  POST /ask
  GET  /health
  GET  /providers/status
"""

from __future__ import annotations

from contextlib import asynccontextmanager
import time
from typing import Literal

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field, field_validator

from backend import __version__
from backend.auth import (
    AuthError,
    SlidingWindowRateLimiter,
    TokenClaims,
    TokenManager,
    verify_password,
)
from backend.cache import AnswerTTLCache
from backend.config import BackendSettings, load_settings
from backend.installers import (
    build_client_zip_and_sha256,
    render_posix_sh,
    render_windows_ps1,
)
from backend.intent import classify_intent
from backend.knowledge import KnowledgeRetriever
from backend.logging_utils import configure_logging
from backend.providers.base import ChatMessage
from backend.router import ProviderRouter, RoutingError, build_providers_from_settings

_SOURCE_LABELS: dict[str, str] = {
    "wikipedia": "Wikipedia",
    "duckduckgo": "DuckDuckGo",
    "gemini": "Gemini",
    "groq": "Groq",
    "openrouter": "OpenRouter",
    "cloudflare": "Cloudflare",
}


def _format_source_label(provider_id: str) -> str:
    return _SOURCE_LABELS.get(provider_id.lower(), provider_id.title())


class LoginRequest(BaseModel):
    password: str = Field(min_length=1, max_length=256)


class LoginResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int


class MessagePayload(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=16000)


class AskRequest(BaseModel):
    question: str | None = Field(default=None, min_length=1, max_length=16000)
    messages: list[MessagePayload] | None = Field(default=None, max_length=20)
    force_ai: bool = Field(default=False)

    @field_validator("question")
    @classmethod
    def strip_question(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            raise ValueError("Question must not be empty.")
        return stripped


class AskResponse(BaseModel):
    answer: str
    source: str
    provider: str
    model: str
    intent: str = "unknown"
    cached: bool = False
    latency_ms: int


def _extract_client_ip(request: Request, trust_proxy_headers: bool) -> str:
    if trust_proxy_headers:
        forwarded = request.headers.get("x-forwarded-for", "")
        if forwarded:
            return forwarded.split(",")[0].strip()
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def _extract_bearer_token(authorization: str | None) -> str:
    if not authorization:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required. Please run `ask login`.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    parts = authorization.split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authorization header format.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return parts[1].strip()


def create_app(
    settings: BackendSettings | None = None,
    router: ProviderRouter | None = None,
    knowledge_retriever: KnowledgeRetriever | None = None,
    answer_cache: AnswerTTLCache | None = None,
) -> FastAPI:
    """Application factory supporting clean dependency injection for tests."""
    app_settings = settings or load_settings()
    logger = configure_logging(app_settings.log_level)

    token_manager = TokenManager(
        secret=app_settings.token_secret,
        password_hash=app_settings.password_hash,
        ttl_seconds=app_settings.token_ttl_seconds,
    )
    login_limiter = SlidingWindowRateLimiter(
        limit=app_settings.login_rate_limit,
        window_seconds=app_settings.login_rate_window_seconds,
    )
    query_limiter = SlidingWindowRateLimiter(
        limit=app_settings.query_rate_limit,
        window_seconds=app_settings.query_rate_window_seconds,
    )
    provider_router = router or ProviderRouter(
        providers=build_providers_from_settings(app_settings),
        system_prompt=app_settings.system_prompt,
    )
    retriever = knowledge_retriever or KnowledgeRetriever(
        timeout_seconds=app_settings.knowledge_timeout_seconds,
        min_confidence=app_settings.knowledge_min_confidence,
    )
    cache = answer_cache or AnswerTTLCache(
        max_entries=app_settings.cache_max_entries,
        ttl_seconds=app_settings.cache_ttl_seconds,
    )
    started_at = time.time()

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        # Share one pooled AsyncClient across outbound provider & knowledge calls
        # so repeat requests reuse open TCP/TLS connections.
        async with httpx.AsyncClient(
            timeout=app_settings.provider_timeout_seconds,
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
        ) as shared_client:
            if router is None:
                for provider in provider_router.providers:
                    if provider._client is None:
                        provider._client = shared_client
            if knowledge_retriever is None and retriever._client is None:
                retriever.set_client(shared_client)
            yield
            if router is None:
                for provider in provider_router.providers:
                    if provider._client is shared_client:
                        provider._client = None
            if knowledge_retriever is None and retriever._client is shared_client:
                retriever.set_client(None)

    app = FastAPI(
        title="ASK CLI Backend",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.settings = app_settings
    app.state.token_manager = token_manager
    app.state.router = provider_router
    app.state.knowledge_retriever = retriever
    app.state.answer_cache = cache

    @app.middleware("http")
    async def security_and_size_middleware(request: Request, call_next):
        if app_settings.require_https and request.url.path not in ("/", "/health"):
            proto = request.headers.get("x-forwarded-proto", request.url.scheme).split(",")[0].strip().lower()
            if proto != "https":
                return JSONResponse(
                    status_code=status.HTTP_403_FORBIDDEN,
                    content={"detail": "HTTPS is required."},
                )

        content_length = request.headers.get("content-length")
        if content_length:
            try:
                if int(content_length) > app_settings.max_request_bytes:
                    return JSONResponse(
                        status_code=413,
                        content={"detail": "Request payload is too large."},
                    )
            except ValueError:
                return JSONResponse(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    content={"detail": "Invalid Content-Length header."},
                )

        # Also enforce actual streamed body size (guards against chunked requests without Content-Length).
        if request.method in ("POST", "PUT", "PATCH"):
            body = await request.body()
            if len(body) > app_settings.max_request_bytes:
                return JSONResponse(
                    status_code=413,
                    content={"detail": "Request payload is too large."},
                )

        response: Response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cache-Control"] = "no-store"
        return response

    def require_auth(authorization: str | None = Header(default=None)) -> TokenClaims:
        raw_token = _extract_bearer_token(authorization)
        try:
            return token_manager.verify_token(raw_token)
        except AuthError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=str(exc),
                headers={"WWW-Authenticate": "Bearer"},
            ) from exc

    @app.get("/")
    async def root() -> dict:
        return {
            "service": "ASK CLI Backend",
            "version": __version__,
            "status": "ok",
            "health": "/health",
        }

    @app.get("/win", response_class=PlainTextResponse)
    async def install_windows(request: Request) -> PlainTextResponse:
        proto = request.headers.get("x-forwarded-proto", request.url.scheme).split(",")[0].strip()
        host = request.headers.get("x-forwarded-host", request.url.netloc).split(",")[0].strip()
        origin = f"{proto}://{host}" if host else "https://dev-cli-ask.vercel.app"
        return PlainTextResponse(content=render_windows_ps1(origin))

    @app.get("/sh", response_class=PlainTextResponse)
    async def install_posix(request: Request) -> PlainTextResponse:
        proto = request.headers.get("x-forwarded-proto", request.url.scheme).split(",")[0].strip()
        host = request.headers.get("x-forwarded-host", request.url.netloc).split(",")[0].strip()
        origin = f"{proto}://{host}" if host else "https://dev-cli-ask.vercel.app"
        return PlainTextResponse(content=render_posix_sh(origin))

    @app.get("/artifact/ask-cli.zip")
    async def artifact_zip() -> Response:
        zip_bytes, digest, version = build_client_zip_and_sha256()
        return Response(
            content=zip_bytes,
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="ask-cli-{version}.zip"',
                "X-Content-SHA256": digest,
                "X-Ask-CLI-Version": version,
            },
        )

    @app.get("/artifact/ask-cli.sha256", response_class=PlainTextResponse)
    async def artifact_sha256() -> PlainTextResponse:
        _, digest, version = build_client_zip_and_sha256()
        return PlainTextResponse(content=f"{digest}  ask-cli-{version}.zip\n")

    @app.get("/health")
    async def health() -> dict:
        configured_count = sum(1 for p in provider_router.providers if p.is_configured)
        return {
            "status": "ok",
            "version": __version__,
            "auth_configured": token_manager.is_configured,
            "configured_providers": configured_count,
            "knowledge_enabled": app_settings.knowledge_enabled,
            "cache": cache.stats(),
            "uptime_seconds": max(0, int(time.time() - started_at)),
        }

    @app.post("/auth/login", response_model=LoginResponse)
    async def login(payload: LoginRequest, request: Request) -> LoginResponse:
        client_ip = _extract_client_ip(request, app_settings.trust_proxy_headers)
        allowed, retry_after = login_limiter.allow(client_ip)
        if not allowed:
            logger.warning("Login throttled for client=%s", client_ip)
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many login attempts. Please wait and try again.",
                headers={"Retry-After": str(retry_after)},
            )

        if not token_manager.is_configured:
            logger.error("Login attempted while ASK_PASSWORD_HASH or ASK_TOKEN_SECRET is not configured.")
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Backend authentication is not configured.",
            )

        if not verify_password(payload.password, app_settings.password_hash):
            logger.warning("Failed login attempt from client=%s", client_ip)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid access password.",
            )

        token, expires_in = token_manager.issue_token()
        logger.info("Successful login from client=%s", client_ip)
        return LoginResponse(access_token=token, expires_in=expires_in)

    @app.post("/auth/logout")
    async def logout(claims: TokenClaims = Depends(require_auth)) -> dict:
        token_manager.revoke_token(claims)
        return {"status": "logged_out"}

    @app.get("/providers/status")
    async def providers_status(_: TokenClaims = Depends(require_auth)) -> dict:
        statuses = provider_router.get_status()
        return {
            "providers": statuses,
            "configured_count": sum(1 for s in statuses if s["configured"]),
            "ready_count": sum(1 for s in statuses if s["state"] == "ready"),
        }

    @app.get("/usage")
    async def usage(_: TokenClaims = Depends(require_auth)) -> dict:
        """Return honest quota visibility (never fabricates remaining quotas)."""
        return {
            "version": __version__,
            "note": (
                "Free AI providers generally do not expose live remaining quota counts via API. "
                "Session request counts are in-memory estimates for the current backend instance."
            ),
            "cache": cache.stats(),
            "providers": provider_router.get_usage_summary(),
        }

    @app.post("/ask", response_model=AskResponse)
    async def ask(
        payload: AskRequest,
        request: Request,
        claims: TokenClaims = Depends(require_auth),
    ) -> AskResponse:
        client_ip = _extract_client_ip(request, app_settings.trust_proxy_headers)
        rate_key = f"{client_ip}:{claims.jti[:8]}"
        allowed, retry_after = query_limiter.allow(rate_key)
        if not allowed:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Request rate limit reached. Please wait a moment and try again.",
                headers={"Retry-After": str(retry_after)},
            )

        chat_messages: list[ChatMessage] = []
        if payload.messages:
            for msg in payload.messages:
                text = msg.content.strip()
                if text:
                    chat_messages.append(ChatMessage(role=msg.role, content=text))
        if payload.question:
            chat_messages.append(ChatMessage(role="user", content=payload.question))

        if not chat_messages or chat_messages[-1].role != "user":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Provide a question or conversation ending with a user message.",
            )

        total_chars = sum(len(m.content) for m in chat_messages)
        if total_chars > app_settings.max_total_chars:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Question or conversation context is too long.",
            )

        classification = classify_intent(chat_messages)
        latest_question = chat_messages[-1].content
        can_use_knowledge = (
            app_settings.knowledge_enabled
            and not payload.force_ai
            and classification.allow_knowledge_lookup
        )
        can_use_cache = not payload.force_ai and classification.cacheable

        logger.info(
            "Routing intent=%s confidence=%.2f force_ai=%s knowledge=%s cache=%s",
            classification.intent.value,
            classification.confidence,
            payload.force_ai,
            can_use_knowledge,
            can_use_cache,
        )

        # Tier 0: bounded TTL cache for public factual questions only.
        if can_use_cache:
            cached = cache.get(latest_question)
            if cached is not None:
                return AskResponse(
                    answer=cached.answer,
                    source=cached.source,
                    provider=cached.provider,
                    model=cached.model,
                    intent=classification.intent.value,
                    cached=True,
                    latency_ms=0,
                )

        # Tier 1 & 2: Wikipedia REST API, then DuckDuckGo Instant Answer API.
        if can_use_knowledge:
            knowledge_hit = await retriever.retrieve(classification.subject)
            if knowledge_hit is not None:
                if can_use_cache:
                    cache.set(
                        latest_question,
                        answer=knowledge_hit.answer,
                        source=knowledge_hit.source_label,
                        provider=knowledge_hit.provider_id,
                        model=knowledge_hit.model,
                    )
                return AskResponse(
                    answer=knowledge_hit.answer,
                    source=knowledge_hit.source_label,
                    provider=knowledge_hit.provider_id,
                    model=knowledge_hit.model,
                    intent=classification.intent.value,
                    cached=False,
                    latency_ms=knowledge_hit.latency_ms,
                )

        # Tier 3: Free AI provider router with strict free-only fallback.
        try:
            result = await provider_router.generate_answer(chat_messages)
        except RoutingError as exc:
            raise HTTPException(
                status_code=exc.status_code,
                detail=exc.message,
            ) from exc

        source_label = _format_source_label(result.provider_id)
        if can_use_cache:
            cache.set(
                latest_question,
                answer=result.answer,
                source=source_label,
                provider=result.provider_id,
                model=result.model,
            )

        return AskResponse(
            answer=result.answer,
            source=source_label,
            provider=result.provider_id,
            model=result.model,
            intent=classification.intent.value,
            cached=False,
            latency_ms=result.latency_ms,
        )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(_: Request, exc: Exception):
        logger.error("Unhandled backend error: %s", type(exc).__name__)
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"detail": "An internal server error occurred."},
        )

    return app


app = create_app()
