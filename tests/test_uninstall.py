"""Tests for manifest-verified safe uninstallation and deletion safeguards."""

from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from ask_cli.auth import save_token
from ask_cli.config import ClientConfig, get_config_dir, save_config
from ask_cli.file_manager import save_answer_file
from ask_cli.main import app
from ask_cli.uninstall import _build_windows_managed_uninstall_script, audit_manifest_files

runner = CliRunner()


def test_uninstall_deletes_only_verified_files_from_any_directory(
    isolated_cli_home: Path, tmp_path: Path, monkeypatch
):
    gen_dir = tmp_path / "college"
    gen_dir.mkdir()
    other_dir = tmp_path / "elsewhere"
    other_dir.mkdir()

    # Configure local app state.
    save_config(ClientConfig(backend_url="https://example.onrender.com"))
    save_token("v1.token.sig", expires_in=3600)

    # 1. Verified unmodified file created by ASK CLI.
    unmodified = save_answer_file("Verified answer.", ".md", directory=gen_dir)

    # 2. Modified file created by ASK CLI (must NOT be deleted).
    modified = save_answer_file("Original answer.", ".txt", directory=gen_dir)
    modified.path.write_text("User edited this file!", encoding="utf-8")

    # 3. Unrelated file merely starting with `ask-` (must NOT be deleted).
    unrelated = gen_dir / "ask-20261225-999.md"
    unrelated.write_text("My personal notes.", encoding="utf-8")

    # Audit classifies each file accurately.
    audited = {Path(a.path_str).name: a.state for a in audit_manifest_files()}
    assert audited[unmodified.path.name] == "verified"
    assert audited[modified.path.name] == "modified"
    assert unrelated.name not in audited

    # Run uninstall from a completely different directory.
    monkeypatch.chdir(other_dir)

    # First cancel confirmation — nothing deleted.
    cancelled = runner.invoke(app, ["uninstall", "--skip-package"], input="n\n")
    assert cancelled.exit_code == 0
    assert unmodified.path.exists()

    # Now confirm — only verified file and local app data are removed.
    confirmed = runner.invoke(app, ["uninstall", "--skip-package"], input="y\n")
    assert confirmed.exit_code == 0
    assert not unmodified.path.exists()
    assert modified.path.exists()
    assert modified.path.read_text(encoding="utf-8") == "User edited this file!"
    assert unrelated.exists()
    assert unrelated.read_text(encoding="utf-8") == "My personal notes."
    assert not (isolated_cli_home / "config.json").exists()
    assert not (isolated_cli_home / "credentials.json").exists()
    assert not (isolated_cli_home / "manifest.json").exists()
    assert not get_config_dir().exists()


def test_windows_managed_uninstall_script_uses_powershell_retry_and_cleans_path():
    script = _build_windows_managed_uninstall_script(
        Path(r"C:\Users\o'brien\AppData\Local\ask-cli"),
        Path(r"C:\Users\o'brien\AppData\Local\ask-cli\bin\ask.cmd"),
    )
    assert "timeout /t" not in script
    assert "Start-Sleep -Seconds 1" in script
    assert "Remove-Item -LiteralPath $target -Recurse -Force" in script
    assert "SetEnvironmentVariable('Path'" in script
    assert "o''brien" in script
