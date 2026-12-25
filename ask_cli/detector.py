"""Heuristics for deciding terminal display vs. automatic .md / .txt file generation."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Literal

from ask_cli.config import DEFAULT_MAX_TERMINAL_CHARS, DEFAULT_MAX_TERMINAL_LINES

_CODE_FENCE_RE = re.compile(r"```([^\n`]*)\n(.*?)```", re.DOTALL)
_HEADING_RE = re.compile(r"^#{1,6}\s+\S+", re.MULTILINE)
_TABLE_SEP_RE = re.compile(r"^\|?[\s:\-]+\|[\s:\-|]+\|?$", re.MULTILINE)
_LIST_ITEM_RE = re.compile(r"^(?:\s*[-*+]\s+|\s*\d+\.\s+)", re.MULTILINE)
_PROGRAM_MARKER_RE = re.compile(
    r"(?:if\s+__name__\s*==\s*['\"]__main__['\"]|"
    r"\bdef\s+main\s*\(|"
    r"\bint\s+main\s*\(|"
    r"\bpublic\s+static\s+void\s+main\s*\(|"
    r"\bfunc\s+main\s*\(|"
    r"\bfn\s+main\s*\(|"
    r"\bclass\s+[A-Z][A-Za-z0-9_]*\s*[:({])",
)


@dataclass(frozen=True)
class OutputDecision:
    """Decision returned by detect_output_target()."""

    save_to_file: bool
    extension: Literal[".md", ".txt"] | None
    format_label: Literal["Markdown", "Plain text"] | None
    reason: str
    char_count: int
    estimated_lines: int
    has_code_blocks: bool


def estimate_terminal_lines(text: str, terminal_width: int = 80) -> int:
    """Estimate how many terminal rows a response will occupy after line wrapping."""
    width = max(40, min(terminal_width, 160))
    total = 0
    for line in text.splitlines() or [""]:
        if not line:
            total += 1
        else:
            total += max(1, math.ceil(len(line) / width))
    return total


def _is_substantial_code(code_blocks: list[tuple[str, str]]) -> bool:
    if not code_blocks:
        return False

    total_non_empty_lines = 0
    for _, body in code_blocks:
        non_empty = [ln for ln in body.splitlines() if ln.strip()]
        line_count = len(non_empty)
        char_count = len(body.strip())
        total_non_empty_lines += line_count

        if line_count >= 18 or char_count >= 500:
            return True
        if line_count >= 10 and _PROGRAM_MARKER_RE.search(body):
            return True

    return total_non_empty_lines >= 25


def _has_markdown_structure(text: str) -> bool:
    if _TABLE_SEP_RE.search(text):
        return True
    headings = len(_HEADING_RE.findall(text))
    if headings >= 2:
        return True
    lists = len(_LIST_ITEM_RE.findall(text))
    if headings >= 1 and lists >= 3:
        return True
    return False


def detect_output_target(
    answer: str,
    *,
    max_chars: int = DEFAULT_MAX_TERMINAL_CHARS,
    max_lines: int = DEFAULT_MAX_TERMINAL_LINES,
    terminal_width: int = 80,
) -> OutputDecision:
    """Classify whether an answer should render in terminal or save to .md / .txt."""
    char_count = len(answer)
    estimated_lines = estimate_terminal_lines(answer, terminal_width=terminal_width)
    code_blocks = _CODE_FENCE_RE.findall(answer)
    has_code = bool(code_blocks)
    substantial_code = _is_substantial_code(code_blocks)

    if substantial_code:
        return OutputDecision(
            save_to_file=True,
            extension=".md",
            format_label="Markdown",
            reason="complete_code",
            char_count=char_count,
            estimated_lines=estimated_lines,
            has_code_blocks=True,
        )

    is_long = char_count > max_chars or estimated_lines > max_lines
    if not is_long:
        return OutputDecision(
            save_to_file=False,
            extension=None,
            format_label=None,
            reason="short_answer",
            char_count=char_count,
            estimated_lines=estimated_lines,
            has_code_blocks=has_code,
        )

    if has_code or _has_markdown_structure(answer):
        return OutputDecision(
            save_to_file=True,
            extension=".md",
            format_label="Markdown",
            reason="long_markdown",
            char_count=char_count,
            estimated_lines=estimated_lines,
            has_code_blocks=has_code,
        )

    return OutputDecision(
        save_to_file=True,
        extension=".txt",
        format_label="Plain text",
        reason="long_text",
        char_count=char_count,
        estimated_lines=estimated_lines,
        has_code_blocks=False,
    )
