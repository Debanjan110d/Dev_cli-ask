"""ASK CLI command-line interface.

Designed for fast startup (lazy imports for Rich, HTTPX, and keyring) and
minimal, readable terminal output.

Commands:
  ask "Your question here"
  ask chat
  ask login
  ask logout
  ask uninstall
"""

from __future__ import annotations

import getpass
import shutil
import sys
from typing import Optional

import typer

from ask_cli import __version__

app = typer.Typer(
    name="ask",
    help="Private AI-powered command-line assistant.",
    add_completion=False,
    no_args_is_help=True,
)

_SUBCOMMANDS = frozenset({"ask", "chat", "login", "logout", "uninstall"})
_TOP_LEVEL_FLAGS = frozenset({"-h", "--help", "-v", "--version"})
_MAX_CHAT_HISTORY_MESSAGES = 16
_MAX_CHAT_HISTORY_CHARS = 24000


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"ASK CLI v{__version__}")
        raise typer.Exit()


@app.callback()
def main_callback(
    version: Optional[bool] = typer.Option(
        None,
        "--version",
        "-v",
        help="Show the ASK CLI version and exit.",
        callback=_version_callback,
        is_eager=True,
    ),
) -> None:
    """ASK CLI — lightweight private AI assistant for your terminal."""


def _handle_answer(
    answer: str,
    *,
    prefix: str | None = None,
    max_chars: int,
    max_lines: int,
    source: str | None = None,
    cached: bool = False,
) -> None:
    """Display short answers in the terminal; auto-save long or complete-code answers."""
    from ask_cli.detector import detect_output_target
    from ask_cli.file_manager import FileSaveError, save_answer_file
    from ask_cli.renderer import render_answer, render_file_saved, render_warning

    width = shutil.get_terminal_size((80, 24)).columns
    decision = detect_output_target(
        answer,
        max_chars=max_chars,
        max_lines=max_lines,
        terminal_width=width,
    )

    if not decision.save_to_file or decision.extension is None:
        render_answer(answer, prefix=prefix, source=source, cached=cached)
        return

    try:
        saved = save_answer_file(answer, decision.extension)
    except FileSaveError as exc:
        render_warning(f"{exc} Displaying answer in terminal instead.")
        render_answer(answer, prefix=prefix, source=source, cached=cached)
        return

    if prefix:
        typer.echo(prefix)
    render_file_saved(
        saved.path,
        saved.format_label,
        saved.char_count,
        source=source,
        cached=cached,
    )


def _require_ready_session():
    """Load config and valid non-expired token, or print a clear login hint."""
    from ask_cli.auth import load_token
    from ask_cli.config import load_config
    from ask_cli.renderer import render_error

    try:
        cfg = load_config()
    except ValueError as exc:
        render_error(str(exc))
        raise typer.Exit(1)

    if not cfg.backend_url:
        render_error("Backend URL is not configured yet. Run `ask login` first.")
        raise typer.Exit(1)

    cred = load_token()
    if cred is None:
        render_error("You are not logged in. Run `ask login` first.")
        raise typer.Exit(1)
    if cred.is_expired():
        render_error("Your session has expired. Run `ask login` to authenticate again.")
        raise typer.Exit(1)
    return cfg, cred


def _trim_history(messages: list[dict[str, str]]) -> list[dict[str, str]]:
    """Keep interactive session context bounded without discarding the latest turn."""
    trimmed = messages[-_MAX_CHAT_HISTORY_MESSAGES:]
    while len(trimmed) > 1 and sum(len(m["content"]) for m in trimmed) > _MAX_CHAT_HISTORY_CHARS:
        trimmed = trimmed[2:] if len(trimmed) >= 3 else trimmed[1:]
    return trimmed


@app.command(name="login", help="Authenticate with your private ASK CLI backend.")
def login_command(
    backend_url: Optional[str] = typer.Option(
        None,
        "--backend",
        "-b",
        help="Private HTTPS backend URL (saved for future commands).",
    ),
) -> None:
    from ask_cli.auth import save_token
    from ask_cli.client import AskClient, ClientError
    from ask_cli.config import load_config, save_config, validate_backend_url
    from ask_cli.renderer import render_error

    try:
        cfg = load_config()
    except ValueError:
        from ask_cli.config import ClientConfig

        cfg = ClientConfig()

    target_url = (backend_url or cfg.backend_url).strip()
    if not target_url:
        target_url = typer.prompt("Backend URL (e.g. https://your-backend.onrender.com)").strip()

    try:
        validated_url = validate_backend_url(target_url)
    except ValueError as exc:
        render_error(str(exc))
        raise typer.Exit(1)

    try:
        password = getpass.getpass("Access password: ")
    except (EOFError, KeyboardInterrupt):
        typer.echo("\nLogin cancelled.")
        raise typer.Exit(130)

    if not password:
        render_error("Password cannot be empty.")
        raise typer.Exit(1)

    try:
        with AskClient(validated_url, timeout_seconds=cfg.request_timeout_seconds) as client:
            result = client.login(password)
    except ClientError as exc:
        render_error(exc.message)
        raise typer.Exit(1)

    cfg.backend_url = validated_url
    save_config(cfg)
    storage = save_token(result.access_token, expires_in=result.expires_in)

    typer.echo("Login successful.")
    if storage == "file":
        typer.echo("Note: OS keyring unavailable; session token saved in a restricted local file.")


@app.command(name="logout", help="Revoke and remove your local session token.")
def logout_command() -> None:
    from ask_cli.auth import clear_token, load_token
    from ask_cli.client import AskClient, ClientError
    from ask_cli.config import load_config
    from ask_cli.renderer import render_warning

    cred = load_token()
    if cred is not None:
        try:
            cfg = load_config()
            if cfg.backend_url:
                with AskClient(cfg.backend_url, timeout_seconds=15.0, max_cold_start_retries=0) as client:
                    client.logout(cred.token)
        except (ValueError, ClientError):
            render_warning("Could not notify backend to revoke token; clearing local session anyway.")

    clear_token()
    typer.echo("Logged out successfully.")


@app.command(name="ask", help="Ask a single question directly from the terminal.")
def ask_command(
    question: list[str] = typer.Argument(..., help="Your question in natural language."),
    force_ai: bool = typer.Option(
        False,
        "--ai",
        help="Bypass Wikipedia/DuckDuckGo and TTL cache to request a fresh AI answer.",
    ),
) -> None:
    from ask_cli.client import AskClient, ClientError
    from ask_cli.renderer import get_console, render_error

    prompt_text = " ".join(question).strip()
    if not prompt_text:
        render_error("Please provide a question.")
        raise typer.Exit(1)

    cfg, cred = _require_ready_session()
    console = get_console()
    try:
        with AskClient(cfg.backend_url, timeout_seconds=cfg.request_timeout_seconds) as client:
            with console.status("Thinking...", spinner="dots"):
                result = client.ask(cred.token, question=prompt_text, force_ai=force_ai)
    except ClientError as exc:
        render_error(exc.message)
        raise typer.Exit(1)

    _handle_answer(
        result.answer,
        max_chars=cfg.max_terminal_chars,
        max_lines=cfg.max_terminal_lines,
        source=result.source or None,
        cached=result.cached,
    )


@app.command(name="chat", help="Start a temporary interactive conversation session.")
def chat_command(
    force_ai: bool = typer.Option(
        False,
        "--ai",
        help="Bypass non-AI knowledge retrieval for the opening question.",
    ),
) -> None:
    from ask_cli.client import AskClient, ClientError
    from ask_cli.renderer import get_console, render_error

    cfg, cred = _require_ready_session()
    console = get_console()

    typer.echo("ASK CLI")
    typer.echo("Private AI Assistant")
    typer.echo("Type 'exit' or 'quit' to end the session (history is not saved).\n")

    history: list[dict[str, str]] = []
    # Reuse a single pooled HTTP client for the entire chat session to skip TLS handshakes.
    with AskClient(cfg.backend_url, timeout_seconds=cfg.request_timeout_seconds) as client:
        while True:
            try:
                user_input = input("You: ").strip()
            except (EOFError, KeyboardInterrupt):
                typer.echo("\nSession ended.")
                return

            if not user_input:
                continue
            if user_input.lower() in {"exit", "quit", ":q"}:
                typer.echo("Session ended.")
                return

            history.append({"role": "user", "content": user_input})
            payload_history = _trim_history(history)
            try:
                with console.status("Thinking...", spinner="dots"):
                    result = client.ask(
                        cred.token,
                        messages=payload_history,
                        force_ai=force_ai,
                    )
            except KeyboardInterrupt:
                history.pop()
                typer.echo("\nRequest cancelled.")
                continue
            except ClientError as exc:
                history.pop()
                render_error(exc.message)
                if exc.status_code == 401:
                    raise typer.Exit(1)
                continue

            history.append({"role": "assistant", "content": result.answer})
            typer.echo("")
            _handle_answer(
                result.answer,
                prefix="ASK:",
                max_chars=cfg.max_terminal_chars,
                max_lines=cfg.max_terminal_lines,
                source=result.source or None,
                cached=result.cached,
            )
            typer.echo("")


@app.command(name="uninstall", help="Safely remove verified generated files, local data, and ASK CLI.")
def uninstall_command(
    skip_package: bool = typer.Option(
        False,
        "--skip-package",
        hidden=True,
        help="Only remove verified generated files and local state (used for testing).",
    ),
) -> None:
    from ask_cli.uninstall import (
        audit_manifest_files,
        delete_verified_files,
        detect_install_method,
        remove_local_app_data,
        run_package_uninstall,
    )

    audited = audit_manifest_files()
    to_delete = [item for item in audited if item.state == "verified"]
    skipped = [item for item in audited if item.state in ("modified", "symlink", "invalid")]

    if to_delete:
        typer.echo("Files generated by ASK CLI scheduled for deletion:")
        for item in to_delete:
            typer.echo(f"  - {item.path_str}")
        typer.echo("")

    if skipped:
        typer.echo("Files that will NOT be deleted:")
        for item in skipped:
            typer.echo(f"  - {item.path_str} ({item.reason})")
        typer.echo("")

    if not to_delete and not skipped:
        typer.echo("No generated answer files are recorded in the local manifest.")

    confirm_msg = (
        "Delete the verified files listed above, clear local credentials/config, and uninstall ASK CLI?"
        if to_delete
        else "Clear local credentials/config and uninstall ASK CLI?"
    )
    if to_delete:
        typer.echo("Note: Deleted files cannot be recovered automatically.")

    if not typer.confirm(confirm_msg, default=False):
        typer.echo("Uninstall cancelled.")
        raise typer.Exit(0)

    deleted, failed = delete_verified_files(to_delete)
    for path_str in deleted:
        typer.echo(f"Deleted: {path_str}")
    for path_str, reason in failed:
        typer.echo(f"Could not delete {path_str}: {reason}", err=True)

    # Clear local credentials, config, and manifest before invoking the package manager.
    remove_local_app_data()
    typer.echo("Local tokens, configuration, and manifest removed.")

    if skip_package:
        typer.echo("Cleanup complete.")
        return

    method = detect_install_method()
    ok, message = run_package_uninstall(method)
    typer.echo(message)
    if not ok:
        raise typer.Exit(1)


def cli() -> None:
    """Entry point that allows `ask \"Your question\"` and `ask --ai \"...\"` alongside subcommands."""
    argv = sys.argv[1:]
    if argv:
        first = argv[0]
        if first == "--ai":
            sys.argv = [sys.argv[0], "ask", *argv]
        elif first not in _SUBCOMMANDS and first not in _TOP_LEVEL_FLAGS and not first.startswith("-"):
            sys.argv = [sys.argv[0], "ask", *argv]
    app()


if __name__ == "__main__":
    cli()
