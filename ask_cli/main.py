"""ASK CLI command-line interface (zero external dependencies, instant startup).

Commands:
  ask "Your question here"
  ask --ai "Your question here"
  ask chat [--ai]
  ask login [--backend URL]
  ask logout
  ask uninstall
"""

from __future__ import annotations

import argparse
import getpass
import shutil
import sys

from ask_cli import __version__

_SUBCOMMANDS = frozenset({"ask", "chat", "login", "logout", "uninstall"})
_TOP_LEVEL_FLAGS = frozenset({"-h", "--help", "-v", "--version"})
_MAX_CHAT_HISTORY_MESSAGES = 16
_MAX_CHAT_HISTORY_CHARS = 24000


def _handle_answer(
    answer: str,
    *,
    prefix: str | None = None,
    max_chars: int,
    max_lines: int,
    source: str | None = None,
    cached: bool = False,
) -> None:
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
        print(prefix)
    render_file_saved(
        saved.path,
        saved.format_label,
        saved.char_count,
        source=source,
        cached=cached,
    )


def _require_ready_session():
    from ask_cli.auth import load_token
    from ask_cli.config import load_config
    from ask_cli.renderer import render_error

    try:
        cfg = load_config()
    except ValueError as exc:
        render_error(str(exc))
        raise SystemExit(1)

    if not cfg.backend_url:
        render_error("Backend URL is not configured yet. Run `ask login` first.")
        raise SystemExit(1)

    cred = load_token()
    if cred is None:
        render_error("You are not logged in. Run `ask login` first.")
        raise SystemExit(1)
    if cred.is_expired():
        render_error("Your session has expired. Run `ask login` to authenticate again.")
        raise SystemExit(1)
    return cfg, cred


def _trim_history(messages: list[dict[str, str]]) -> list[dict[str, str]]:
    trimmed = messages[-_MAX_CHAT_HISTORY_MESSAGES:]
    while len(trimmed) > 1 and sum(len(m["content"]) for m in trimmed) > _MAX_CHAT_HISTORY_CHARS:
        trimmed = trimmed[2:] if len(trimmed) >= 3 else trimmed[1:]
    return trimmed


def _confirm(prompt: str, default: bool = False) -> bool:
    hint = " [Y/n]: " if default else " [y/N]: "
    try:
        reply = input(prompt + hint).strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return False
    if not reply:
        return default
    return reply in {"y", "yes"}


def _cmd_login(backend_url: str | None) -> int:
    from ask_cli.auth import save_token
    from ask_cli.client import AskClient, ClientError
    from ask_cli.config import DEFAULT_BACKEND_URL, ClientConfig, load_config, save_config, validate_backend_url
    from ask_cli.renderer import render_error

    try:
        cfg = load_config()
    except ValueError:
        cfg = ClientConfig()

    target_url = (backend_url or cfg.backend_url or DEFAULT_BACKEND_URL).strip()
    try:
        validated_url = validate_backend_url(target_url)
    except ValueError as exc:
        render_error(str(exc))
        return 1

    try:
        password = getpass.getpass("Access password: ")
    except (EOFError, KeyboardInterrupt):
        print("\nLogin cancelled.")
        return 130

    if not password:
        render_error("Password cannot be empty.")
        return 1

    try:
        with AskClient(validated_url, timeout_seconds=cfg.request_timeout_seconds) as client:
            result = client.login(password)
    except ClientError as exc:
        render_error(exc.message)
        return 1

    cfg.backend_url = validated_url
    save_config(cfg)
    save_token(result.access_token, expires_in=result.expires_in)
    print("Login successful.")
    return 0


def _cmd_logout() -> int:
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
    print("Logged out successfully.")
    return 0


def _cmd_ask(question_parts: list[str], force_ai: bool) -> int:
    from ask_cli.client import AskClient, ClientError
    from ask_cli.renderer import render_error, thinking_status

    prompt_text = " ".join(question_parts).strip()
    if not prompt_text:
        render_error("Please provide a question.")
        return 1

    cfg, cred = _require_ready_session()
    try:
        with AskClient(cfg.backend_url, timeout_seconds=cfg.request_timeout_seconds) as client:
            with thinking_status("Thinking..."):
                result = client.ask(cred.token, question=prompt_text, force_ai=force_ai)
    except ClientError as exc:
        render_error(exc.message)
        return 1

    _handle_answer(
        result.answer,
        max_chars=cfg.max_terminal_chars,
        max_lines=cfg.max_terminal_lines,
        source=result.source or None,
        cached=result.cached,
    )
    return 0


def _cmd_chat(force_ai: bool) -> int:
    from ask_cli.client import AskClient, ClientError
    from ask_cli.renderer import render_error, thinking_status

    cfg, cred = _require_ready_session()
    print("ASK CLI")
    print("Private AI Assistant")
    print("Type 'exit' or 'quit' to end the session (history is not saved).\n")

    history: list[dict[str, str]] = []
    with AskClient(cfg.backend_url, timeout_seconds=cfg.request_timeout_seconds) as client:
        while True:
            try:
                user_input = input("You: ").strip()
            except (EOFError, KeyboardInterrupt):
                print("\nSession ended.")
                return 0

            if not user_input:
                continue
            if user_input.lower() in {"exit", "quit", ":q"}:
                print("Session ended.")
                return 0

            history.append({"role": "user", "content": user_input})
            payload_history = _trim_history(history)
            try:
                with thinking_status("Thinking..."):
                    result = client.ask(
                        cred.token,
                        messages=payload_history,
                        force_ai=force_ai,
                    )
            except KeyboardInterrupt:
                history.pop()
                print("\nRequest cancelled.")
                continue
            except ClientError as exc:
                history.pop()
                render_error(exc.message)
                if exc.status_code == 401:
                    return 1
                continue

            history.append({"role": "assistant", "content": result.answer})
            print()
            _handle_answer(
                result.answer,
                prefix="ASK:",
                max_chars=cfg.max_terminal_chars,
                max_lines=cfg.max_terminal_lines,
                source=result.source or None,
                cached=result.cached,
            )
            print()


def _cmd_uninstall(skip_package: bool = False) -> int:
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
        print("Files generated by ASK CLI scheduled for deletion:")
        for item in to_delete:
            print(f"  - {item.path_str}")
        print()

    if skipped:
        print("Files that will NOT be deleted:")
        for item in skipped:
            print(f"  - {item.path_str} ({item.reason})")
        print()

    if not to_delete and not skipped:
        print("No generated answer files are recorded in the local manifest.")

    confirm_msg = (
        "Delete the verified files listed above, clear local credentials/config, and uninstall ASK CLI?"
        if to_delete
        else "Clear local credentials/config and uninstall ASK CLI?"
    )
    if to_delete:
        print("Note: Deleted files cannot be recovered automatically.")

    if not _confirm(confirm_msg, default=False):
        print("Uninstall cancelled.")
        return 0

    deleted, failed = delete_verified_files(to_delete)
    for path_str in deleted:
        print(f"Deleted: {path_str}")
    for path_str, reason in failed:
        print(f"Could not delete {path_str}: {reason}", file=sys.stderr)

    remove_local_app_data()
    print("Local tokens, configuration, and manifest removed.")

    if skip_package:
        print("Cleanup complete.")
        return 0

    method = detect_install_method()
    ok, message = run_package_uninstall(method)
    print(message)
    return 0 if ok else 1


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ask",
        description="Private AI-powered command-line assistant.",
    )
    parser.add_argument(
        "-v",
        "--version",
        action="version",
        version=f"ASK CLI v{__version__}",
    )
    sub = parser.add_subparsers(dest="command")

    p_ask = sub.add_parser("ask", help="Ask a single question directly from the terminal.")
    p_ask.add_argument(
        "--ai",
        action="store_true",
        help="Bypass Wikipedia/DuckDuckGo and TTL cache to request a fresh AI answer.",
    )
    p_ask.add_argument("question", nargs="+", help="Your question in natural language.")

    p_chat = sub.add_parser("chat", help="Start a temporary interactive conversation session.")
    p_chat.add_argument(
        "--ai",
        action="store_true",
        help="Bypass non-AI knowledge retrieval for the opening question.",
    )

    p_login = sub.add_parser("login", help="Authenticate with your private ASK CLI backend.")
    p_login.add_argument(
        "-b",
        "--backend",
        default=None,
        help="Private HTTPS backend URL (defaults to saved or built-in backend).",
    )

    sub.add_parser("logout", help="Revoke and remove your local session token.")

    p_uninstall = sub.add_parser(
        "uninstall",
        help="Safely remove verified generated files, local data, and ASK CLI.",
    )
    p_uninstall.add_argument("--skip-package", action="store_true", help=argparse.SUPPRESS)

    return parser


def main(argv: list[str] | None = None) -> int:
    raw_args = list(sys.argv[1:] if argv is None else argv)
    if not raw_args:
        _build_parser().print_help()
        return 0

    first = raw_args[0]
    if first == "--ai" or (
        first not in _SUBCOMMANDS and first not in _TOP_LEVEL_FLAGS and not first.startswith("-")
    ):
        raw_args = ["ask", *raw_args]

    parser = _build_parser()
    args = parser.parse_args(raw_args)

    if args.command == "ask":
        return _cmd_ask(args.question, force_ai=args.ai)
    if args.command == "chat":
        return _cmd_chat(force_ai=args.ai)
    if args.command == "login":
        return _cmd_login(args.backend)
    if args.command == "logout":
        return _cmd_logout()
    if args.command == "uninstall":
        return _cmd_uninstall(skip_package=args.skip_package)

    parser.print_help()
    return 0


def cli() -> None:
    raise SystemExit(main())


if __name__ == "__main__":
    cli()
