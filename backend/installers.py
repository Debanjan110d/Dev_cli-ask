"""Short, transparent cross-platform install scripts served over HTTPS.

Allows installing ASK CLI with a single short command without requiring pipx,
git, or administrator privileges. Neither script contains any secrets.
"""

from __future__ import annotations

DEFAULT_REPO_ZIP = "https://github.com/Debanjan110d/Dev_cli-ask/archive/refs/heads/main.zip"
DEFAULT_BACKEND_URL = "https://dev-cli-ask.vercel.app"


def render_windows_ps1(backend_url: str = DEFAULT_BACKEND_URL) -> str:
    """Return a clean, no-admin PowerShell installer for Windows 10/11."""
    clean_url = backend_url.rstrip("/")
    return f"""# ASK CLI installer for Windows (no admin, no pipx, no git required)
$ErrorActionPreference = 'Stop'

$BackendUrl = '{clean_url}'
$RepoZip    = '{DEFAULT_REPO_ZIP}'
$InstallDir = Join-Path $env:LOCALAPPDATA 'ask-cli'
$VenvDir    = Join-Path $InstallDir 'venv'
$BinDir     = Join-Path $InstallDir 'bin'
$ConfigDir  = Join-Path $env:APPDATA 'ask-cli'
$ConfigFile = Join-Path $ConfigDir 'config.json'

Write-Host 'Installing ASK CLI...'

# Find Python 3.11+
$PyCmd = $null
foreach ($candidate in @(@('py', '-3'), @('python'), @('python3'))) {{
    try {{
        $exe = $candidate[0]
        $pyArgs = @()
        if ($candidate.Length -gt 1) {{ $pyArgs = $candidate[1..($candidate.Length - 1)] }}
        $ver = & $exe @pyArgs -c "import sys; print(f'{{sys.version_info[0]}}.{{sys.version_info[1]}}')" 2>$null
        if ($LASTEXITCODE -eq 0 -and $ver) {{
            $parts = $ver.Trim().Split('.')
            if ([int]$parts[0] -gt 3 -or ([int]$parts[0] -eq 3 -and [int]$parts[1] -ge 11)) {{
                $PyCmd = $candidate
                break
            }}
        }}
    }} catch {{}}
}}

if (-not $PyCmd) {{
    Write-Error 'Python 3.11+ is required. Install it from https://www.python.org/downloads/ and re-run this command.'
    exit 1
}}

New-Item -ItemType Directory -Force -Path $InstallDir, $BinDir, $ConfigDir | Out-Null

# Create or refresh isolated virtual environment
$VenvPy = Join-Path $VenvDir 'Scripts\\python.exe'
if (-not (Test-Path $VenvPy)) {{
    $exe = $PyCmd[0]
    $pyArgs = @()
    if ($PyCmd.Length -gt 1) {{ $pyArgs = $PyCmd[1..($PyCmd.Length - 1)] }}
    & $exe @pyArgs -m venv $VenvDir
    if ($LASTEXITCODE -ne 0) {{ throw 'Failed to create isolated Python environment.' }}
}}

# Install ASK CLI straight from GitHub zip (no git required)
Write-Host 'Step 1/2: Upgrading pip...'
& $VenvPy -m pip install --upgrade pip
if ($LASTEXITCODE -ne 0) {{ throw 'Failed to upgrade pip inside venv.' }}
Write-Host 'Step 2/2: Installing ASK CLI...'
& $VenvPy -m pip install --upgrade $RepoZip
if ($LASTEXITCODE -ne 0) {{ throw 'Failed to install ASK CLI.' }}

# Create ask.cmd shim
$ShimPath = Join-Path $BinDir 'ask.cmd'
$AskExe   = Join-Path $VenvDir 'Scripts\\ask.exe'
[System.IO.File]::WriteAllText($ShimPath, "@echo off`r`n`"$AskExe`" %*`r`n", [System.Text.ASCIIEncoding]::new())

# Pre-configure backend URL without UTF-8 BOM (compatible with Python json.loads)
if (-not (Test-Path $ConfigFile)) {{
    $cfgJson = @{{ backend_url = $BackendUrl }} | ConvertTo-Json
    [System.IO.File]::WriteAllText($ConfigFile, $cfgJson, [System.Text.UTF8Encoding]::new($false))
}}

# Add BinDir to User PATH (no admin required)
$UserPath = [Environment]::GetEnvironmentVariable('Path', 'User')
if (-not $UserPath) {{ $UserPath = '' }}
if (($UserPath -split ';') -notcontains $BinDir) {{
    $NewPath = if ($UserPath.Trim()) {{ "$UserPath;$BinDir" }} else {{ $BinDir }}
    [Environment]::SetEnvironmentVariable('Path', $NewPath, 'User')
    $env:Path = "$env:Path;$BinDir"
    Write-Host "Added $BinDir to your user PATH (restart existing terminals if needed)."
}}

Write-Host ''
Write-Host 'ASK CLI installed successfully!'
Write-Host 'Next steps:'
Write-Host '  1. ask login'
Write-Host '  2. ask "What is recursion?"'
"""


def render_posix_sh(backend_url: str = DEFAULT_BACKEND_URL) -> str:
    """Return a clean, no-root POSIX shell installer for Linux and macOS."""
    clean_url = backend_url.rstrip("/")
    return f"""#!/usr/bin/env sh
# ASK CLI installer for Linux & macOS (no sudo, no pipx, no git required)
set -eu

BACKEND_URL="{clean_url}"
REPO_ZIP="{DEFAULT_REPO_ZIP}"
INSTALL_DIR="$HOME/.local/share/ask-cli"
VENV_DIR="$INSTALL_DIR/venv"
BIN_DIR="$HOME/.local/bin"

if [ "$(uname -s)" = "Darwin" ]; then
  CONFIG_DIR="$HOME/Library/Application Support/ask-cli"
else
  CONFIG_DIR="${{XDG_CONFIG_HOME:-$HOME/.config}}/ask-cli"
fi
CONFIG_FILE="$CONFIG_DIR/config.json"

echo "Installing ASK CLI..."

# Find Python 3.11+
PY=""
for cand in python3 python; do
  if command -v "$cand" >/dev/null 2>&1; then
    if "$cand" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
      PY="$cand"
      break
    fi
  fi
done

if [ -z "$PY" ]; then
  echo "Error: Python 3.11+ is required. Install Python 3.11+ and re-run this command." >&2
  exit 1
fi

mkdir -p "$INSTALL_DIR" "$BIN_DIR" "$CONFIG_DIR"

if [ ! -x "$VENV_DIR/bin/python" ]; then
  "$PY" -m venv "$VENV_DIR"
fi

echo "Step 1/2: Upgrading pip..."
"$VENV_DIR/bin/python" -m pip install --upgrade pip
echo "Step 2/2: Installing ASK CLI..."
"$VENV_DIR/bin/python" -m pip install --upgrade "$REPO_ZIP"

cat > "$BIN_DIR/ask" <<EOF
#!/usr/bin/env sh
exec "$VENV_DIR/bin/ask" "\\$@"
EOF
chmod +x "$BIN_DIR/ask"

if [ ! -f "$CONFIG_FILE" ]; then
  printf '{{\\n  "backend_url": "%s"\\n}}\\n' "$BACKEND_URL" > "$CONFIG_FILE"
fi

case ":$PATH:" in
  *":$BIN_DIR:"*) ;;
  *)
    echo "Note: Add $BIN_DIR to your PATH (for example: export PATH=\\"$BIN_DIR:\\$PATH\\")"
    ;;
esac

echo ""
echo "ASK CLI installed successfully!"
echo "Next steps:"
echo "  1. ask login"
echo '  2. ask "What is recursion?"'
"""
