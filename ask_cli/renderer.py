"""Lightweight zero-dependency terminal renderer (pure stdlib + optional ANSI)."""

from __future__ import annotations

import os
import re
import sys
from contextlib import contextmanager
from pathlib import Path

_BOLD_RE = re.compile(r"\*\*([^*\n]+)\*\*")
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")


def _supports_color(stream) -> bool:
    if os.getenv("NO_COLOR"):
        return False
    return bool(hasattr(stream, "isatty") and stream.isatty())


def _style(text: str, code: str, stream) -> str:
    if not _supports_color(stream):
        return text
    return f"\033[{code}m{text}\033[0m"


def _format_source_line(source: str | None, cached: bool = False) -> str | None:
    if not source:
        return None
    suffix = " (cached)" if cached else ""
    return f"Source: {source}{suffix}"


def _format_markdown_light(text: str, stream) -> str:
    """Apply subtle ANSI styling for headings, bold, and code blocks when TTY."""
    if not _supports_color(stream):
        return text

    out_lines: list[str] = []
    in_code = False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            in_code = not in_code
            out_lines.append(_style(line, "2", stream))
            continue
        if in_code:
            out_lines.append(_style(line, "36", stream))
            continue
        if line.startswith("#"):
            out_lines.append(_style(line.lstrip("# ").strip(), "1", stream))
            continue
        styled = _BOLD_RE.sub(lambda m: _style(m.group(1), "1", stream), line)
        styled = _INLINE_CODE_RE.sub(lambda m: _style(m.group(1), "36", stream), styled)
        out_lines.append(styled)
    return "\n".join(out_lines)


@contextmanager
def thinking_status(message: str = "Thinking..."):
    """Minimal transient status line on interactive TTYs (no spinner threads)."""
    is_tty = _supports_color(sys.stderr)
    if is_tty:
        sys.stderr.write(f"{message}")
        sys.stderr.flush()
    try:
        yield
    finally:
        if is_tty:
            sys.stderr.write("\r" + " " * len(message) + "\r")
            sys.stderr.flush()


def render_answer(
    answer: str,
    *,
    prefix: str | None = None,
    source: str | None = None,
    cached: bool = False,
) -> None:
    """Render a short/medium answer cleanly in the terminal."""
    if prefix:
        print(_style(prefix, "1", sys.stdout))
    print(_format_markdown_light(answer, sys.stdout))
    source_line = _format_source_line(source, cached=cached)
    if source_line:
        print(_style(source_line, "2", sys.stdout))


def render_file_saved(
    path: Path,
    format_label: str,
    char_count: int,
    *,
    source: str | None = None,
    cached: bool = False,
) -> None:
    """Display the clean file-generation notification specified by ASK CLI."""
    rel = f"./{path.name}"
    print("Answer generated successfully.\n")
    print(f"File: {rel}")
    print(f"Format: {format_label}")
    print(f"Characters: {char_count:,}")
    source_line = _format_source_line(source, cached=cached)
    if source_line:
        print(_style(source_line, "2", sys.stdout))


def render_error(message: str) -> None:
    """Print an understandable error message to stderr."""
    label = _style("Error:", "31", sys.stderr)
    print(f"{label} {message}", file=sys.stderr)


def render_warning(message: str) -> None:
    """Print a concise warning message to stderr."""
    label = _style("Warning:", "33", sys.stderr)
    print(f"{label} {message}", file=sys.stderr)
