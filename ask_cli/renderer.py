"""Minimal Rich terminal rendering helpers (loaded lazily for fast startup)."""

from __future__ import annotations

from pathlib import Path

from rich.console import Console
from rich.markdown import Markdown

_console: Console | None = None
_err_console: Console | None = None


def get_console() -> Console:
    global _console
    if _console is None:
        _console = Console()
    return _console


def get_err_console() -> Console:
    global _err_console
    if _err_console is None:
        _err_console = Console(stderr=True)
    return _err_console


def _format_source_line(source: str | None, cached: bool = False) -> str | None:
    if not source:
        return None
    suffix = " (cached)" if cached else ""
    return f"Source: {source}{suffix}"


def render_answer(
    answer: str,
    *,
    prefix: str | None = None,
    source: str | None = None,
    cached: bool = False,
) -> None:
    """Render a short/medium Markdown answer cleanly in the terminal."""
    console = get_console()
    if prefix:
        console.print(f"[bold]{prefix}[/bold]")
    console.print(Markdown(answer, code_theme="monokai"))
    source_line = _format_source_line(source, cached=cached)
    if source_line:
        console.print(f"[dim]{source_line}[/dim]")


def render_file_saved(
    path: Path,
    format_label: str,
    char_count: int,
    *,
    source: str | None = None,
    cached: bool = False,
) -> None:
    """Display the clean file-generation notification specified by ASK CLI."""
    console = get_console()
    rel = f"./{path.name}"
    console.print("Answer generated successfully.\n")
    console.print(f"File: {rel}")
    console.print(f"Format: {format_label}")
    console.print(f"Characters: {char_count:,}")
    source_line = _format_source_line(source, cached=cached)
    if source_line:
        console.print(f"[dim]{source_line}[/dim]")


def render_error(message: str) -> None:
    """Print an understandable error message to stderr without clutter."""
    err = get_err_console()
    err.print(f"[red]Error:[/red] {message}")


def render_warning(message: str) -> None:
    """Print a concise warning message."""
    err = get_err_console()
    err.print(f"[yellow]Warning:[/yellow] {message}")
