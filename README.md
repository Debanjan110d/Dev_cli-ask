# ASK CLI v2

A lightweight, private, cross-platform AI-powered command-line assistant built for speed, simplicity, and zero-cost operation.

- **Zero-dependency client:** `ask_cli/` uses **only the Python standard library** (**~26.7 KB** compressed release zip, **0 pip packages**, no `venv`, no `git`, no `pipx`, no admin rights).
- **Private hosted backend:** FastAPI deployed on Vercel keeps all AI API keys off client machines and verifies logins with Argon2id.
- **Knowledge-first routing:** Checks official **Wikipedia** and **DuckDuckGo Instant Answer** APIs + a bounded 500-entry / 6-hour factual TTL cache before calling free-tier AI models.
- **Automatic `.md` / `.txt` saving:** Short answers stay in your terminal; long answers and complete code implementations auto-save cleanly in your current working directory (with `--save` / `--no-save` overrides).
- **Built-in offline utilities & diagnostics:** `calc`, `uuid`, `hash`, `encode`, `decode`, `status`, `providers`, `usage`, `version`, and SHA-256-verified `update`.

See [CHANGELOG.md](CHANGELOG.md) for the full list of v1 → v2 changes.

---

## Architecture

```text
USER'S COMPUTER (Windows / Linux / macOS)
        │
        ▼
     ASK CLI v2  (pure Python stdlib, ~26.7 KB zip, 0 external deps)
        │  HTTPS + short-lived Bearer token
        ▼
  PRIVATE BACKEND  (FastAPI on Vercel + Argon2id + shared HTTPX pool)
        │
        ├─► Intent Classifier (9 intents: factual, conceptual_explanation,
        │                      coding, debugging, custom_implementation,
        │                      comparison, conversational_followup,
        │                      current_information, calculation_utility)
        │
        ├─► Tier 0: Bounded in-memory TTL cache (500 entries, 6h TTL, factual only,
        │           keyed by SHA-256 of routing_version | language | normalized query)
        ├─► Tier 1: Wikipedia REST API (+ narrow search fallback, relevance-checked)
        ├─► Tier 2: DuckDuckGo Instant Answer API (relevance-checked)
        └─► Tier 3: Free-Only AI Provider Router
                      ├── Google Gemini API (`gemini-3.5-flash-lite` default)
                      ├── Groq API
                      ├── OpenRouter (`openrouter/free` or `:free` models ONLY)
                      └── Cloudflare Workers AI (10,000 free Neurons/day)
```

---

## Installation

No `pip`, no `venv`, no `git`, no `pipx`, and no admin rights required (only Python 3.11+):

**Windows (PowerShell):**
```powershell
irm https://dev-cli-ask.vercel.app/win | iex
```

**Linux / macOS:**
```bash
curl -sL https://dev-cli-ask.vercel.app/sh | sh
```

What the installer does:
1. Checks whether the target version is already installed (skips unnecessary reinstalls).
2. Verifies Python 3.11+.
3. Downloads the pure-client artifact (`/artifact/ask-cli.zip`, ~26.7 KB) and `/artifact/ask-cli.sha256`.
4. **Verifies SHA-256 checksum** before modifying any installed files (with automatic rollback on failure).
5. Extracts only `ask_cli/`, preserves existing `config.json` / `credentials.json` / `manifest.json`, and configures the launcher and user `PATH`.

---

## Command Reference

### Core Q&A & Chat
| Command | Purpose |
|---|---|
| `ask "Your question"` | Answer via knowledge-first routing (auto-saves long/code answers) |
| `ask --ai "Your question"` | Bypass cache, Wikipedia, and DuckDuckGo; call AI directly |
| `ask --save "Your question"` | Force saving answer to a file regardless of length |
| `ask --no-save "Your question"` | Keep answer in terminal (disable automatic saving) |
| `ask chat [--ai] [--save\|--no-save]` | Temporary in-memory conversation session (`exit`, `quit`, or `Ctrl+C`) |

### Local Developer Utilities (100% offline, 0 API calls)
| Command | Purpose |
|---|---|
| `ask calc "25 * 40"` | Safe AST arithmetic evaluator (never uses `eval()`) |
| `ask uuid` | Generate a random UUID4 |
| `ask hash "hello" [--algo sha256]` | Hash text (`sha256`, `sha512`, `sha1`, `md5`, `blake2b`) |
| `ask encode "hello" [--codec base64]` | Encode text (`base64`, `url`, `hex`) |
| `ask decode "aGVsbG8=" [--codec base64]` | Decode text (`base64`, `url`, `hex`) |

### Diagnostics, Auth, Update & Uninstall
| Command | Purpose |
|---|---|
| `ask login [--backend URL]` | Authenticate securely (hidden password prompt, defaults to configured backend) |
| `ask logout` | Revoke session token on backend and clear local token |
| `ask status` | Show CLI version, Python, OS, config, auth state, and backend reachability |
| `ask providers` | Show configured AI providers and free-only status (never shows keys) |
| `ask usage` | Show known cache stats, estimated session counts, and unknown live provider quotas |
| `ask version` | Print installed version (`ASK CLI v2.0.0`) |
| `ask update` | Explicitly check GitHub Releases and install a SHA-256-verified update (preserves config/session) |
| `ask uninstall` | Preview & safely remove verified generated files, local state, installed files, and user `PATH` entry |

---

## Automatic File Saving

- **Default:** Short/medium answers print directly in the terminal. Long answers (`> 4,000` chars or `> 60` terminal lines) and complete code implementations auto-save to `Path.cwd()` as `ask-YYYYMMDD-NNN.md` or `.txt` using exclusive `"xb"` creation (never overwrites existing files).
- **Notification:**
  ```text
  Answer generated successfully.

  Saved to: D:\projects\my-app\ask-20261226-001.md
  Format: Markdown
  Size: 5,240 characters
  Source: Gemini
  ```
- **Failure fallback:** If saving fails (e.g., permission denied or disk full), ASK prints a warning and displays the complete answer in the terminal so nothing is lost.
- **Format choice:** `.md` for code, technical explanations, tables, and structured content; `.txt` for plain long prose.
- **Overrides:** Client env vars `ASK_MAX_TERMINAL_CHARS` and `ASK_MAX_TERMINAL_LINES`, or per-command `--save` / `--no-save`.

---

## Backend Configuration & Free Providers

Deploy the FastAPI backend to Vercel directly using `[tool.vercel] entrypoint = "backend.main:app"` in `pyproject.toml`. See [.env.example](.env.example) for all environment variables.

| Provider | Free Tier Notes | Reset Window |
|---|---|---|
| **Google Gemini API** | `gemini-3.5-flash-lite` (fallback: `gemini-flash-lite-latest`). Free tier evaluated per project (RPM/TPM/RPD). | Midnight PT |
| **Groq API** | Core free models (e.g. `openai/gpt-oss-120b`): 10 RPM, 100 RPD, 8,000 TPM, 200,000 TPD (check Console). | Rolling / daily |
| **OpenRouter** | Strictly `openrouter/free` or `:free` models only (non-free IDs rejected). 20 RPM, 50 RPD (1,000 RPD with \$10+ lifetime credits). | 00:00 UTC |
| **Cloudflare Workers AI** | 10,000 free Neurons/day; stops with an error on Workers Free plan rather than billing. | 00:00 UTC |

*Strict free-only & fallback rules:*
- Never silently switches to paid models or enables billing.
- Falls back on rate limits, quota exhaustion, timeouts, and transient outages.
- Stops immediately (does **not** blindly fall back) on `BAD_REQUEST` (HTTP 400) and `AUTH_ERROR` (HTTP 503).
- `ask usage` never fabricates remaining quotas when providers don't expose live quota endpoints.

### API Endpoints
- `GET  /` — Service info
- `GET  /health` — Public health check (no secrets)
- `GET  /win` & `GET /sh` — Short cross-platform SHA-256-verifying installers
- `GET  /artifact/ask-cli.zip` & `GET /artifact/ask-cli.sha256` — Pure-client release artifact & checksum
- `POST /auth/login` — Exchange shared password for signed short-lived bearer token
- `POST /auth/logout` — Revoke current bearer token
- `GET  /providers/status` — Authenticated safe provider status
- `GET  /usage` — Authenticated honest quota visibility & cache stats
- `POST /ask` — Authenticated intent-routed question/chat endpoint

---

## Privacy, Security & Limitations

- No telemetry, no analytics, no ads, and no permanent local conversation history.
- API keys remain strictly on the backend; clients store only a short-lived signed bearer token (Argon2id password verification, HMAC-SHA256 tokens bound to password version, HTTPS enforced for remote hosts).
- Manifest tracks only file path, creation timestamp, format, byte size, SHA-256 hash, and app version — never prompts or answers.
- `ask uninstall` skips symlinks and unrelated files (even `ask-*`), skips modified files by default (explicit confirmation required), and cleans local state before deleting the installation.
- **Honest limitations:** Wikipedia and DuckDuckGo do not guarantee answers to arbitrary questions. In-memory rate limits, token revocation, cooldowns, and the factual TTL cache reset on backend cold starts. External AI providers and knowledge APIs process submitted queries under their own privacy policies; ASK cannot delete OS records, network logs, or third-party provider logs.

---

## Building a Versioned Release & Running Tests

```bash
# Run all automated tests (mocked — consumes zero API quota)
pytest

# Build reproducible client release artifacts + SHA-256 checksum
python scripts/build_release.py
```

Artifacts written to `dist/`:
- `ask-cli-2.0.0.zip`
- `ask-cli-2.0.0.zip.sha256`
- `release-manifest.json`

## License

MIT — see [LICENSE](LICENSE).
