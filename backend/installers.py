"""Tiny, zero-dependency, SHA-256-verified cross-platform installers.

Also provides a reproducible pure-client artifact builder (ONLY `ask_cli/*.py`,
zero backend files, zero secrets) so installers never clone the entire Git repo
and never download backend or dev dependencies onto client computers.
"""

from __future__ import annotations

import hashlib
import io
import zipfile
from functools import lru_cache
from pathlib import Path

from ask_cli import __version__

DEFAULT_BACKEND_URL = "https://dev-cli-ask.vercel.app"
_CLIENT_PKG_DIR = Path(__file__).resolve().parent.parent / "ask_cli"


@lru_cache(maxsize=1)
def build_client_zip_and_sha256() -> tuple[bytes, str, str]:
    """Build deterministic pure-client zip bytes + SHA-256 + version (cached in memory)."""
    buf = io.BytesIO()
    py_files = sorted(
        p for p in _CLIENT_PKG_DIR.rglob("*.py") if "__pycache__" not in p.parts
    )
    if not py_files:
        raise RuntimeError("ask_cli package files not found.")

    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for file_path in py_files:
            arcname = f"ask_cli/{file_path.relative_to(_CLIENT_PKG_DIR).as_posix()}"
            info = zipfile.ZipInfo(arcname, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, file_path.read_bytes())

    data = buf.getvalue()
    digest = hashlib.sha256(data).hexdigest()
    return data, digest, __version__


def render_windows_ps1(
    backend_url: str = DEFAULT_BACKEND_URL,
    version: str = __version__,
) -> str:
    """Return a SHA-256-verified, zero-dependency PowerShell installer for Windows."""
    clean_url = backend_url.rstrip("/")
    return f"""# ASK CLI v{version} installer for Windows (0 extra packages, SHA-256 verified, no admin)
$ErrorActionPreference = 'Stop'

$BackendUrl  = '{clean_url}'
$TargetVer   = '{version}'
$ArtifactUrl = "$BackendUrl/artifact/ask-cli.zip"
$ChecksumUrl = "$BackendUrl/artifact/ask-cli.sha256"
$InstallDir  = Join-Path $env:LOCALAPPDATA 'ask-cli'
$AppDir      = Join-Path $InstallDir 'app'
$BinDir      = Join-Path $InstallDir 'bin'
$ShimPath    = Join-Path $BinDir 'ask.cmd'
$ConfigDir   = Join-Path $env:APPDATA 'ask-cli'
$ConfigFile  = Join-Path $ConfigDir 'config.json'

# 1. Detect existing compatible version and skip unnecessary reinstall
if (Test-Path -LiteralPath $ShimPath) {{
    try {{
        $CurrentOut = & $ShimPath --version 2>$null
        if ($LASTEXITCODE -eq 0 -and $CurrentOut -match [regex]::Escape("v$TargetVer")) {{
            Write-Host "ASK CLI v$TargetVer is already installed."
            exit 0
        }}
        if ($CurrentOut) {{ Write-Host "Upgrading existing install ($($CurrentOut.Trim())) -> v$TargetVer..." }}
    }} catch {{}}
}}

Write-Host "Installing ASK CLI v$TargetVer (~20 KB, zero extra packages)..."

# 2. Check Python 3.11+
$PyExe = $null
$PyPrefix = @()
foreach ($candidate in @(@('py', '-3'), @('python'), @('python3'))) {{
    try {{
        $exe = $candidate[0]
        $pyArgs = @()
        if ($candidate.Length -gt 1) {{ $pyArgs = $candidate[1..($candidate.Length - 1)] }}
        $ver = & $exe @pyArgs -c "import sys; print(f'{{sys.version_info[0]}}.{{sys.version_info[1]}}')" 2>$null
        if ($LASTEXITCODE -eq 0 -and $ver) {{
            $parts = $ver.Trim().Split('.')
            if ([int]$parts[0] -gt 3 -or ([int]$parts[0] -eq 3 -and [int]$parts[1] -ge 11)) {{
                $PyExe = (Get-Command $exe -ErrorAction Stop).Source
                $PyPrefix = $pyArgs
                break
            }}
        }}
    }} catch {{}}
}}

if (-not $PyExe) {{
    Write-Error 'Python 3.11+ is required. Install it from https://www.python.org/downloads/ and re-run.'
    exit 1
}}

# 3. Download pure-client zip and verify SHA-256 before modifying install
$TmpZip = Join-Path $env:TEMP "ask-cli-$TargetVer.zip"
$TmpExt = Join-Path $env:TEMP "ask-cli-ext-$TargetVer"
if (Test-Path -LiteralPath $TmpExt) {{ Remove-Item -LiteralPath $TmpExt -Recurse -Force }}

try {{
    Invoke-WebRequest -Uri $ArtifactUrl -OutFile $TmpZip -UseBasicParsing
    $ExpectedHash = ((Invoke-WebRequest -Uri $ChecksumUrl -UseBasicParsing).Content -split '\\s+')[0].Trim().ToLower()
    $ActualHash   = (Get-FileHash -LiteralPath $TmpZip -Algorithm SHA256).Hash.ToLower()
    if (-not $ExpectedHash -or $ExpectedHash.Length -ne 64 -or $ActualHash -ne $ExpectedHash) {{
        throw "SHA-256 verification failed! Expected=$ExpectedHash Actual=$ActualHash"
    }}
    Write-Host "SHA-256 verified ($($ActualHash.Substring(0, 12))...)"

    # 4. Extract only ask_cli/ with safe rollback backup
    Expand-Archive -LiteralPath $TmpZip -DestinationPath $TmpExt -Force
    $ExtractedPkg = Join-Path $TmpExt 'ask_cli'
    if (-not (Test-Path -LiteralPath (Join-Path $ExtractedPkg '__init__.py'))) {{
        throw 'Downloaded archive is missing ask_cli/__init__.py.'
    }}

    New-Item -ItemType Directory -Force -Path $AppDir, $BinDir, $ConfigDir | Out-Null
    $TargetPkg = Join-Path $AppDir 'ask_cli'
    $BackupPkg = Join-Path $AppDir 'ask_cli.bak'
    if (Test-Path -LiteralPath $BackupPkg) {{ Remove-Item -LiteralPath $BackupPkg -Recurse -Force }}
    if (Test-Path -LiteralPath $TargetPkg) {{ Rename-Item -LiteralPath $TargetPkg -NewName 'ask_cli.bak' }}
    try {{
        Copy-Item -LiteralPath $ExtractedPkg -Destination $TargetPkg -Recurse -Force
    }} catch {{
        if (Test-Path -LiteralPath $TargetPkg) {{ Remove-Item -LiteralPath $TargetPkg -Recurse -Force -ErrorAction SilentlyContinue }}
        if (Test-Path -LiteralPath $BackupPkg) {{ Rename-Item -LiteralPath $BackupPkg -NewName 'ask_cli' }}
        throw
    }}
    if (Test-Path -LiteralPath $BackupPkg) {{ Remove-Item -LiteralPath $BackupPkg -Recurse -Force -ErrorAction SilentlyContinue }}
}} finally {{
    Remove-Item -LiteralPath $TmpZip -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $TmpExt -Recurse -Force -ErrorAction SilentlyContinue
}}

# Remove legacy venv if upgrading from v1
$OldVenv = Join-Path $InstallDir 'venv'
if (Test-Path -LiteralPath $OldVenv) {{ Remove-Item -LiteralPath $OldVenv -Recurse -Force -ErrorAction SilentlyContinue }}

# 5. Write ask.cmd shim
$PrefixStr = if ($PyPrefix.Count -gt 0) {{ ($PyPrefix -join ' ') + ' ' }} else {{ '' }}
$ShimBody  = "@echo off`r`nsetlocal`r`nset `"PYTHONPATH=$AppDir`"`r`n`"$PyExe`" $PrefixStr-m ask_cli %*`r`n"
[System.IO.File]::WriteAllText($ShimPath, $ShimBody, [System.Text.ASCIIEncoding]::new())

# 6. Preserve existing config.json on upgrade (write BOM-free only if missing)
if (-not (Test-Path -LiteralPath $ConfigFile)) {{
    $cfgJson = (@{{ backend_url = $BackendUrl }} | ConvertTo-Json)
    [System.IO.File]::WriteAllText($ConfigFile, $cfgJson, [System.Text.UTF8Encoding]::new($false))
}}

# 7. Configure User PATH (no admin required)
$UserPath = [Environment]::GetEnvironmentVariable('Path', 'User')
if (-not $UserPath) {{ $UserPath = '' }}
if (($UserPath -split ';') -notcontains $BinDir) {{
    $NewPath = if ($UserPath.Trim()) {{ "$UserPath;$BinDir" }} else {{ $BinDir }}
    [Environment]::SetEnvironmentVariable('Path', $NewPath, 'User')
    $env:Path = "$env:Path;$BinDir"
}}

Write-Host ''
Write-Host "ASK CLI v$TargetVer installed successfully (0 extra packages)!"
Write-Host 'Next:'
Write-Host '  ask login     (first time only)'
Write-Host '  ask status    (check health and auth)'
Write-Host '  ask "What is recursion?"'
"""


def render_posix_sh(
    backend_url: str = DEFAULT_BACKEND_URL,
    version: str = __version__,
) -> str:
    """Return a SHA-256-verified, zero-dependency POSIX installer for Linux & macOS."""
    clean_url = backend_url.rstrip("/")
    return f"""#!/usr/bin/env sh
# ASK CLI v{version} installer for Linux & macOS (0 extra packages, SHA-256 verified, no sudo)
set -eu

BACKEND_URL="{clean_url}"
TARGET_VER="{version}"
ARTIFACT_URL="$BACKEND_URL/artifact/ask-cli.zip"
CHECKSUM_URL="$BACKEND_URL/artifact/ask-cli.sha256"
INSTALL_DIR="$HOME/.local/share/ask-cli"
APP_DIR="$INSTALL_DIR/app"
BIN_DIR="$HOME/.local/bin"
SHIM_PATH="$BIN_DIR/ask"

if [ "$(uname -s)" = "Darwin" ]; then
  CONFIG_DIR="$HOME/Library/Application Support/ask-cli"
else
  CONFIG_DIR="${{XDG_CONFIG_HOME:-$HOME/.config}}/ask-cli"
fi
CONFIG_FILE="$CONFIG_DIR/config.json"

# 1. Skip reinstall if already at target version
if [ -x "$SHIM_PATH" ]; then
  CUR="$("$SHIM_PATH" --version 2>/dev/null || true)"
  case "$CUR" in
    *"v$TARGET_VER"*)
      echo "ASK CLI v$TARGET_VER is already installed."
      exit 0
      ;;
  esac
  if [ -n "$CUR" ]; then
    echo "Upgrading existing install ($CUR) -> v$TARGET_VER..."
  fi
fi

echo "Installing ASK CLI v$TARGET_VER (~20 KB, zero extra packages)..."

# 2. Check Python 3.11+
PY=""
for cand in python3 python; do
  if command -v "$cand" >/dev/null 2>&1; then
    if "$cand" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
      PY="$(command -v "$cand")"
      break
    fi
  fi
done

if [ -z "$PY" ]; then
  echo "Error: Python 3.11+ is required." >&2
  exit 1
fi

TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

# 3. Download pure-client zip & SHA-256 checksum and verify before installing
curl -fsSL "$ARTIFACT_URL" -o "$TMP_DIR/ask-cli.zip"
EXPECTED_SHA="$(curl -fsSL "$CHECKSUM_URL" | awk '{{print $1}}')"

"$PY" - "$TMP_DIR/ask-cli.zip" "$EXPECTED_SHA" "$APP_DIR" <<'PYEOF'
import hashlib, pathlib, shutil, sys, zipfile

zip_path = pathlib.Path(sys.argv[1])
expected = sys.argv[2].strip().lower()
app_dir = pathlib.Path(sys.argv[3])

if len(expected) != 64:
    raise SystemExit("Invalid SHA-256 checksum received.")
actual = hashlib.sha256(zip_path.read_bytes()).hexdigest()
if actual != expected:
    raise SystemExit(f"SHA-256 verification failed! expected={{expected}} actual={{actual}}")
print(f"SHA-256 verified ({{actual[:12]}}...)")

staging = zip_path.parent / "staging"
target_stage = staging / "ask_cli"
target_stage.mkdir(parents=True, exist_ok=True)
with zipfile.ZipFile(zip_path) as zf:
    for member in zf.infolist():
        norm = member.filename.replace("\\\\", "/")
        if norm.startswith("/") or ".." in norm.split("/"):
            raise SystemExit("Unsafe path inside archive.")
        parts = norm.split("/")
        if parts[0] != "ask_cli" or len(parts) < 2 or not parts[1]:
            continue
        dest = target_stage.joinpath(*parts[1:]).resolve()
        if not str(dest).startswith(str(target_stage.resolve())):
            raise SystemExit("Archive escaped target directory.")
        if member.is_dir():
            dest.mkdir(parents=True, exist_ok=True)
        else:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(zf.read(member))

app_dir.mkdir(parents=True, exist_ok=True)
live = app_dir / "ask_cli"
backup = app_dir / "ask_cli.bak"
if backup.exists():
    shutil.rmtree(backup)
try:
    if live.exists():
        live.rename(backup)
    shutil.copytree(target_stage, live)
except Exception:
    if live.exists():
        shutil.rmtree(live, ignore_errors=True)
    if backup.exists():
        backup.rename(live)
    raise
if backup.exists():
    shutil.rmtree(backup, ignore_errors=True)
PYEOF

rm -rf "$INSTALL_DIR/venv"
mkdir -p "$BIN_DIR" "$CONFIG_DIR"

cat > "$SHIM_PATH" <<EOF
#!/usr/bin/env sh
PYTHONPATH="$APP_DIR" exec "$PY" -m ask_cli "\\$@"
EOF
chmod +x "$SHIM_PATH"

# Preserve existing config.json on upgrade
if [ ! -f "$CONFIG_FILE" ]; then
  printf '{{\\n  "backend_url": "%s"\\n}}\\n' "$BACKEND_URL" > "$CONFIG_FILE"
fi

case ":$PATH:" in
  *":$BIN_DIR:"*) ;;
  *) echo "Note: Add $BIN_DIR to your PATH (export PATH=\\"$BIN_DIR:\\$PATH\\")" ;;
esac

echo ""
echo "ASK CLI v$TARGET_VER installed successfully (0 extra packages)!"
echo "Next:"
echo "  ask login     (first time only)"
echo '  ask status    (check health and auth)'
echo '  ask "What is recursion?"'
"""
