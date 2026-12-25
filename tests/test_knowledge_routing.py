"""Mocked tests for intent classification, Wikipedia/DuckDuckGo retrieval, TTL cache, and --ai bypass."""

from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.cache import AnswerTTLCache, normalize_cache_key
from backend.intent import QueryIntent, classify_intent, extract_subject
from backend.knowledge import KnowledgeRetriever, KnowledgeResult, compute_relevance_score
from backend.main import create_app
from backend.providers.base import BaseProvider, ChatMessage, ProviderResult
from backend.router import ProviderRouter
from tests.conftest import TEST_PASSWORD


class _CountingStubProvider(BaseProvider):
    def __init__(self, spec, reply: str = "AI generated answer"):
        super().__init__(spec=spec, api_key="dummy-key", model=spec.model)
        self.calls = 0
        self.reply = reply

    async def generate_answer(
        self, messages: list[ChatMessage], model_override: str | None = None
    ) -> ProviderResult:
        self.calls += 1
        return ProviderResult(
            provider_id=self.id,
            model=model_override or self.model,
            answer=self.reply,
            latency_ms=15,
        )


def _login_headers(client: TestClient) -> dict[str, str]:
    resp = client.post("/auth/login", json={"password": TEST_PASSWORD})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


# --- Intent classification tests ---


@pytest.mark.parametrize(
    "query,expected_intent",
    [
        ("What is dynamic programming?", QueryIntent.FACTUAL),
        ("Who was Ada Lovelace?", QueryIntent.FACTUAL),
        ("Who invented Python?", QueryIntent.CUSTOM_IMPLEMENTATION),
        ("Define recursion", QueryIntent.FACTUAL),
        ("TCP", QueryIntent.FACTUAL),
        ("Write a Python program to implement merge sort", QueryIntent.CODING),
        ("Implement binary search in C", QueryIntent.CODING),
        ("Traceback (most recent call last):\n  File 'a.py', line 3\nTypeError: bad", QueryIntent.DEBUGGING),
        ("Why is my loop not working?", QueryIntent.DEBUGGING),
        ("Build a REST API using FastAPI and JWT authentication", QueryIntent.CUSTOM_IMPLEMENTATION),
        ("Explain merge sort with complete implementation in C", QueryIntent.CUSTOM_IMPLEMENTATION),
        ("What is the difference between TCP and UDP?", QueryIntent.COMPARISON),
        ("Merge sort vs quick sort", QueryIntent.COMPARISON),
        ("Explain more about that", QueryIntent.CONVERSATIONAL_FOLLOWUP),
        # Mixed intent must go to AI so quality never degrades.
        ("What is JWT and write a Python example?", QueryIntent.CODING),
    ],
)
def test_intent_classifier_all_categories(query: str, expected_intent: QueryIntent):
    result = classify_intent([ChatMessage("user", query)])
    assert result.intent == expected_intent


def test_active_conversation_always_classified_as_followup():
    messages = [
        ChatMessage("user", "What is TCP?"),
        ChatMessage("assistant", "TCP is a transport protocol."),
        ChatMessage("user", "What is UDP?"),
    ]
    result = classify_intent(messages)
    assert result.intent == QueryIntent.CONVERSATIONAL_FOLLOWUP
    assert result.allow_knowledge_lookup is False
    assert result.cacheable is False


def test_extract_subject_cleans_question_framing():
    assert extract_subject("What is dynamic programming?") == "dynamic programming"
    assert extract_subject("Define recursion please.") == "recursion"


def test_specific_creator_and_multipart_question_routes_to_ai():
    result = classify_intent([ChatMessage("user", "who made python and when?")])
    assert result.allow_knowledge_lookup is False
    assert result.intent == QueryIntent.CUSTOM_IMPLEMENTATION


def test_single_word_subject_rejects_unrelated_multiword_proper_noun():
    # "python" must NOT match "Monty Python".
    score = compute_relevance_score(
        "python",
        "Monty Python",
        "Monty Python were a British comedy troupe formed in 1969.",
    )
    assert score < 0.5


# --- Relevance scoring & KnowledgeRetriever tests ---


def test_relevance_score_accepts_match_and_rejects_unrelated():
    high = compute_relevance_score(
        "dynamic programming",
        "Dynamic programming",
        "Dynamic programming is both a mathematical optimization method and an algorithmic paradigm.",
    )
    low = compute_relevance_score(
        "dynamic programming",
        "Banana bread",
        "Banana bread is a type of sweet bread made from mashed bananas.",
    )
    assert high >= 0.9
    assert low < 0.3


async def test_wikipedia_direct_hit():
    def handler(request: httpx.Request) -> httpx.Response:
        assert "/page/summary/dynamic_programming" in str(request.url).lower()
        return httpx.Response(
            200,
            json={
                "type": "standard",
                "title": "Dynamic programming",
                "description": "Mathematical and algorithmic optimization method",
                "extract": (
                    "Dynamic programming is both a mathematical optimization method and an algorithmic "
                    "paradigm. The method was developed by Richard Bellman in the 1950s and simplifies "
                    "a complicated problem by breaking it down into simpler sub-problems."
                ),
                "content_urls": {
                    "desktop": {"page": "https://en.wikipedia.org/wiki/Dynamic_programming"}
                },
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        retriever = KnowledgeRetriever(client=client)
        result = await retriever.lookup_wikipedia("dynamic programming")

    assert result is not None
    assert result.provider_id == "wikipedia"
    assert result.source_label == "Wikipedia"
    assert "Richard Bellman" in result.answer
    assert "https://en.wikipedia.org/wiki/Dynamic_programming" in result.answer


async def test_wikipedia_rejects_disambiguation_and_stubs():
    def disambig(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "type": "disambiguation",
                "title": "Python",
                "extract": "Python may refer to a snake, a programming language, or a comedy group. " * 4,
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(disambig)) as client:
        retriever = KnowledgeRetriever(client=client)
        assert await retriever._fetch_wikipedia_summary("Python", "Python", 0.0) is None


async def test_wikipedia_search_fallback_after_404():
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "/page/summary/dijkstra_algo" in url:
            return httpx.Response(404)
        if "/search/page" in url:
            return httpx.Response(
                200,
                json={
                    "pages": [
                        {
                            "title": "Dijkstra's algorithm",
                            "description": "Algorithm for finding shortest paths",
                        }
                    ]
                },
            )
        if "Dijkstra" in url:
            return httpx.Response(
                200,
                json={
                    "type": "standard",
                    "title": "Dijkstra's algorithm",
                    "description": "Shortest path graph algorithm",
                    "extract": (
                        "Dijkstra's algorithm is an algorithm for finding the shortest paths between "
                        "nodes in a weighted graph, which may represent, for example, road networks. "
                        "It was conceived by Edsger W. Dijkstra in 1956."
                    ),
                },
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        retriever = KnowledgeRetriever(client=client)
        result = await retriever.lookup_wikipedia("dijkstra algo")

    assert result is not None
    assert result.title == "Dijkstra's algorithm"


async def test_duckduckgo_hit_and_rejection_rules():
    def good_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "Type": "A",
                "Heading": "Transmission Control Protocol",
                "AbstractText": (
                    "The Transmission Control Protocol is one of the main protocols of the Internet "
                    "protocol suite. It provides reliable, ordered, and error-checked delivery of a stream of octets."
                ),
                "AbstractURL": "https://en.wikipedia.org/wiki/Transmission_Control_Protocol",
            },
        )

    def disambig_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "Type": "D",
                "Heading": "TCP",
                "AbstractText": "TCP may refer to many different things across domains and disciplines." * 3,
            },
        )

    def irrelevant_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "Type": "A",
                "Heading": "Sourdough bread",
                "AbstractText": "Sourdough bread is made by the fermentation of dough using wild lactobacilli and yeast." * 3,
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(good_handler)) as client:
        res = await KnowledgeRetriever(client=client).lookup_duckduckgo("Transmission Control Protocol")
        assert res is not None
        assert res.source_label == "DuckDuckGo"

    async with httpx.AsyncClient(transport=httpx.MockTransport(disambig_handler)) as client:
        assert await KnowledgeRetriever(client=client).lookup_duckduckgo("TCP") is None

    async with httpx.AsyncClient(transport=httpx.MockTransport(irrelevant_handler)) as client:
        assert await KnowledgeRetriever(client=client).lookup_duckduckgo("Binary tree") is None


async def test_knowledge_retriever_handles_timeout_and_bad_json():
    def timeout_handler(_: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timeout")

    def bad_json_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="{broken")

    async with httpx.AsyncClient(transport=httpx.MockTransport(timeout_handler)) as c1:
        assert await KnowledgeRetriever(client=c1, max_retries=0).retrieve("TCP") is None

    async with httpx.AsyncClient(transport=httpx.MockTransport(bad_json_handler)) as c2:
        assert await KnowledgeRetriever(client=c2, max_retries=0).retrieve("TCP") is None


# --- Bounded TTL cache tests ---


def test_ttl_cache_normalization_expiry_and_lru_eviction():
    cache = AnswerTTLCache(max_entries=2, ttl_seconds=60)
    cache.set("What is TCP?", answer="TCP answer", source="Wikipedia", provider="wikipedia", model="rest-v1", now=100.0)

    # Normalized lookup hits despite casing/punctuation/whitespace differences.
    hit = cache.get("  what   is tcp  ", now=120.0)
    assert hit is not None
    assert hit.answer == "TCP answer"
    # Raw text is never stored as a key.
    assert "What is TCP?" not in cache._store
    assert normalize_cache_key("What is TCP?") in cache._store

    # Expires after TTL.
    assert cache.get("what is tcp", now=161.0) is None

    # Bounded LRU eviction keeps at most 2 entries.
    cache.set("Q1", answer="A1", source="Wikipedia", provider="wikipedia", model="rest-v1", now=200.0)
    cache.set("Q2", answer="A2", source="Wikipedia", provider="wikipedia", model="rest-v1", now=201.0)
    cache.get("Q1", now=202.0)  # touch Q1 so Q2 becomes least-recently-used
    cache.set("Q3", answer="A3", source="Wikipedia", provider="wikipedia", model="rest-v1", now=203.0)
    assert cache.get("Q2", now=204.0) is None
    assert cache.get("Q1", now=204.0) is not None
    assert cache.get("Q3", now=204.0) is not None


# --- End-to-end backend /ask routing tests ---


def test_backend_knowledge_first_cache_and_ai_override(backend_settings):
    gemini_spec = backend_settings.provider_specs[0]
    stub_ai = _CountingStubProvider(gemini_spec, reply="Fresh Gemini answer")
    router = ProviderRouter([stub_ai], system_prompt=backend_settings.system_prompt)
    cache = AnswerTTLCache(max_entries=500, ttl_seconds=21600)

    knowledge_calls = []

    class _FakeRetriever(KnowledgeRetriever):
        async def retrieve(self, subject: str):
            knowledge_calls.append(subject)
            if subject.lower() == "dynamic programming":
                return KnowledgeResult(
                    provider_id="wikipedia",
                    source_label="Wikipedia",
                    model="rest-v1",
                    answer="### Dynamic programming\n\nDynamic programming breaks problems down.",
                    title="Dynamic programming",
                    url="https://en.wikipedia.org/wiki/Dynamic_programming",
                    confidence=1.0,
                    latency_ms=42,
                )
            return None

    app = create_app(
        settings=backend_settings,
        router=router,
        knowledge_retriever=_FakeRetriever(),
        answer_cache=cache,
    )

    with TestClient(app) as client:
        headers = _login_headers(client)

        # 1. Factual hit -> Wikipedia (0 AI calls).
        r1 = client.post("/ask", json={"question": "What is dynamic programming?"}, headers=headers)
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["source"] == "Wikipedia"
        assert d1["cached"] is False
        assert stub_ai.calls == 0

        # 2. Repeat factual question -> TTL cache hit (0 extra Wikipedia calls, 0 AI calls).
        r2 = client.post("/ask", json={"question": "what is dynamic programming"}, headers=headers)
        assert r2.status_code == 200
        d2 = r2.json()
        assert d2["source"] == "Wikipedia"
        assert d2["cached"] is True
        assert len(knowledge_calls) == 1
        assert stub_ai.calls == 0

        # 3. --ai override bypasses BOTH cache and Wikipedia!
        r3 = client.post(
            "/ask",
            json={"question": "What is dynamic programming?", "force_ai": True},
            headers=headers,
        )
        assert r3.status_code == 200
        d3 = r3.json()
        assert d3["source"] == "Gemini"
        assert d3["cached"] is False
        assert stub_ai.calls == 1
        assert len(knowledge_calls) == 1

        # 4. Coding request bypasses knowledge & is NEVER cached.
        r4 = client.post("/ask", json={"question": "Write merge sort in Python"}, headers=headers)
        assert r4.status_code == 200
        assert r4.json()["source"] == "Gemini"
        assert r4.json()["intent"] == "coding"
        r5 = client.post("/ask", json={"question": "Write merge sort in Python"}, headers=headers)
        assert r5.json()["cached"] is False
        assert stub_ai.calls == 3
        assert len(knowledge_calls) == 1

        # 5. Active conversation follow-up bypasses knowledge & cache.
        r6 = client.post(
            "/ask",
            json={
                "messages": [
                    {"role": "user", "content": "What is dynamic programming?"},
                    {"role": "assistant", "content": "It is an optimization technique."},
                    {"role": "user", "content": "What is dynamic programming?"},
                ]
            },
            headers=headers,
        )
        assert r6.status_code == 200
        assert r6.json()["source"] == "Gemini"
        assert r6.json()["cached"] is False
        assert r6.json()["intent"] == "conversational_followup"
        assert stub_ai.calls == 4

        # 6. Factual miss falls back cleanly to AI and attributes Source: Gemini.
        r7 = client.post("/ask", json={"question": "What is zyxqvut non-existent concept?"}, headers=headers)
        assert r7.status_code == 200
        assert r7.json()["source"] == "Gemini"
        assert len(knowledge_calls) == 2
        assert stub_ai.calls == 5
