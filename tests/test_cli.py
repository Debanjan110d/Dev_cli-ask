"""End-to-end CLI tests using Typer CliRunner and mocked AskClient."""

from __future__ import annotations

import sys
import time
from pathlib import Path
from unittest.mock import patch

from typer.testing import CliRunner

from ask_cli import __version__
from ask_cli.auth import save_token
from ask_cli.client import AskResult, ClientError, LoginResult
from ask_cli.config import ClientConfig, save_config, validate_backend_url
from ask_cli.main import app, cli

runner = CliRunner()


def test_version_flag():
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert f"ASK CLI v{__version__}" in result.stdout


def test_cli_argv_routing_prepends_ask_subcommand(monkeypatch):
    captured = {}

    def fake_app():
        captured["argv"] = sys.argv[:]

    monkeypatch.setattr("ask_cli.main.app", fake_app)
    monkeypatch.setattr(sys, "argv", ["ask", "Explain binary search"])
    cli()
    assert captured["argv"] == ["ask", "ask", "Explain binary search"]

    monkeypatch.setattr(sys, "argv", ["ask", "--ai", "What is TCP?"])
    cli()
    assert captured["argv"] == ["ask", "ask", "--ai", "What is TCP?"]


def test_validate_backend_url_enforces_https():
    assert validate_backend_url("https://example.onrender.com/") == "https://example.onrender.com"
    assert validate_backend_url("http://127.0.0.1:8000") == "http://127.0.0.1:8000"
    try:
        validate_backend_url("http://example.com")
        assert False, "Expected ValueError for insecure remote HTTP"
    except ValueError:
        pass


def test_login_ask_short_long_and_logout(isolated_cli_home: Path, tmp_path: Path, monkeypatch):
    work_dir = tmp_path / "cwd"
    work_dir.mkdir()
    monkeypatch.chdir(work_dir)

    with (
        patch("ask_cli.main.getpass.getpass", return_value="secret-pw"),
        patch("ask_cli.client.AskClient.login", return_value=LoginResult("v1.a.b", 3600)),
    ):
        res = runner.invoke(app, ["login", "--backend", "https://example.onrender.com"])
        assert res.exit_code == 0
        assert "Login successful." in res.stdout

    # Short answer renders in terminal with subtle source attribution and creates no files.
    with patch(
        "ask_cli.client.AskClient.ask",
        return_value=AskResult(
            "Short explanation.", "wikipedia", "rest-v1", 40, source="Wikipedia", cached=False
        ),
    ):
        res = runner.invoke(app, ["ask", "What is TCP?"])
        assert res.exit_code == 0
        assert "Short explanation." in res.stdout
        assert "Source: Wikipedia" in res.stdout
        assert list(work_dir.iterdir()) == []

    # --ai flag forwards force_ai=True to AskClient.
    seen_force_ai = []

    def capture_ai(_self, _token, *, question=None, messages=None, force_ai=False):
        seen_force_ai.append(force_ai)
        return AskResult("AI explanation.", "gemini", "gemini-2.5-flash", 100, source="Gemini")

    with patch("ask_cli.client.AskClient.ask", capture_ai):
        res = runner.invoke(app, ["ask", "--ai", "What is TCP?"])
        assert res.exit_code == 0
        assert "Source: Gemini" in res.stdout
    assert seen_force_ai == [True]

    # Long plain-text answer auto-saves .txt in CWD and displays exact character count.
    long_text = "Plain explanation sentence. " * 200
    with patch(
        "ask_cli.client.AskClient.ask",
        return_value=AskResult(long_text, "gemini", "gemini-2.5-flash", 200, source="Gemini"),
    ):
        res = runner.invoke(app, ["ask", "Explain operating systems in detail"])
        assert res.exit_code == 0
        assert "Answer generated successfully." in res.stdout
        assert "Format: Plain text" in res.stdout
        assert f"Characters: {len(long_text):,}" in res.stdout
        assert "Source: Gemini" in res.stdout
        saved_files = list(work_dir.glob("ask-*.txt"))
        assert len(saved_files) == 1
        assert saved_files[0].read_text(encoding="utf-8") == long_text

    # Logout clears stored token.
    with patch("ask_cli.client.AskClient.logout", return_value=None):
        res = runner.invoke(app, ["logout"])
        assert res.exit_code == 0
        assert "Logged out successfully." in res.stdout

    # Asking after logout prompts to log in.
    res = runner.invoke(app, ["ask", "Hello"])
    assert res.exit_code == 1
    assert "not logged in" in res.output.lower()


def test_file_write_failure_falls_back_to_terminal(isolated_cli_home: Path):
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
        res = runner.invoke(app, ["ask", "Write a long answer"])
        assert res.exit_code == 0
        assert "Permission denied" in res.output
        assert "Fallback sentence." in res.stdout


def test_chat_mode_maintains_session_context(isolated_cli_home: Path):
    save_config(ClientConfig(backend_url="https://example.onrender.com"))
    save_token("v1.a.b", expires_in=3600)

    seen_histories = []

    def fake_ask(_self, _token, *, question=None, messages=None, force_ai=False):
        seen_histories.append([m["content"] for m in (messages or [])])
        return AskResult(
            f"Reply #{len(seen_histories)}", "gemini", "gemini-2.5-flash", 50, source="Gemini"
        )

    with patch("ask_cli.client.AskClient.ask", fake_ask):
        res = runner.invoke(app, ["chat"], input="Explain recursion\nGive an example\nexit\n")
        assert res.exit_code == 0
        assert "ASK CLI" in res.stdout
        assert "Session ended." in res.stdout

    assert seen_histories[0] == ["Explain recursion"]
    assert seen_histories[1] == ["Explain recursion", "Reply #1", "Give an example"]
