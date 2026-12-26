"""End-to-end CLI tests for zero-dependency stdlib ASK CLI."""

from __future__ import annotations

import io
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from ask_cli import __version__
from ask_cli.auth import save_token
from ask_cli.client import AskResult, LoginResult
from ask_cli.config import ClientConfig, save_config, validate_backend_url
from ask_cli.main import cli, main


def _invoke(argv: list[str], *, stdin_text: str = "", capsys=None, monkeypatch=None) -> tuple[int, str, str]:
    if monkeypatch is not None:
        monkeypatch.setattr(sys, "stdin", io.StringIO(stdin_text))
    try:
        code = main(argv)
    except SystemExit as exc:
        code = int(exc.code) if isinstance(exc.code, int) else 1
    out, err = ("", "")
    if capsys is not None:
        captured = capsys.readouterr()
        out, err = captured.out, captured.err
    return code, out, err


def test_version_flag(capsys):
    code, out, _ = _invoke(["--version"], capsys=capsys)
    assert code == 0
    assert f"ASK CLI v{__version__}" in out


def test_cli_argv_routing_prepends_ask_subcommand(monkeypatch):
    captured = {}

    def fake_main(argv=None):
        captured["argv"] = list(sys.argv[1:] if argv is None else argv)
        return 0

    monkeypatch.setattr("ask_cli.main.main", fake_main)
    monkeypatch.setattr(sys, "argv", ["ask", "Explain binary search"])
    with pytest.raises(SystemExit):
        cli()
    assert captured["argv"] == ["Explain binary search"]

    # Confirm main() internally routes direct questions and --ai to `ask`.
    seen_force = []

    def fake_cmd_ask(parts, *, force_ai=False, force_save=False, no_save=False):
        seen_force.append((parts, force_ai))
        return 0

    monkeypatch.setattr("ask_cli.main._cmd_ask", fake_cmd_ask)
    assert main(["Explain binary search"]) == 0
    assert main(["--ai", "What is TCP?"]) == 0
    assert seen_force == [(["Explain binary search"], False), (["What is TCP?"], True)]


def test_validate_backend_url_enforces_https():
    assert validate_backend_url("https://example.onrender.com/") == "https://example.onrender.com"
    assert validate_backend_url("http://127.0.0.1:8000") == "http://127.0.0.1:8000"
    with pytest.raises(ValueError):
        validate_backend_url("http://example.com")


def test_login_ask_short_long_and_logout(isolated_cli_home: Path, tmp_path: Path, monkeypatch, capsys):
    work_dir = tmp_path / "cwd"
    work_dir.mkdir()
    monkeypatch.chdir(work_dir)

    with (
        patch("ask_cli.main.getpass.getpass", return_value="secret-pw"),
        patch("ask_cli.client.AskClient.login", return_value=LoginResult("v1.a.b", 3600)),
    ):
        code, out, _ = _invoke(["login", "--backend", "https://example.onrender.com"], capsys=capsys)
        assert code == 0
        assert "Login successful." in out

    # Short answer renders in terminal with subtle source attribution and creates no files.
    with patch(
        "ask_cli.client.AskClient.ask",
        return_value=AskResult(
            "Short explanation.", "wikipedia", "rest-v1", 40, source="Wikipedia", cached=False
        ),
    ):
        code, out, _ = _invoke(["ask", "What is TCP?"], capsys=capsys)
        assert code == 0
        assert "Short explanation." in out
        assert "Source: Wikipedia" in out
        assert list(work_dir.iterdir()) == []

    # --ai flag forwards force_ai=True to AskClient.
    seen_force_ai = []

    def capture_ai(_self, _token, *, question=None, messages=None, force_ai=False):
        seen_force_ai.append(force_ai)
        return AskResult("AI explanation.", "gemini", "gemini-2.5-flash", 100, source="Gemini")

    with patch("ask_cli.client.AskClient.ask", capture_ai):
        code, out, _ = _invoke(["ask", "--ai", "What is TCP?"], capsys=capsys)
        assert code == 0
        assert "Source: Gemini" in out
    assert seen_force_ai == [True]

    # Long plain-text answer auto-saves .txt in CWD and displays exact character count.
    long_text = "Plain explanation sentence. " * 200
    with patch(
        "ask_cli.client.AskClient.ask",
        return_value=AskResult(long_text, "gemini", "gemini-2.5-flash", 200, source="Gemini"),
    ):
        code, out, _ = _invoke(["ask", "Explain operating systems in detail"], capsys=capsys)
        assert code == 0
        assert "Answer generated successfully." in out
        assert "Format: Plain text" in out
        assert f"Size: {len(long_text):,} characters" in out
        assert "Saved to:" in out
        assert "Source: Gemini" in out
        saved_files = list(work_dir.glob("ask-*.txt"))
        assert len(saved_files) == 1
        assert saved_files[0].read_text(encoding="utf-8") == long_text

    # Logout clears stored token.
    with patch("ask_cli.client.AskClient.logout", return_value=None):
        code, out, _ = _invoke(["logout"], capsys=capsys)
        assert code == 0
        assert "Logged out successfully." in out

    # Asking after logout prompts to log in.
    code, out, err = _invoke(["ask", "Hello"], capsys=capsys)
    assert code == 1
    assert "not logged in" in (out + err).lower()


def test_file_write_failure_falls_back_to_terminal(isolated_cli_home: Path, capsys):
    from ask_cli.file_manager import FileSaveError

    save_config(ClientConfig(backend_url="https://example.onrender.com"))
    save_token("v1.a.b", expires_in=3600)

    long_text = "Fallback sentence. " * 250
    with (
        patch(
            "ask_cli.client.AskClient.ask",
            return_value=AskResult(long_text, "groq", "openai/gpt-oss-120b", 80, source="Groq"),
        ),
        patch("ask_cli.file_manager.save_answer_file", side_effect=FileSaveError("Permission denied")),
    ):
        code, out, err = _invoke(["ask", "Write a long answer"], capsys=capsys)
        assert code == 0
        assert "Permission denied" in (out + err)
        assert "Fallback sentence." in out


def test_chat_mode_maintains_session_context(isolated_cli_home: Path, monkeypatch, capsys):
    save_config(ClientConfig(backend_url="https://example.onrender.com"))
    save_token("v1.a.b", expires_in=3600)

    seen_histories = []

    def fake_ask(_self, _token, *, question=None, messages=None, force_ai=False):
        seen_histories.append([m["content"] for m in (messages or [])])
        return AskResult(
            f"Reply #{len(seen_histories)}", "gemini", "gemini-2.5-flash", 50, source="Gemini"
        )

    with patch("ask_cli.client.AskClient.ask", fake_ask):
        code, out, _ = _invoke(
            ["chat"],
            stdin_text="Explain recursion\nGive an example\nexit\n",
            capsys=capsys,
            monkeypatch=monkeypatch,
        )
        assert code == 0
        assert "ASK CLI" in out
        assert "Session ended." in out

    assert seen_histories[0] == ["Explain recursion"]
    assert seen_histories[1] == ["Explain recursion", "Reply #1", "Give an example"]
