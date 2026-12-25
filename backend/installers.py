"""Tiny, zero-dependency cross-platform install scripts served over HTTPS.

Installs ONLY the pure-stdlib `ask_cli/` package (~25 KB) straight from GitHub.
No pip, no venv, no 36-package download, no git, no pipx, no admin required.
"""

from __future__ import annotations

DEFAULT_REPO_ZIP = "https://github.com/Debanjan110d/Dev_cli-ask/archive/refs/heads/main.zip"
DEFAULT_BACKEND_URL = "https://dev-cli-ask.vercel.app"


def render_windows_ps1(backend_url: str = DEFAULT_BACKEND_URL) -> str:
    """Return an instant, zero-dependency PowerShell installer for Windows 10/11."""
    clean_url = backend_url.rstrip("/")
    return f"""# ASK CLI ultra-light installer for Windows (0 extra packages, no pip/venv/git/admin)
$ErrorActionPreference = 'Stop'

$BackendUrl = '{clean_url}'
$RepoZip    = '{DEFAULT_REPO_ZIP}'
$InstallDir = Join-Path $env:LOCALAPPDATA 'ask-cli'
$AppDir     = Join-Path $InstallDir 'app'
$BinDir     = Join-Path $InstallDir 'bin'
$ConfigDir  = Join-Path $env:APPDATA 'ask-cli'
$ConfigFile = Join-Path $ConfigDir 'config.json'

Write-Host 'Installing ASK CLI (~25 KB, zero extra packages)...'

# Locate Python 3.11+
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

# Clean previous install directory if upgrading
$TmpZip = Join-Path $env:TEMP 'ask-cli-main.zip'
$TmpExt = Join-Path $env:TEMP 'ask-cli-extract'
if (Test-Path $TmpExt) {{ Remove-Item -LiteralPath $TmpExt -Recurse -Force }}

# Download tiny repo zip (~80 KB) and copy ONLY ask_cli/ (~25 KB)
Invoke-WebRequest -Uri $RepoZip -OutFile $TmpZip -UseBasicParsing
Expand-Archive -Path $TmpZip -DestinationPath $TmpExt -Force
$ExtractedPkg = Join-Path (Get-ChildItem -Path $TmpExt -Directory | Select-Object -First 1).FullName 'ask_cli'

New-Item -ItemType Directory -Force -Path $AppDir, $BinDir, $ConfigDir | Out-Null
$TargetPkg = Join-Path $AppDir 'ask_cli'
if (Test-Path $TargetPkg) {{ Remove-Item -LiteralPath $TargetPkg -Recurse -Force }}
Copy-Item -Path $ExtractedPkg -Destination $TargetPkg -Recurse -Force

Remove-Item -LiteralPath $TmpZip -Force -ErrorAction SilentlyContinue
Remove-Item -LiteralPath $TmpExt -Recurse -Force -ErrorAction SilentlyContinue

# Remove legacy bloated venv if upgrading from the older installer
$OldVenv = Join-Path $InstallDir 'venv'
if (Test-Path $OldVenv) {{ Remove-Item -LiteralPath $OldVenv -Recurse -Force -ErrorAction SilentlyContinue }}

# Write tiny ask.cmd launcher (runs pure-stdlib ask_cli directly on system Python)
$PrefixStr = if ($PyPrefix.Count -gt 0) {{ ($PyPrefix -join ' ') + ' ' }} else {{ '' }}
$ShimPath  = Join-Path $BinDir 'ask.cmd'
$ShimBody  = "@echo off`r`nsetlocal`r`nset `"PYTHONPATH=$AppDir`"`r`n`"$PyExe`" $PrefixStr-m ask_cli %*`r`n"
[System.IO.File]::WriteAllText($ShimPath, $ShimBody, [System.Text.ASCIIEncoding]::new())

# Pre-configure backend URL without UTF-8 BOM
$cfgJson = (@{{ backend_url = $BackendUrl }} | ConvertTo-Json)
[System.IO.File]::WriteAllText($ConfigFile, $cfgJson, [System.Text.UTF8Encoding]::new($false))

# Add BinDir to User PATH (no admin required)
$UserPath = [Environment]::GetEnvironmentVariable('Path', 'User')
if (-not $UserPath) {{ $UserPath = '' }}
if (($UserPath -split ';') -notcontains $BinDir) {{
    $NewPath = if ($UserPath.Trim()) {{ "$UserPath;$BinDir" }} else {{ $BinDir }}
    [Environment]::SetEnvironmentVariable('Path', $NewPath, 'User')
    $env:Path = "$env:Path;$BinDir"
}}

Write-Host ''
Write-Host 'ASK CLI installed in seconds (0 extra packages)!'
Write-Host 'Next:'
Write-Host '  ask login'
Write-Host '  ask "What is recursion?"'
"""


def render_posix_sh(backend_url: str = DEFAULT_BACKEND_URL) -> str:
    """Return an instant, zero-dependency POSIX shell installer for Linux & macOS."""
    clean_url = backend_url.rstrip("/")
    return f"""#!/usr/bin/env sh
# ASK CLI ultra-light installer for Linux & macOS (0 extra packages, no pip/venv/git/sudo)
set -eu

BACKEND_URL="{clean_url}"
REPO_ZIP="{DEFAULT_REPO_ZIP}"
INSTALL_DIR="$HOME/.local/share/ask-cli"
APP_DIR="$INSTALL_DIR/app"
BIN_DIR="$HOME/.local/bin"

if [ "$(uname -s)" = "Darwin" ]; then
  CONFIG_DIR="$HOME/Library/Application Support/ask-cli"
else
  CONFIG_DIR="${{XDG_CONFIG_HOME:-$HOME/.config}}/ask-cli"
fi
CONFIG_FILE="$CONFIG_DIR/config.json"

echo "Installing ASK CLI (~25 KB, zero extra packages)..."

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

curl -fsSL "$REPO_ZIP" -o "$TMP_DIR/repo.zip"
"$PY" - "$TMP_DIR/repo.zip" "$APP_DIR" <<'PYEOF'
import pathlib, shutil, sys, zipfile
zip_path, app_dir = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
target = app_dir / "ask_cli"
if target.exists():
    shutil.rmtree(target)
app_dir.mkdir(parents=True, exist_ok=True)
with zipfile.ZipFile(zip_path) as zf:
    for name in zf.namelist():
        parts = name.split("/", 2)
        if len(parts) == 3 and parts[1] == "ask_cli" and parts[2]:
            dest = target / parts[2]
            if name.endswith("/"):
                dest.mkdir(parents=True, exist_ok=True)
            else:
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(zf.read(name))
PYEOF

rm -rf "$INSTALL_DIR/venv"
mkdir -p "$BIN_DIR" "$CONFIG_DIR"

cat > "$BIN_DIR/ask" <<EOF
#!/usr/bin/env sh
PYTHONPATH="$APP_DIR" exec "$PY" -m ask_cli "\\$@"
EOF
chmod +x "$BIN_DIR/ask"

printf '{{\\n  "backend_url": "%s"\\n}}\\n' "$BACKEND_URL" > "$CONFIG_FILE"

case ":$PATH:" in
  *":$BIN_DIR:"*) ;;
  *) echo "Note: Add $BIN_DIR to your PATH (export PATH=\\"$BIN_DIR:\\$PATH\\")" ;;
esac

echo ""
echo "ASK CLI installed in seconds (0 extra packages)!"
echo "Next:"
echo "  ask login"
echo '  ask "What is recursion?"'
"""
