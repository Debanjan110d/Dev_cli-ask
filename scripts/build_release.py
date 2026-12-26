"""Build versioned, checksummed, pure-client ASK CLI release artifacts.

Produces in `dist/`:
  - ask-cli-<version>.zip         (ONLY `ask_cli/*.py` — zero backend/dev files)
  - ask-cli-<version>.zip.sha256  (SHA-256 checksum)
  - release-manifest.json         (version, artifact name, size, SHA-256)
"""

from __future__ import annotations

import hashlib
import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ask_cli import __version__  # noqa: E402

DIST_DIR = ROOT / "dist"
PKG_DIR = ROOT / "ask_cli"


def build_release(output_dir: Path = DIST_DIR, version: str = __version__) -> dict:
    output_dir.mkdir(parents=True, exist_ok=True)
    zip_name = f"ask-cli-{version}.zip"
    zip_path = output_dir / zip_name

    py_files = sorted(p for p in PKG_DIR.rglob("*.py") if "__pycache__" not in p.parts)
    if not py_files:
        raise RuntimeError("No Python files found in ask_cli/.")

    # Deterministic zip timestamps/order so checksums are reproducible.
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for file_path in py_files:
            arcname = f"ask_cli/{file_path.relative_to(PKG_DIR).as_posix()}"
            info = zipfile.ZipInfo(arcname, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, file_path.read_bytes())

    digest = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    sha_path = output_dir / f"{zip_name}.sha256"
    sha_path.write_text(f"{digest}  {zip_name}\n", encoding="utf-8")

    manifest = {
        "name": "ask-cli",
        "version": version,
        "artifact": zip_name,
        "checksum_file": f"{zip_name}.sha256",
        "sha256": digest,
        "size_bytes": zip_path.stat().st_size,
        "file_count": len(py_files),
    }
    manifest_path = output_dir / "release-manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


if __name__ == "__main__":
    info = build_release()
    print(json.dumps(info, indent=2))
