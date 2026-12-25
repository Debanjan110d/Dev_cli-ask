"""Free, official, no-CAPTCHA knowledge retrieval (Wikipedia + DuckDuckGo).

Neither source guarantees answers for arbitrary questions. Every candidate goes
through strict relevance and completeness checks so weak, ambiguous, or unrelated
snippets fall cleanly through to the free AI provider router.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass
from urllib.parse import quote

import httpx

logger = logging.getLogger("ask_cli_backend")

WIKIPEDIA_SUMMARY_URL = "https://en.wikipedia.org/api/rest_v1/page/summary/{title}"
WIKIPEDIA_SEARCH_URL = "https://en.wikipedia.org/w/rest.php/v1/search/page"
DUCKDUCKGO_INSTANT_URL = "https://api.duckduckgo.com/"

KNOWLEDGE_USER_AGENT = "ASK-CLI/1.0 (https://github.com/ask-cli; knowledge-lookup)"
MIN_CONFIDENCE_THRESHOLD = 0.65
MIN_WIKIPEDIA_CHARS = 120
MIN_DDG_CHARS = 80

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_STOPWORDS = frozenset(
    {
        "a", "an", "the", "is", "are", "was", "were", "of", "in", "on", "at",
        "to", "for", "and", "or", "by", "as", "be", "with", "that", "this",
        "from", "it", "what", "who", "when", "where", "how", "why", "define",
        "explain", "about", "tell", "me", "meaning", "definition", "overview",
        "concept", "history",
    }
)


@dataclass(frozen=True)
class KnowledgeResult:
    """Verified non-AI answer returned by Wikipedia or DuckDuckGo."""

    provider_id: str  # "wikipedia" | "duckduckgo"
    source_label: str  # "Wikipedia" | "DuckDuckGo"
    model: str
    answer: str
    title: str
    url: str | None
    confidence: float
    latency_ms: int


def _meaningful_tokens(text: str) -> set[str]:
    tokens = _TOKEN_RE.findall(text.lower())
    filtered = {tok for tok in tokens if tok not in _STOPWORDS and len(tok) >= 2}
    return filtered or {tok for tok in tokens if len(tok) >= 2}


def _token_match_score(query_tok: str, candidate_tokens: set[str]) -> float:
    """Return 1.0 for exact token match, 0.85 for 4+ char prefix match (e.g. algo -> algorithm)."""
    if query_tok in candidate_tokens:
        return 1.0
    if len(query_tok) >= 4:
        for cand in candidate_tokens:
            if cand.startswith(query_tok) or (len(cand) >= 4 and query_tok.startswith(cand)):
                return 0.85
    return 0.0


def compute_relevance_score(
    query_subject: str,
    title: str,
    extract: str,
    description: str = "",
) -> float:
    """Score how accurately a retrieved candidate answers `query_subject` (0.0–1.0)."""
    query_tokens = _meaningful_tokens(query_subject)
    if not query_tokens:
        return 0.0

    title_norm = " ".join(_TOKEN_RE.findall(title.lower()))
    subject_norm = " ".join(_TOKEN_RE.findall(query_subject.lower()))
    title_tokens = _meaningful_tokens(title)
    opening_text = f"{title} {description} {extract[:240]}"
    opening_tokens = _meaningful_tokens(opening_text)

    if subject_norm and subject_norm == title_norm:
        return 1.0

    # Reject a single-word query matching an unrelated multi-word proper noun
    # (e.g. "python" -> "Monty Python"), while allowing parenthetical titles
    # handled via Wikipedia search or explicit multi-word queries.
    if len(query_tokens) == 1 and len(title_tokens) > 1 and "(" not in title:
        return 0.35

    title_overlap = sum(_token_match_score(q, title_tokens) for q in query_tokens) / len(query_tokens)
    opening_overlap = sum(_token_match_score(q, opening_tokens) for q in query_tokens) / len(query_tokens)

    score = 0.0
    if subject_norm and subject_norm in title_norm:
        score = max(score, 0.9)
    score = max(score, (title_overlap * 0.72) + (opening_overlap * 0.28))

    # Penalize generic titles that contain lots of extra unrelated words.
    if title_tokens:
        precision = sum(_token_match_score(t, query_tokens) for t in title_tokens) / len(title_tokens)
        if title_overlap < 0.5 and precision < 0.5:
            score *= 0.65

    return round(min(1.0, max(0.0, score)), 2)


def _format_knowledge_markdown(title: str, body: str, url: str | None) -> str:
    parts = [f"### {title}", "", body.strip()]
    if url:
        parts.extend(["", f"Reference: {url}"])
    return "\n".join(parts)


class KnowledgeRetriever:
    """Retrieves verified factual summaries using a shared HTTPX AsyncClient."""

    def __init__(
        self,
        *,
        timeout_seconds: float = 4.0,
        min_confidence: float = MIN_CONFIDENCE_THRESHOLD,
        max_retries: int = 1,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.timeout_seconds = max(1.0, min(timeout_seconds, 15.0))
        self.min_confidence = min_confidence
        self.max_retries = max(0, min(max_retries, 1))
        self._client = client

    def set_client(self, client: httpx.AsyncClient | None) -> None:
        self._client = client

    async def _get_json(self, url: str, params: dict[str, str] | None = None) -> dict | None:
        headers = {"User-Agent": KNOWLEDGE_USER_AGENT, "Accept": "application/json"}
        attempts = 1 + self.max_retries
        for attempt in range(attempts):
            try:
                if self._client is not None:
                    response = await self._client.get(
                        url,
                        params=params,
                        headers=headers,
                        timeout=self.timeout_seconds,
                        follow_redirects=True,
                    )
                else:
                    async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                        response = await client.get(
                            url,
                            params=params,
                            headers=headers,
                            follow_redirects=True,
                        )
            except (httpx.TimeoutException, httpx.HTTPError) as exc:
                if attempt + 1 < attempts:
                    continue
                logger.debug("Knowledge fetch failed (%s)", type(exc).__name__)
                return None

            if response.status_code == 404:
                return None
            if response.status_code in (500, 502, 503, 504) and attempt + 1 < attempts:
                continue
            if response.status_code != 200:
                logger.debug("Knowledge fetch returned HTTP %d", response.status_code)
                return None

            try:
                data = response.json()
            except ValueError:
                return None
            return data if isinstance(data, dict) else None

        return None

    async def _fetch_wikipedia_summary(self, title: str, subject: str, started_at: float) -> KnowledgeResult | None:
        encoded = quote(title.strip().replace(" ", "_"), safe="")
        data = await self._get_json(WIKIPEDIA_SUMMARY_URL.format(title=encoded))
        if not data:
            return None

        page_type = str(data.get("type", "")).lower()
        if page_type == "disambiguation":
            return None

        extract = str(data.get("extract") or "").strip()
        if len(extract) < MIN_WIKIPEDIA_CHARS:
            return None

        page_title = str(data.get("title") or title).strip()
        description = str(data.get("description") or "").strip()
        confidence = compute_relevance_score(subject, page_title, extract, description)
        if confidence < self.min_confidence:
            logger.debug("Rejected Wikipedia candidate score=%.2f", confidence)
            return None

        content_urls = data.get("content_urls")
        page_url: str | None = None
        if isinstance(content_urls, dict):
            desktop = content_urls.get("desktop")
            if isinstance(desktop, dict) and isinstance(desktop.get("page"), str):
                page_url = desktop["page"].strip() or None

        latency_ms = int((time.monotonic() - started_at) * 1000)
        return KnowledgeResult(
            provider_id="wikipedia",
            source_label="Wikipedia",
            model="rest-v1",
            answer=_format_knowledge_markdown(page_title, extract, page_url),
            title=page_title,
            url=page_url,
            confidence=confidence,
            latency_ms=latency_ms,
        )

    async def lookup_wikipedia(self, subject: str) -> KnowledgeResult | None:
        """Attempt direct summary lookup on Wikipedia, then a narrow title search fallback."""
        started_at = time.monotonic()
        direct = await self._fetch_wikipedia_summary(subject, subject, started_at)
        if direct is not None:
            return direct

        search_data = await self._get_json(
            WIKIPEDIA_SEARCH_URL,
            params={"q": subject, "limit": "5"},
        )
        if not search_data:
            return None

        pages = search_data.get("pages")
        if not isinstance(pages, list):
            return None

        for page in pages[:5]:
            if not isinstance(page, dict):
                continue
            cand_title = str(page.get("title") or "").strip()
            if not cand_title:
                continue
            cand_desc = str(page.get("description") or "").strip()
            prelim = compute_relevance_score(subject, cand_title, cand_desc, cand_desc)
            if prelim < 0.45:
                continue
            summary = await self._fetch_wikipedia_summary(cand_title, subject, started_at)
            if summary is not None:
                return summary

        return None

    async def lookup_duckduckgo(self, subject: str) -> KnowledgeResult | None:
        """Query DuckDuckGo Instant Answer API and accept only complete relevant abstracts."""
        started_at = time.monotonic()
        data = await self._get_json(
            DUCKDUCKGO_INSTANT_URL,
            params={
                "q": subject,
                "format": "json",
                "no_html": "1",
                "skip_disambig": "1",
            },
        )
        if not data:
            return None

        # Reject disambiguation entries ("D") and empty/topic-list responses.
        result_type = str(data.get("Type") or "").upper()
        if result_type == "D":
            return None

        abstract = str(data.get("AbstractText") or "").strip()
        definition = str(data.get("Definition") or "").strip()
        body = abstract if len(abstract) >= MIN_DDG_CHARS else definition
        if len(body) < MIN_DDG_CHARS:
            return None

        heading = str(data.get("Heading") or subject).strip()
        url_raw = data.get("AbstractURL") or data.get("DefinitionURL")
        source_url = str(url_raw).strip() if isinstance(url_raw, str) and url_raw.strip() else None

        confidence = compute_relevance_score(subject, heading, body)
        if confidence < self.min_confidence:
            logger.debug("Rejected DuckDuckGo candidate score=%.2f", confidence)
            return None

        latency_ms = int((time.monotonic() - started_at) * 1000)
        return KnowledgeResult(
            provider_id="duckduckgo",
            source_label="DuckDuckGo",
            model="instant-answer",
            answer=_format_knowledge_markdown(heading, body, source_url),
            title=heading,
            url=source_url,
            confidence=confidence,
            latency_ms=latency_ms,
        )

    async def retrieve(self, subject: str) -> KnowledgeResult | None:
        """Try Wikipedia first, then DuckDuckGo Instant Answer, else return None."""
        cleaned = subject.strip()
        if not cleaned or len(cleaned) > 160:
            return None

        wiki = await self.lookup_wikipedia(cleaned)
        if wiki is not None:
            logger.info("Knowledge hit source=wikipedia confidence=%.2f latency_ms=%d", wiki.confidence, wiki.latency_ms)
            return wiki

        ddg = await self.lookup_duckduckgo(cleaned)
        if ddg is not None:
            logger.info("Knowledge hit source=duckduckgo confidence=%.2f latency_ms=%d", ddg.confidence, ddg.latency_ms)
            return ddg

        return None
