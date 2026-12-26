"""Intent-based query classification for knowledge-first routing.

Combines structural analysis (conversation depth, embedded code, stack traces,
error locations), action-target semantics, and lexical framing so coding,
debugging, custom implementation, comparison, and follow-up requests go straight
to AI instead of risking low-quality encyclopedia snippets.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum

from backend.providers.base import ChatMessage


class QueryIntent(str, Enum):
    """Supported routing intents for incoming ASK CLI queries."""

    FACTUAL = "factual"
    CONCEPTUAL_EXPLANATION = "conceptual_explanation"
    CODING = "coding"
    DEBUGGING = "debugging"
    CUSTOM_IMPLEMENTATION = "custom_implementation"
    COMPARISON = "comparison"
    CONVERSATIONAL_FOLLOWUP = "conversational_followup"
    CURRENT_INFORMATION = "current_information"
    CALCULATION_UTILITY = "calculation_utility"


@dataclass(frozen=True)
class IntentClassification:
    """Result returned by classify_intent()."""

    intent: QueryIntent
    confidence: float
    subject: str
    reason: str

    @property
    def allow_knowledge_lookup(self) -> bool:
        return self.intent in (QueryIntent.FACTUAL, QueryIntent.CONCEPTUAL_EXPLANATION)

    @property
    def cacheable(self) -> bool:
        return self.intent == QueryIntent.FACTUAL


_CODE_FENCE_RE = re.compile(r"```[\s\S]*?```")
_STACK_TRACE_RE = re.compile(
    r"(?:traceback \(most recent call last\)|"
    r"file \".+\", line \d+|"
    r"at\s+[A-Za-z0-9_$.]+\([^)]*:\d+:\d+\)|"
    r"\b(?:syntaxerror|typeerror|valueerror|keyerror|indexerror|nameerror|"
    r"attributeerror|importerror|modulenotfounderror|zerodivisionerror|"
    r"runtimeerror|nullpointerexception|segmentation fault|segfault|"
    r"undefined reference|compilation error|stack overflow|exception in thread)\b)",
    re.IGNORECASE,
)
_INLINE_CODE_RE = re.compile(r"`[^`\n]{2,}`")
_MULTILINE_CODE_RE = re.compile(
    r"(?:^\s*(?:def|class|function|const|let|var|import|from|public|private|#include|SELECT|INSERT|UPDATE|DELETE)\b)",
    re.MULTILINE,
)

_FOLLOWUP_RE = re.compile(
    r"^(?:and\b|also\b|now\b|then\b|so\b|but\b|what about\b|how about\b|"
    r"explain (?:more|further|that|this|it)\b|elaborate\b|expand on\b|"
    r"give (?:me )?(?:an|another) example\b|show (?:me )?(?:an|another) example\b|"
    r"why (?:does|is|did) (?:it|that|this)\b|can you (?:clarify|simplify|expand|fix that)\b|"
    r"continue\b|more details\b)",
    re.IGNORECASE,
)

_DEBUG_VERB_RE = re.compile(
    r"\b(?:debug|fix|troubleshoot|diagnose|resolve|why (?:is|does|am) (?:my|this|it|the)|"
    r"not working|doesn't work|does not work|won't compile|fails? to|error (?:in|when|while)|"
    r"crash(?:es|ing)?|broken|bug in|unexpected output|wrong output|failing test)\b",
    re.IGNORECASE,
)

_COMPARISON_RE = re.compile(
    r"(?:\bdifference(?:s)? between\b|\bcompare\b|\bcomparison between\b|"
    r"\bvs\.?\b|\bversus\b|\bpros and cons\b|\btrade-?offs?\b|"
    r"\bwhen (?:to|should i) use\b|\bwhich is better\b|\bbetter than\b)",
    re.IGNORECASE,
)

_CUSTOM_IMPL_RE = re.compile(
    r"\b(?:build (?:a|an|me)|design (?:a|an|me)|create (?:a|an|me)|"
    r"architect|step[- ]by[- ]step guide|for my (?:app|project|api|website|backend|cli|code)|"
    r"with (?:an? )?(?:full |complete |working |runnable )?(?:example|implementation|code|demo|program)|"
    r"using (?:python|java|c\+\+|javascript|typescript|rust|go|sql|fastapi|django|flask|react|node)\b|"
    r"end[- ]to[- ]end|production[- ]ready|scaffold|refactor|optimize (?:my|this))\b",
    re.IGNORECASE,
)

_CODE_ACTION_RE = re.compile(
    r"\b(?:write|implement|code|program|script|generate|convert|translate|refactor|rewrite|"
    r"solve|parse|query|regex|sql|function|class|method|snippet|algorithm in|solution in)\b",
    re.IGNORECASE,
)

_PROG_LANG_RE = re.compile(
    r"\b(?:python|javascript|typescript|java|c\+\+|cpp|c#|csharp|rust|golang|kotlin|swift|"
    r"ruby|php|sql|bash|powershell|shell|html|css|json|yaml|regex|dockerfile|fastapi|react|"
    r"node\.?js|django|flask|pandas|numpy)\b|\bin c\b",
    re.IGNORECASE,
)

_CURRENT_INFO_RE = re.compile(
    r"\b(?:today|yesterday|tomorrow|tonight|right now|currently|latest|newest|recent|"
    r"this (?:week|month|year)|breaking news|weather in|stock price|price of|"
    r"exchange rate|score of|who won|current (?:president|ceo|prime minister|version)|"
    r"202[6-9]\s+news|as of now)\b",
    re.IGNORECASE,
)

_CALC_UTILITY_RE = re.compile(
    r"^(?:(?:what is|calculate|compute|evaluate)\s+)?[\d\s().,+\-*/%^]+(?:\?|\s*=\s*)?$",
    re.IGNORECASE,
)

_CONCEPT_LEAD_RE = re.compile(
    r"^(?:explain\s+(?:the concept of\s+)?|how does\s+.+\s+work|overview of\s+)",
    re.IGNORECASE,
)

_FACTUAL_LEAD_RE = re.compile(
    r"^(?:what (?:is|are|was|were)\s+(?:a |an |the )?|"
    r"who (?:is|are|was|were)\s+(?:a |an |the )?|"
    r"when (?:did|was|were|is)\s+(?:a |an |the )?|"
    r"where (?:is|are|was|were|did)\s+(?:a |an |the )?|"
    r"define\s+|"
    r"definition of\s+|"
    r"explain\s+(?:the concept of\s+)?|"
    r"tell me about\s+|"
    r"overview of\s+|"
    r"meaning of\s+|"
    r"history of\s+)",
    re.IGNORECASE,
)

_SPECIFIC_FACT_QUESTION_RE = re.compile(
    r"^(?:who\s+(?:made|created|invented|built|developed|founded|discovered|wrote|designed)\b|"
    r".*\band\s+(?:when|where|why|how)\b)",
    re.IGNORECASE,
)

_SUBJECT_TRAILING_NOISE_RE = re.compile(
    r"\s*(?:\b(?:in short|briefly|simply|in simple terms|"
    r"in detail|please|overview|meaning)\b|[?!.]+)+\s*$",
    re.IGNORECASE,
)

_HOW_TO_RE = re.compile(r"^(?:how (?:do i|to|can i|would i|should i))\b", re.IGNORECASE)
_OPINION_OR_PERSONAL_RE = re.compile(
    r"\b(?:my |our |should i|recommend|best way to|help me|summarize this|review this|"
    r"email|essay|letter|story|poem|resume|cover letter|calculate|solve for)\b",
    re.IGNORECASE,
)


def extract_subject(question: str) -> str:
    """Strip common question framing to produce a clean encyclopedia lookup subject."""
    cleaned = " ".join(question.strip().split())
    stripped = _FACTUAL_LEAD_RE.sub("", cleaned).strip()
    stripped = _SUBJECT_TRAILING_NOISE_RE.sub("", stripped).strip()
    stripped = stripped.strip("\"' ")
    return stripped or cleaned.strip("?!. ")


def _score_signals(text: str) -> dict[QueryIntent, float]:
    """Compute weighted intent evidence across structural and semantic cues."""
    scores: dict[QueryIntent, float] = {
        QueryIntent.FACTUAL: 0.0,
        QueryIntent.CONCEPTUAL_EXPLANATION: 0.0,
        QueryIntent.CODING: 0.0,
        QueryIntent.DEBUGGING: 0.0,
        QueryIntent.CUSTOM_IMPLEMENTATION: 0.0,
        QueryIntent.COMPARISON: 0.0,
        QueryIntent.CONVERSATIONAL_FOLLOWUP: 0.0,
        QueryIntent.CURRENT_INFORMATION: 0.0,
        QueryIntent.CALCULATION_UTILITY: 0.0,
    }

    has_code_fence = bool(_CODE_FENCE_RE.search(text))
    has_stack_trace = bool(_STACK_TRACE_RE.search(text))
    has_inline_code = bool(_INLINE_CODE_RE.search(text))
    has_multiline_code = len(text.splitlines()) >= 3 and bool(_MULTILINE_CODE_RE.search(text))

    # Pure arithmetic expression -> calculation utility (never needs Wikipedia).
    if any(ch.isdigit() for ch in text) and any(op in text for op in "+-*/%^") and _CALC_UTILITY_RE.match(text.strip()):
        scores[QueryIntent.CALCULATION_UTILITY] += 1.0

    # Time-sensitive / current-information queries must not return stale encyclopedia summaries.
    if _CURRENT_INFO_RE.search(text):
        scores[QueryIntent.CURRENT_INFORMATION] += 0.95

    if has_stack_trace:
        scores[QueryIntent.DEBUGGING] += 1.0
    if _DEBUG_VERB_RE.search(text):
        scores[QueryIntent.DEBUGGING] += 0.85
    if (has_code_fence or has_multiline_code) and ("?" in text or _DEBUG_VERB_RE.search(text)):
        scores[QueryIntent.DEBUGGING] += 0.45

    if _CUSTOM_IMPL_RE.search(text):
        scores[QueryIntent.CUSTOM_IMPLEMENTATION] += 0.9

    has_code_action = bool(_CODE_ACTION_RE.search(text))
    has_prog_lang = bool(_PROG_LANG_RE.search(text))
    if has_code_action and has_prog_lang:
        scores[QueryIntent.CODING] += 1.0
    elif has_code_action and (has_inline_code or has_code_fence or len(text.split()) >= 4):
        scores[QueryIntent.CODING] += 0.75
    elif has_code_fence or has_multiline_code:
        scores[QueryIntent.CODING] += 0.7

    if _COMPARISON_RE.search(text):
        scores[QueryIntent.COMPARISON] += 0.9

    if _SPECIFIC_FACT_QUESTION_RE.search(text.strip()):
        # Specific creator/multi-part questions ("who made X and when?") are
        # answered much more accurately by AI than by generic topic summaries.
        scores[QueryIntent.CUSTOM_IMPLEMENTATION] += 0.85

    if _FOLLOWUP_RE.search(text.strip()):
        scores[QueryIntent.CONVERSATIONAL_FOLLOWUP] += 0.8

    # Distinguish conceptual explanations from pure factual definitions.
    word_count = len(text.split())
    stripped_text = text.strip()
    if (
        _CONCEPT_LEAD_RE.search(stripped_text)
        and not _CUSTOM_IMPL_RE.search(text)
        and not _FOLLOWUP_RE.search(stripped_text)
    ):
        scores[QueryIntent.CONCEPTUAL_EXPLANATION] += 0.82
        scores[QueryIntent.FACTUAL] += 0.75
    elif _FACTUAL_LEAD_RE.search(stripped_text):
        scores[QueryIntent.FACTUAL] += 0.8
    elif 1 <= word_count <= 5 and not has_code_fence and not has_inline_code and not has_stack_trace:
        scores[QueryIntent.FACTUAL] += 0.65

    if _HOW_TO_RE.search(stripped_text):
        scores[QueryIntent.CUSTOM_IMPLEMENTATION] += 0.65
        scores[QueryIntent.FACTUAL] -= 0.4
        scores[QueryIntent.CONCEPTUAL_EXPLANATION] -= 0.4

    if _OPINION_OR_PERSONAL_RE.search(text):
        scores[QueryIntent.CUSTOM_IMPLEMENTATION] += 0.6
        scores[QueryIntent.FACTUAL] -= 0.5
        scores[QueryIntent.CONCEPTUAL_EXPLANATION] -= 0.5

    if word_count > 22:
        # Long natural-language questions are rarely answered well by a short wiki summary.
        scores[QueryIntent.FACTUAL] -= 0.35
        scores[QueryIntent.CONCEPTUAL_EXPLANATION] -= 0.35

    # Mixed-intent safeguard: explicit code/debug/custom/current/calc cues suppress knowledge routing.
    non_factual_peak = max(
        scores[QueryIntent.CODING],
        scores[QueryIntent.DEBUGGING],
        scores[QueryIntent.CUSTOM_IMPLEMENTATION],
        scores[QueryIntent.COMPARISON],
        scores[QueryIntent.CURRENT_INFORMATION],
        scores[QueryIntent.CALCULATION_UTILITY],
    )
    if non_factual_peak >= 0.6:
        scores[QueryIntent.FACTUAL] = 0.0
        scores[QueryIntent.CONCEPTUAL_EXPLANATION] = 0.0

    return scores


def classify_intent(messages: list[ChatMessage]) -> IntentClassification:
    """Classify the latest user turn using conversation context and multi-signal scoring."""
    if not messages:
        return IntentClassification(
            intent=QueryIntent.CUSTOM_IMPLEMENTATION,
            confidence=0.0,
            subject="",
            reason="empty_messages",
        )

    latest = messages[-1].content.strip()
    subject = extract_subject(latest)

    # Active multi-turn conversations always go directly to AI for continuity.
    non_system_turns = [m for m in messages if m.role != "system"]
    if len(non_system_turns) > 1:
        return IntentClassification(
            intent=QueryIntent.CONVERSATIONAL_FOLLOWUP,
            confidence=1.0,
            subject=subject,
            reason="active_conversation",
        )

    scores = _score_signals(latest)

    # Precedence order breaks ties conservatively toward AI when quality could suffer.
    precedence = (
        QueryIntent.CALCULATION_UTILITY,
        QueryIntent.DEBUGGING,
        QueryIntent.CODING,
        QueryIntent.CUSTOM_IMPLEMENTATION,
        QueryIntent.CURRENT_INFORMATION,
        QueryIntent.COMPARISON,
        QueryIntent.CONVERSATIONAL_FOLLOWUP,
        QueryIntent.CONCEPTUAL_EXPLANATION,
        QueryIntent.FACTUAL,
    )
    best_intent = QueryIntent.CUSTOM_IMPLEMENTATION
    best_score = 0.0
    for intent in precedence:
        if scores[intent] > best_score:
            best_score = scores[intent]
            best_intent = intent

    if best_score < 0.5:
        return IntentClassification(
            intent=QueryIntent.CUSTOM_IMPLEMENTATION,
            confidence=0.5,
            subject=subject,
            reason="ambiguous_default_to_ai",
        )

    reason_map = {
        QueryIntent.CALCULATION_UTILITY: "calculation_utility_request",
        QueryIntent.DEBUGGING: "error_or_debug_request",
        QueryIntent.CODING: "code_generation_request",
        QueryIntent.CUSTOM_IMPLEMENTATION: "custom_or_howto_request",
        QueryIntent.CURRENT_INFORMATION: "current_information_request",
        QueryIntent.COMPARISON: "comparison_request",
        QueryIntent.CONVERSATIONAL_FOLLOWUP: "standalone_followup_phrasing",
        QueryIntent.CONCEPTUAL_EXPLANATION: "conceptual_explanation_lookup",
        QueryIntent.FACTUAL: "factual_concept_lookup",
    }
    confidence = round(min(1.0, max(0.0, best_score)), 2)
    return IntentClassification(
        intent=best_intent,
        confidence=confidence,
        subject=subject,
        reason=reason_map[best_intent],
    )
