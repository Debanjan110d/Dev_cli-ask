"""ASK CLI v2 command-line interface (zero external dependencies, lazy imports).

Commands:
  ask "Your question here" [--ai] [--save | --no-save]
  ask chat [--ai] [--save | --no-save]
  ask calc "25 * 40"
  ask uuid
  ask hash "hello" [--algo sha256]
  ask encode "hello" [--codec base64]
  ask decode "aGVsbG8=" [--codec base64]
  ask status
  ask providers
  ask usage
  ask version
  ask update
  ask login [--backend URL]
  ask logout
  ask uninstall
"""

from __future__ import annotations

import argparse
import getpass
import platform
import shutil
import sys

from ask_cli import __version__

_SUBCOMMANDS = frozenset(
    {
        "ask",
        "chat",
        "login",
        "logout",
        "uninstall",
        "version",
        "update",
        "status",
        "providers",
        "usage",
        "calc",
        "uuid",
        "hash",
        "encode",
        "decode",
    }
)
_TOP_LEVEL_FLAGS = frozenset({"-h", "--help", "-v", "--version"})
_ASK_SHORTCUT_FLAGS = frozenset({"--ai", "--save", "--no-save"})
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
    force_save: bool = False,
    no_save: bool = False,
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

    should_save = False if no_save else (force_save or decision.save_to_file)
    if not should_save:
        render_answer(answer, prefix=prefix, source=source, cached=cached)
        return

    extension = decision.extension
    if extension is None:
        # Forced --save on a short answer: pick .md for code/Markdown, else .txt.
        extension = ".md" if (decision.has_code_blocks or "```" in answer or "#" in answer) else ".txt"

    try:
        saved = save_answer_file(answer, extension)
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


def _cmd_version() -> int:
    print(f"ASK CLI v{__version__}")
    return 0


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


def _cmd_ask(
    question_parts: list[str],
    *,
    force_ai: bool,
    force_save: bool,
    no_save: bool,
) -> int:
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
        force_save=force_save,
        no_save=no_save,
    )
    return 0


def _cmd_chat(*, force_ai: bool, force_save: bool, no_save: bool) -> int:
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
                force_save=force_save,
                no_save=no_save,
            )
            print()


def _cmd_status() -> int:
    from ask_cli.auth import load_token
    from ask_cli.client import AskClient, ClientError
    from ask_cli.config import get_config_file, load_config

    print(f"ASK CLI version: {__version__}")
    print(f"Python version:  {platform.python_version()}")
    print(f"OS:              {platform.system()} {platform.release()}")

    cfg_path = get_config_file()
    try:
        cfg = load_config()
        cfg_state = f"configured ({cfg_path})" if cfg_path.is_file() else "default"
    except ValueError as exc:
        print(f"Config status:   invalid ({exc})")
        return 1

    print(f"Config status:   {cfg_state}")
    print(f"Backend URL:     {cfg.backend_url or 'not set'}")

    cred = load_token()
    if cred is None:
        auth_state = "not logged in"
    elif cred.is_expired():
        auth_state = "expired (run `ask login`)"
    else:
        auth_state = "authenticated"
    print(f"Auth status:     {auth_state}")

    if cfg.backend_url:
        try:
            with AskClient(cfg.backend_url, timeout_seconds=10.0, max_cold_start_retries=0) as client:
                health = client.health()
            print(
                f"Backend health:  reachable (v{health.get('version', '?')}, "
                f"configured providers: {health.get('configured_providers', '?')})"
            )
        except ClientError as exc:
            print(f"Backend health:  unreachable ({exc.message})")
    return 0


def _cmd_providers() -> int:
    from ask_cli.client import AskClient, ClientError
    from ask_cli.renderer import render_error

    cfg, cred = _require_ready_session()
    try:
        with AskClient(cfg.backend_url, timeout_seconds=15.0, max_cold_start_retries=0) as client:
            data = client.providers_status(cred.token)
    except ClientError as exc:
        render_error(exc.message)
        return 1

    providers = data.get("providers") or []
    if not providers:
        print("No providers reported by backend.")
        return 0

    print(
        f"Configured: {data.get('configured_count', 0)} | "
        f"Ready: {data.get('ready_count', 0)} (free-only enforced)\n"
    )
    for item in providers:
        free_tag = "free-only" if item.get("free_only") else "restricted"
        print(
            f"- {item.get('display_name', item.get('id'))}: "
            f"{item.get('state', 'unknown')} | model={item.get('model', '?')} | {free_tag}"
        )
    return 0


def _cmd_usage() -> int:
    from ask_cli.client import AskClient, ClientError
    from ask_cli.renderer import render_error

    cfg, cred = _require_ready_session()
    try:
        with AskClient(cfg.backend_url, timeout_seconds=15.0, max_cold_start_retries=0) as client:
            data = client.usage(cred.token)
    except ClientError as exc:
        render_error(exc.message)
        return 1

    note = data.get("note")
    if note:
        print(f"{note}\n")

    cache = data.get("cache") or {}
    print(
        f"Cache (known, in-memory): {cache.get('entries', 0)}/{cache.get('max_entries', 500)} entries | "
        f"hits={cache.get('hits', 0)} misses={cache.get('misses', 0)}\n"
    )
    for item in data.get("providers") or []:
        status_label = "configured" if item.get("configured") else "unconfigured"
        print(
            f"- {item.get('display_name', item.get('id'))} ({status_label})\n"
            f"    Remaining quota: unknown (provider does not expose live quota API)\n"
            f"    Session requests (estimated): {item.get('session_requests_estimated', 0)}\n"
            f"    Reset window: {item.get('quota_reset', 'Unknown')}"
        )
    return 0


def _cmd_update() -> int:
    from ask_cli.renderer import render_error
    from ask_cli.uninstall import _get_managed_install_paths
    from ask_cli.updater import (
        UpdateError,
        apply_verified_update,
        fetch_latest_release,
        is_newer_version,
    )

    print(f"Current version: {__version__}")
    try:
        release = fetch_latest_release()
    except UpdateError as exc:
        render_error(str(exc))
        return 1

    if not is_newer_version(release.version, __version__):
        print(f"ASK CLI is already up to date (latest: {release.version}).")
        return 0

    managed = _get_managed_install_paths()
    if managed is None:
        print(
            f"New version available: {release.version}\n"
            "This copy is not managed by the /win or /sh installer; upgrade with your package manager."
        )
        return 0

    install_dir, _ = managed
    app_dir = install_dir / "app"
    print(f"Updating {__version__} -> {release.version} (verifying SHA-256)...")
    try:
        apply_verified_update(release, app_dir)
    except UpdateError as exc:
        render_error(str(exc))
        return 1

    print(f"Updated successfully to ASK CLI v{release.version}. Config and session were preserved.")
    return 0


def _cmd_utility(kind: str, value: str | None, option: str | None) -> int:
    from ask_cli.renderer import render_error
    from ask_cli.utils import (
        UtilityError,
        decode_text,
        encode_text,
        generate_uuid,
        hash_text,
        safe_calculate,
    )

    try:
        if kind == "uuid":
            print(generate_uuid())
        elif kind == "calc":
            print(safe_calculate(value or ""))
        elif kind == "hash":
            print(hash_text(value or "", algorithm=option or "sha256"))
        elif kind == "encode":
            print(encode_text(value or "", codec=option or "base64"))
        elif kind == "decode":
            print(decode_text(value or "", codec=option or "base64"))
    except UtilityError as exc:
        render_error(str(exc))
        return 1
    return 0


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
    modified = [item for item in audited if item.state == "modified"]
    other_skipped = [item for item in audited if item.state in ("symlink", "invalid")]

    if to_delete:
        print("Files generated by ASK CLI scheduled for deletion:")
        for item in to_delete:
            print(f"  - {item.path_str}")
        print()

    if modified:
        print("Modified files (skipped by default):")
        for item in modified:
            print(f"  - {item.path_str}")
        print()

    if other_skipped:
        print("Files that will NOT be deleted:")
        for item in other_skipped:
            print(f"  - {item.path_str} ({item.reason})")
        print()

    if not to_delete and not modified and not other_skipped:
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

    selected_modified = []
    if modified:
        if _confirm("Also delete the modified files listed above?", default=False):
            selected_modified = modified

    deleted, failed = delete_verified_files(to_delete)
    for item in selected_modified:
        try:
            from pathlib import Path

            p = Path(item.path_str)
            if not p.is_symlink() and p.is_file():
                p.unlink()
                deleted.append(item.path_str)
        except OSError as exc:
            failed.append((item.path_str, exc.strerror or str(exc)))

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
        description="Lightweight private AI-powered command-line assistant (v2).",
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
    save_group = p_ask.add_mutually_exclusive_group()
    save_group.add_argument("--save", action="store_true", help="Force saving the answer to a file.")
    save_group.add_argument("--no-save", action="store_true", help="Disable automatic file saving.")
    p_ask.add_argument("question", nargs="+", help="Your question in natural language.")

    p_chat = sub.add_parser("chat", help="Start a temporary interactive conversation session.")
    p_chat.add_argument(
        "--ai",
        action="store_true",
        help="Bypass non-AI knowledge retrieval for the opening question.",
    )
    chat_save_group = p_chat.add_mutually_exclusive_group()
    chat_save_group.add_argument("--save", action="store_true", help="Force saving answers to files.")
    chat_save_group.add_argument("--no-save", action="store_true", help="Disable automatic file saving.")

    p_login = sub.add_parser("login", help="Authenticate with your private ASK CLI backend.")
    p_login.add_argument(
        "-b",
        "--backend",
        default=None,
        help="Private HTTPS backend URL (defaults to saved or built-in backend).",
    )

    sub.add_parser("logout", help="Revoke and remove your local session token.")
    sub.add_parser("version", help="Show the installed ASK CLI version.")
    sub.add_parser("update", help="Check GitHub Releases and install a verified update.")
    sub.add_parser("status", help="Show installation, config, auth, and backend status.")
    sub.add_parser("providers", help="Show configured AI providers and free-only status.")
    sub.add_parser("usage", help="Show available quota visibility and session estimates.")

    p_calc = sub.add_parser("calc", help="Safely evaluate an arithmetic expression locally.")
    p_calc.add_argument("expression", help="Arithmetic expression, e.g. '25 * 40'.")

    sub.add_parser("uuid", help="Generate a random UUID4 locally.")

    p_hash = sub.add_parser("hash", help="Hash text locally (default: sha256).")
    p_hash.add_argument("text", help="Input text.")
    p_hash.add_argument("--algo", default="sha256", help="Algorithm: sha256, sha512, sha1, md5, blake2b.")

    p_encode = sub.add_parser("encode", help="Encode text locally (default: base64).")
    p_encode.add_argument("text", help="Input text.")
    p_encode.add_argument("--codec", default="base64", help="Codec: base64, url, hex.")

    p_decode = sub.add_parser("decode", help="Decode text locally (default: base64).")
    p_decode.add_argument("text", help="Encoded input text.")
    p_decode.add_argument("--codec", default="base64", help="Codec: base64, url, hex.")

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
    if first in _ASK_SHORTCUT_FLAGS or (
        first not in _SUBCOMMANDS and first not in _TOP_LEVEL_FLAGS and not first.startswith("-")
    ):
        raw_args = ["ask", *raw_args]

    parser = _build_parser()
    args = parser.parse_args(raw_args)

    if args.command == "ask":
        return _cmd_ask(
            args.question,
            force_ai=args.ai,
            force_save=args.save,
            no_save=args.no_save,
        )
    if args.command == "chat":
        return _cmd_chat(
            force_ai=args.ai,
            force_save=args.save,
            no_save=args.no_save,
        )
    if args.command == "login":
        return _cmd_login(args.backend)
    if args.command == "logout":
        return _cmd_logout()
    if args.command == "version":
        return _cmd_version()
    if args.command == "update":
        return _cmd_update()
    if args.command == "status":
        return _cmd_status()
    if args.command == "providers":
        return _cmd_providers()
    if args.command == "usage":
        return _cmd_usage()
    if args.command == "calc":
        return _cmd_utility("calc", args.expression, None)
    if args.command == "uuid":
        return _cmd_utility("uuid", None, None)
    if args.command == "hash":
        return _cmd_utility("hash", args.text, args.algo)
    if args.command == "encode":
        return _cmd_utility("encode", args.text, args.codec)
    if args.command == "decode":
        return _cmd_utility("decode", args.text, args.codec)
    if args.command == "uninstall":
        return _cmd_uninstall(skip_package=args.skip_package)

    parser.print_help()
    return 0


def cli() -> None:
    raise SystemExit(main())


if __name__ == "__main__":
    cli()
