"""Explicit, SHA-256-verified self-updater with rollback support (zero-dep stdlib).

Never runs automatically on normal CLI startup. Preserves config.json,
credentials.json, and manifest.json across every upgrade.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import tempfile
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

from ask_cli import __version__

GITHUB_REPO = "Debanjan110d/Dev_cli-ask"
RELEASES_API_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
USER_AGENT = f"ASK-CLI/{__version__}"
_SEMVER_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:[.\-+].*)?$")


class UpdateError(Exception):
    """User-friendly error raised when checking or applying an update fails."""


@dataclass(frozen=True)
class ReleaseInfo:
    version: str
    tag_name: str
    artifact_name: str
    artifact_url: str
    checksum_url: str | None


def parse_version(raw: str) -> tuple[int, int, int]:
    """Parse a semantic version string like '2.0.0' or 'v2.0.0'."""
    match = _SEMVER_RE.match(raw.strip())
    if not match:
        raise UpdateError(f"Unrecognized version format: {raw!r}")
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def is_newer_version(candidate: str, current: str = __version__) -> bool:
    return parse_version(candidate) > parse_version(current)


def verify_sha256(file_path: Path, expected_digest: str) -> bool:
    """Verify a file's SHA-256 hex digest using streaming reads."""
    expected = expected_digest.strip().lower().split()[0]
    if len(expected) != 64 or not all(ch in "0123456789abcdef" for ch in expected):
        raise UpdateError("Checksum file does not contain a valid SHA-256 digest.")
    digest = hashlib.sha256()
    with file_path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest() == expected


def _fetch_bytes(url: str, timeout: float = 20.0) -> bytes:
    if not url.startswith("https://"):
        raise UpdateError("Refusing to download update over insecure non-HTTPS URL.")
    req = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise UpdateError("No published GitHub release found yet.") from exc
        raise UpdateError(f"Failed to fetch release metadata (HTTP {exc.code}).") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise UpdateError("Network error while checking for updates.") from exc


def fetch_latest_release(api_url: str = RELEASES_API_URL) -> ReleaseInfo:
    """Query the latest published GitHub Release and locate its client zip & SHA-256."""
    raw = _fetch_bytes(api_url, timeout=15.0)
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise UpdateError("Received malformed release metadata.") from exc

    tag_name = str(data.get("tag_name") or "").strip()
    if not tag_name:
        raise UpdateError("Latest release is missing a version tag.")
    version = tag_name.lstrip("v")

    assets = data.get("assets") or []
    artifact_name = ""
    artifact_url = ""
    checksum_url: str | None = None
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "")
        dl_url = str(asset.get("browser_download_url") or "")
        if name.startswith("ask-cli-") and name.endswith(".zip"):
            artifact_name = name
            artifact_url = dl_url
        elif name.startswith("ask-cli-") and name.endswith(".zip.sha256"):
            checksum_url = dl_url

    if not artifact_url:
        raise UpdateError(f"Release {tag_name} does not include a versioned ask-cli zip artifact.")

    return ReleaseInfo(
        version=version,
        tag_name=tag_name,
        artifact_name=artifact_name,
        artifact_url=artifact_url,
        checksum_url=checksum_url,
    )


def _safe_extract_ask_cli(zip_path: Path, staging_dir: Path) -> Path:
    """Extract only `ask_cli/` files from zip, rejecting path-traversal entries."""
    staging_resolved = staging_dir.resolve()
    target_pkg = staging_resolved / "ask_cli"
    target_pkg.mkdir(parents=True, exist_ok=True)
    extracted_count = 0

    with zipfile.ZipFile(zip_path) as zf:
        for member in zf.infolist():
            norm = member.filename.replace("\\", "/")
            if norm.startswith("/") or ".." in norm.split("/"):
                raise UpdateError("Update archive contains unsafe paths; aborting.")
            parts = norm.split("/")
            if "ask_cli" not in parts:
                continue
            idx = parts.index("ask_cli")
            rel_parts = parts[idx + 1 :]
            if not rel_parts or (len(rel_parts) == 1 and not rel_parts[0]):
                continue
            dest = (target_pkg.joinpath(*rel_parts)).resolve()
            if not str(dest).startswith(str(target_pkg.resolve())):
                raise UpdateError("Update archive escaped target directory; aborting.")
            if member.is_dir():
                dest.mkdir(parents=True, exist_ok=True)
            else:
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(zf.read(member))
                extracted_count += 1

    if extracted_count == 0 or not (target_pkg / "__init__.py").is_file():
        raise UpdateError("Update archive does not contain a valid ask_cli package.")
    return target_pkg


def apply_verified_update(
    release: ReleaseInfo,
    app_dir: Path,
) -> None:
    """Download, verify SHA-256, and atomically swap `app_dir/ask_cli` with rollback."""
    if not release.checksum_url:
        raise UpdateError(
            f"Release {release.tag_name} is missing a SHA-256 checksum file; refusing unverified update."
        )

    with tempfile.TemporaryDirectory(prefix="ask-cli-update-") as tmp:
        tmp_path = Path(tmp)
        zip_path = tmp_path / release.artifact_name
        checksum_raw = _fetch_bytes(release.checksum_url, timeout=15.0).decode("utf-8", errors="replace")
        zip_bytes = _fetch_bytes(release.artifact_url, timeout=30.0)
        zip_path.write_bytes(zip_bytes)

        if not verify_sha256(zip_path, checksum_raw):
            raise UpdateError("SHA-256 checksum verification failed; update aborted safely.")

        staged_pkg = _safe_extract_ask_cli(zip_path, tmp_path / "staging")
        app_dir.mkdir(parents=True, exist_ok=True)
        live_pkg = app_dir / "ask_cli"
        backup_pkg = app_dir / "ask_cli.bak"

        if backup_pkg.exists():
            shutil.rmtree(backup_pkg)

        try:
            if live_pkg.exists():
                live_pkg.rename(backup_pkg)
            shutil.copytree(staged_pkg, live_pkg)
        except Exception as exc:
            # Roll back immediately if swapping failed.
            if live_pkg.exists():
                shutil.rmtree(live_pkg, ignore_errors=True)
            if backup_pkg.exists():
                backup_pkg.rename(live_pkg)
            raise UpdateError(f"Update failed and was rolled back: {exc}") from exc

        if backup_pkg.exists():
            shutil.rmtree(backup_pkg, ignore_errors=True)
