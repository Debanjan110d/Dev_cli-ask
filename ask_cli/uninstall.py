"""Safe manifest-verified cleanup and cross-platform package uninstallation."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from ask_cli.auth import clear_token
from ask_cli.config import get_config_dir, get_config_file, get_credentials_file, get_manifest_file
from ask_cli.manifest import compute_file_sha256, load_manifest

FileAuditState = Literal["verified", "modified", "symlink", "missing", "invalid"]


@dataclass(frozen=True)
class AuditedFile:
    path_str: str
    state: FileAuditState
    reason: str


@dataclass
class UninstallReport:
    deleted_files: list[str] = field(default_factory=list)
    failed_files: list[tuple[str, str]] = field(default_factory=list)
    skipped_files: list[AuditedFile] = field(default_factory=list)
    local_state_removed: bool = False
    package_manager: str | None = None
    package_uninstalled: bool = False
    package_message: str = ""


def audit_manifest_files(manifest_path: Path | None = None) -> list[AuditedFile]:
    """Verify every manifest entry before deletion; never follow symlinks or touch edits."""
    manifest = load_manifest(manifest_path)
    results: list[AuditedFile] = []

    for entry in manifest.get("files", []):
        if not isinstance(entry, dict):
            results.append(AuditedFile("<unknown>", "invalid", "Malformed manifest entry."))
            continue

        raw_path = str(entry.get("path", "")).strip()
        expected_hash = str(entry.get("sha256", "")).strip()
        if not raw_path or not expected_hash:
            results.append(
                AuditedFile(raw_path or "<unknown>", "invalid", "Missing path or verification hash.")
            )
            continue

        path = Path(raw_path)
        if path.is_symlink():
            results.append(
                AuditedFile(
                    raw_path,
                    "symlink",
                    "Skipped symbolic link to avoid deleting outside the intended target.",
                )
            )
            continue

        if not path.exists():
            results.append(AuditedFile(raw_path, "missing", "File no longer exists."))
            continue

        if not path.is_file():
            results.append(AuditedFile(raw_path, "invalid", "Path is not a regular file."))
            continue

        try:
            # Verify no parent directory turned into a symlink pointing elsewhere.
            resolved = path.resolve(strict=True)
            if str(resolved) != str(path):
                results.append(
                    AuditedFile(
                        raw_path,
                        "symlink",
                        "Skipped because the resolved path no longer matches the recorded location.",
                    )
                )
                continue
            current_hash = compute_file_sha256(path)
        except OSError as exc:
            results.append(AuditedFile(raw_path, "invalid", f"Could not inspect file: {exc.strerror or exc}."))
            continue

        if current_hash != expected_hash:
            results.append(
                AuditedFile(
                    raw_path,
                    "modified",
                    "File has been modified since ASK CLI created it; left untouched.",
                )
            )
            continue

        results.append(AuditedFile(raw_path, "verified", "Unmodified file created by ASK CLI."))

    return results


def delete_verified_files(audited: list[AuditedFile]) -> tuple[list[str], list[tuple[str, str]]]:
    """Delete only files explicitly audited as 'verified'."""
    deleted: list[str] = []
    failed: list[tuple[str, str]] = []
    for item in audited:
        if item.state != "verified":
            continue
        path = Path(item.path_str)
        try:
            if path.is_symlink():
                failed.append((item.path_str, "Skipped symbolic link detected before deletion."))
                continue
            path.unlink()
            deleted.append(item.path_str)
        except OSError as exc:
            failed.append((item.path_str, exc.strerror or str(exc)))
    return deleted, failed


def remove_local_app_data(config_dir: Path | None = None) -> None:
    """Remove local auth token, config, manifest, and empty ASK CLI directory."""
    if config_dir is None:
        clear_token()
        targets = (get_config_file(), get_credentials_file(), get_manifest_file())
        target_dir = get_config_dir()
    else:
        targets = (
            config_dir / "config.json",
            config_dir / "credentials.json",
            config_dir / "manifest.json",
        )
        target_dir = config_dir

    for path in targets:
        if path.exists() or path.is_symlink():
            try:
                path.unlink()
            except OSError:
                pass

    # Remove tmp manifest file if left behind.
    tmp_manifest = target_dir / "manifest.json.tmp"
    if tmp_manifest.exists():
        try:
            tmp_manifest.unlink()
        except OSError:
            pass

    if target_dir.is_dir():
        try:
            next(target_dir.iterdir())
        except StopIteration:
            try:
                target_dir.rmdir()
            except OSError:
                pass
        except OSError:
            pass


def _get_managed_install_paths() -> tuple[Path, Path] | None:
    """Return (install_dir, shim_path) if running from the /win or /sh installer."""
    pkg_dir = str(Path(__file__).resolve()).lower().replace("\\", "/")
    exe_lower = str(Path(sys.executable).resolve()).lower().replace("\\", "/")
    is_managed = "/ask-cli/app/ask_cli/" in pkg_dir or "/ask-cli/venv/" in exe_lower
    if not is_managed:
        return None
    if sys.platform == "win32":
        local_app = os.getenv("LOCALAPPDATA", "").strip()
        if local_app:
            install_dir = Path(local_app).resolve() / "ask-cli"
            return install_dir, install_dir / "bin" / "ask.cmd"
    else:
        install_dir = (Path.home() / ".local" / "share" / "ask-cli").resolve()
        return install_dir, (Path.home() / ".local" / "bin" / "ask").resolve()
    return None


def detect_install_method() -> Literal["managed_venv", "pipx", "pip", "unknown"]:
    """Best-effort detection of whether ask-cli was installed via /win|/sh, pipx, or pip."""
    if _get_managed_install_paths() is not None:
        return "managed_venv"

    exe_lower = sys.executable.lower().replace("\\", "/")
    if "/pipx/venvs/ask-cli/" in exe_lower and shutil.which("pipx"):
        return "pipx"

    if shutil.which("pipx"):
        try:
            proc = subprocess.run(
                ["pipx", "list", "--short"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            if proc.returncode == 0:
                for line in proc.stdout.splitlines():
                    if line.strip().split(" ", 1)[0].lower() == "ask-cli":
                        return "pipx"
        except (OSError, subprocess.SubprocessError):
            pass

    try:
        proc = subprocess.run(
            [sys.executable, "-m", "pip", "show", "ask-cli"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if proc.returncode == 0:
            return "pip"
    except (OSError, subprocess.SubprocessError):
        pass

    return "unknown"


def _ps_quote(value: str) -> str:
    """Single-quote a string safely for PowerShell."""
    return "'" + value.replace("'", "''") + "'"


def _build_windows_managed_uninstall_script(install_dir: Path, shim_path: Path) -> str:
    """Build a PowerShell script that waits for ask.exe exit, deletes files, and cleans PATH."""
    bin_dir = str(shim_path.parent)
    target_dir = str(install_dir)
    q_target = _ps_quote(target_dir)
    q_bin = _ps_quote(bin_dir)
    return (
        f"$target = {q_target}; "
        f"$bin = {q_bin}; "
        "for ($i = 0; $i -lt 8; $i++) { "
        "  Start-Sleep -Seconds 1; "
        "  if (-not (Test-Path -LiteralPath $target)) { break }; "
        "  try { Remove-Item -LiteralPath $target -Recurse -Force -ErrorAction Stop; break } catch {} "
        "}; "
        "$p = [Environment]::GetEnvironmentVariable('Path', 'User'); "
        "if ($p) { "
        "  $clean = ($p -split ';' | Where-Object { $_ -and ($_.TrimEnd('\\') -ine $bin.TrimEnd('\\')) }) -join ';'; "
        "  if ($clean -ne $p) { [Environment]::SetEnvironmentVariable('Path', $clean, 'User') } "
        "}"
    )


def _spawn_windows_powershell_detached(script: str) -> None:
    """Launch a hidden detached PowerShell command that survives parent process exit."""
    flags = (
        getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        | getattr(subprocess, "DETACHED_PROCESS", 0)
        | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    )
    subprocess.Popen(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-WindowStyle",
            "Hidden",
            "-Command",
            script,
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
        close_fds=True,
    )


def run_package_uninstall(
    method: Literal["managed_venv", "pipx", "pip", "unknown"],
) -> tuple[bool, str]:
    """Invoke the detected package manager to uninstall ask-cli.

    On Windows, uninstalling the active executable from inside itself can fail
    due to file locks on `ask.exe`, so spawn a detached PowerShell cleanup
    command with retry after local files and tokens have already been removed.
    """
    if method == "managed_venv":
        paths = _get_managed_install_paths()
        if paths is None:
            return False, "Could not locate ASK CLI managed install directory."
        install_dir, shim_path = paths
        if sys.platform == "win32":
            try:
                _spawn_windows_powershell_detached(
                    _build_windows_managed_uninstall_script(install_dir, shim_path)
                )
                return (
                    True,
                    f"Removing {install_dir} and cleaning user PATH right after this command exits "
                    "(takes ~2 seconds; open a new terminal to verify `ask` is gone).",
                )
            except OSError as exc:
                return False, f"Failed to remove {install_dir} ({exc}). Delete it manually."
        try:
            if shim_path.exists() or shim_path.is_symlink():
                shim_path.unlink()
            if install_dir.exists():
                shutil.rmtree(install_dir)
            return True, f"Removed ASK CLI from {install_dir}."
        except OSError as exc:
            return False, f"Failed to remove {install_dir} ({exc}). Delete it manually."

    if method == "pipx":
        cmd = ["pipx", "uninstall", "ask-cli"]
    elif method == "pip":
        cmd = [sys.executable, "-m", "pip", "uninstall", "-y", "ask-cli"]
    else:
        return (
            False,
            "Could not detect installation manager automatically. "
            "Run `pipx uninstall ask-cli` or `python -m pip uninstall ask-cli` manually.",
        )

    if sys.platform == "win32" and method == "pipx":
        try:
            _spawn_windows_powershell_detached("Start-Sleep -Seconds 2; pipx uninstall ask-cli")
            return (
                True,
                "Scheduled `pipx uninstall ask-cli` to finish ~2 seconds after this command exits.",
            )
        except OSError as exc:
            return (
                False,
                f"Failed to launch pipx ({exc}). Run `pipx uninstall ask-cli` manually.",
            )

    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)
        if proc.returncode == 0:
            return True, f"Uninstalled ask-cli using {method}."
        err = (proc.stderr or proc.stdout or "").strip()
        return (
            False,
            f"{method} uninstall failed{f': {err}' if err else '.'} "
            f"Run `{' '.join(cmd)}` manually.",
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return (
            False,
            f"Could not run {method} ({exc}). Run `{' '.join(cmd)}` manually.",
        )
