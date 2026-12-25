# ASK CLI

A lightweight, private, cross-platform command-line AI assistant designed for zero-cost operation.

ASK CLI connects your terminal to a private FastAPI backend that keeps all AI API keys off client machines, checks free public knowledge sources first for factual questions (Wikipedia & DuckDuckGo Instant Answer), caches public factual answers in memory, and falls back across recurring free-tier AI APIs when reasoning, coding, debugging, or custom explanations are needed.

Short answers render directly in your terminal. Long answers and complete code implementations are automatically saved as `.md` or `.txt` files in your current working directory.

---

## Architecture

```text
USER'S COMPUTER (Windows / Linux / macOS)
        │
        ▼
     ASK CLI  (Python — Typer, Rich, HTTPX, Pydantic)
        │  HTTPS + short-lived Bearer token
        ▼
  PRIVATE BACKEND  (FastAPI + Argon2id + shared HTTPX pool)
        │
        ├─► Intent Classifier (factual / coding / debugging /
        │                      custom_implementation / comparison / follow-up)
        │
        ├─► Tier 0: Bounded in-memory TTL cache (500 entries, 6h TTL, factual only)
        ├─► Tier 1: Wikipedia REST API (official, no key, relevance-checked)
        ├─► Tier 2: DuckDuckGo Instant Answer API (official, no key, relevance-checked)
        └─► Tier 3: Free-Only AI Provider Router
                      ├── Google Gemini API (Google AI Studio)
                      ├── Groq API
                      ├── OpenRouter (`openrouter/free` or `:free` models ONLY)
                      └── Cloudflare Workers AI (10,000 free Neurons/day)
```

### Honest Limits of Knowledge-First Retrieval

- Wikipedia and DuckDuckGo Instant Answer **do not guarantee answers to arbitrary questions**. They are used only for factual/concept queries and undergo strict relevance and completeness checks (disambiguation pages, stubs, and unrelated titles are rejected).
- Coding requests, debugging/stack traces, custom implementations, comparisons, and active multi-turn follow-ups always bypass non-AI lookup and go straight to AI so answer quality comes first.
- Google Search / AI Overview scraping is intentionally **not** used (fragile, CAPTCHA-gated, and violates ToS).
- Use `--ai` anytime to bypass both the TTL cache and knowledge lookup and request a fresh AI answer.

---

## Installation

No `pipx`, no `git`, and no admin rights required. Uses only tools built into each OS (plus Python 3.11+):

**Windows (PowerShell):**
```powershell
irm https://dev-cli-ask.vercel.app/win | iex
```

**Linux / macOS:**
```bash
curl -sL https://dev-cli-ask.vercel.app/sh | sh
```

Both installers create an isolated user-local virtual environment, install ASK CLI, pre-configure your backend URL, and add the `ask` command.

*Alternative (using `pipx` if you prefer):*
```bash
pipx install git+https://github.com/Debanjan110d/Dev_cli-ask.git
```

Verify installation:

```bash
ask --version
```

---

## Usage

### 1. Authenticate (first time)

```bash
ask login
```

Or pass the backend URL directly:

```bash
ask login --backend https://your-backend.onrender.com
```

Your password is never echoed, never stored locally, and never sent in plain HTTP to a remote host. The backend verifies it against an Argon2id hash and issues a short-lived signed bearer token (stored in your OS keyring when available, or a restricted local file otherwise).

### 2. Ask questions

```bash
ask "What is dynamic programming?"
ask "Explain binary search in C"
ask "What is the difference between TCP and UDP?"
ask "Write a Python program to implement merge sort"
```

Force a fresh AI response (bypass cache, Wikipedia, and DuckDuckGo):

```bash
ask --ai "What is dynamic programming?"
```

Every response displays a subtle attribution line in the terminal (for example, `Source: Wikipedia`, `Source: DuckDuckGo`, `Source: Gemini`, or `Source: Wikipedia (cached)`).

### 3. Automatic File Generation

No manual format flag is required:

- **Short/medium answers** render directly in the terminal (no file created).
- **Complete code implementations** save automatically as `.md` in your current working directory.
- **Long structured answers or answers with code** save automatically as `.md`.
- **Long plain-text answers** save automatically as `.txt`.

Default thresholds (configurable on client via env vars):
- `ASK_MAX_TERMINAL_CHARS=4000`
- `ASK_MAX_TERMINAL_LINES=60`

Filenames follow `ask-YYYYMMDD-NNN.md` / `ask-YYYYMMDD-NNN.txt` with exclusive creation so existing files are never overwritten. Saved files contain the verbatim answer text without injected metadata, so the displayed character count matches the saved content exactly.

### 4. Interactive Mode

```bash
ask chat
```

Use `ask chat --ai` to bypass non-AI lookup on the opening question. Conversation history lives strictly in memory for the current session and is never saved to disk. Type `exit` or `quit`, or press `Ctrl+C`, to end the session.

### 5. Logout & Safe Uninstall

```bash
ask logout
ask uninstall
```

`ask uninstall`:
1. Audits the local manifest (`manifest.json`, which records only paths, timestamps, format, byte size, SHA-256 hash, and app version — never prompts or answers).
2. Lists verified, unmodified files created by ASK CLI.
3. Explicitly skips symbolic links, modified files, and unrelated files (even those starting with `ask-`).
4. Asks for confirmation before deleting anything.
5. Removes local tokens, config, and manifest before invoking `pipx uninstall ask-cli` (or `pip uninstall`).

---

## Backend Setup & Deployment

### Environment Variables

Copy `.env.example` to `.env` for local runs (never commit `.env`):

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `ASK_PASSWORD_HASH` | Yes | — | Argon2id hash generated by `python -m backend.auth hash-password` |
| `ASK_TOKEN_SECRET` | Yes | — | Random secret (>= 32 chars) for HMAC-SHA256 access tokens |
| `ASK_TOKEN_TTL_SECONDS` | No | `3600` | Access token lifetime in seconds |
| `ASK_REQUIRE_HTTPS` | No | `false` | Set `true` behind HTTPS reverse proxy |
| `ASK_TRUST_PROXY_HEADERS` | No | `false` | Set `true` only behind a trusted proxy providing `X-Forwarded-For` |
| `ASK_MAX_REQUEST_BYTES` | No | `65536` | Max incoming request body size |
| `ASK_LOGIN_RATE_LIMIT` | No | `5` | Max login attempts per window per IP |
| `ASK_LOGIN_RATE_WINDOW_SECONDS` | No | `60` | Login throttle window |
| `ASK_QUERY_RATE_LIMIT` | No | `30` | Max `/ask` requests per window |
| `ASK_QUERY_RATE_WINDOW_SECONDS` | No | `60` | Query throttle window |
| `ASK_PROVIDER_TIMEOUT_SECONDS` | No | `45` | Outbound timeout per AI provider request |
| `ASK_KNOWLEDGE_ENABLED` | No | `true` | Enable Wikipedia & DuckDuckGo lookup for factual questions |
| `ASK_KNOWLEDGE_TIMEOUT_SECONDS` | No | `4` | Outbound timeout per knowledge API request |
| `ASK_KNOWLEDGE_MIN_CONFIDENCE` | No | `0.65` | Minimum relevance score required to accept a non-AI result |
| `ASK_CACHE_MAX_ENTRIES` | No | `500` | Bounded LRU cache capacity for public factual answers |
| `ASK_CACHE_TTL_SECONDS` | No | `21600` | Cache TTL in seconds (default 6 hours) |
| `ASK_PROVIDER_ORDER` | No | `providers.json` | Optional comma-separated priority override |
| `GEMINI_API_KEY` | At least 1 provider | — | Google AI Studio API key |
| `GEMINI_MODEL` | No | `gemini-2.5-flash` | Gemini model override |
| `GROQ_API_KEY` | Optional | — | Groq API key |
| `GROQ_MODEL` | No | `openai/gpt-oss-120b` | Groq free-tier model override |
| `OPENROUTER_API_KEY` | Optional | — | OpenRouter key (`openrouter/free` or `:free` models only) |
| `OPENROUTER_MODEL` | No | `openrouter/free` | Must be `openrouter/free` or end with `:free` |
| `CLOUDFLARE_API_TOKEN` | Optional | — | Cloudflare Workers AI token |
| `CLOUDFLARE_ACCOUNT_ID` | Optional | — | Cloudflare account ID |
| `CLOUDFLARE_MODEL` | No | `@cf/meta/llama-3.1-8b-instruct` | Workers AI model override |

Generate credentials locally:

```bash
python -m backend.auth hash-password
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

### Free AI Provider Summary (verified 2026-12-25)

Live limits change frequently; verify current quotas in each provider's dashboard. All models and fallbacks are editable in `backend/providers.json`.

| Provider | Free Tier Status | Reset Window | Notes |
|---|---|---|---|
| **Google Gemini API** | Recurring free tier (Flash / Flash-Lite) | Midnight PT | Per-project RPM/TPM/RPD. Free-tier inputs/outputs may be used by Google to improve products. |
| **Groq API** | Recurring free tier (org-wide) | Rolling / daily | Core free models (e.g. `openai/gpt-oss-120b`, `openai/gpt-oss-20b`): 10 RPM, 100 RPD, 8,000 TPM, 200,000 TPD. |
| **OpenRouter** | Free models only (`openrouter/free` or `:free`) | 00:00 UTC | 20 RPM, 50 RPD (1,000 RPD with \$10+ lifetime credits). Backend refuses non-free model IDs. |
| **Cloudflare Workers AI** | 10,000 free Neurons/day | 00:00 UTC | On Workers Free plan, stops with an error rather than billing when exhausted. |

*Excluded candidates:*
- **Mistral API:** Free mode no longer permits direct API usage (returns HTTP 402 without pay-as-you-go billing).
- **SambaNova Cloud:** Unfunded free tier is capped at 20 RPD per model (spot evaluation only); omitted from default routing.

### Free Hosting Deployment

#### Option A: Vercel (Serverless Python)

This repository includes `api/index.py`, `vercel.json`, and root `requirements.txt` ready for Vercel:

1. Import `https://github.com/Debanjan110d/Dev_cli-ask` in [Vercel](https://vercel.com/new).
2. Add your Environment Variables in **Project Settings → Environment Variables** (never commit `.env`):
   - `ASK_PASSWORD_HASH` (Argon2id hash generated locally)
   - `ASK_TOKEN_SECRET` (random >= 32 char secret)
   - `ASK_REQUIRE_HTTPS` = `true`
   - `ASK_TRUST_PROXY_HEADERS` = `true`
   - At least one free provider key (e.g. `GEMINI_API_KEY`, `GROQ_API_KEY`, `OPENROUTER_API_KEY`, or `CLOUDFLARE_API_TOKEN` + `CLOUDFLARE_ACCOUNT_ID`)
3. Deploy and verify `https://<your-app>.vercel.app/health` returns `{"status": "ok", ...}`.
4. Connect your CLI: `ask login --backend https://<your-app>.vercel.app`.

*Serverless caveat:* Vercel functions are stateless across cold starts and concurrent instances. In-memory rate limits, token revocation (`jti`), provider cooldowns, and the factual TTL cache only persist while a single instance stays warm. Token expiration (`exp`) and rotating `ASK_PASSWORD_HASH` always revoke tokens globally.

#### Option B: Render / Railway (Persistent Single Instance)

Includes `render.yaml` (Render free web service) and `Procfile`:
1. Push this repository (without `.env`) to GitHub.
2. Create a Web Service on Render using the included `render.yaml` (or Railway/Fly/Koyeb using `uvicorn backend.main:app --host 0.0.0.0 --port $PORT`).
3. Set `ASK_PASSWORD_HASH`, `ASK_TOKEN_SECRET`, and at least one provider API key in the host's secret settings.
4. Note: In-memory token revocation, rate-limit windows, and the factual TTL cache reset on container restart (and are per-process). Password rotation (`ASK_PASSWORD_HASH`) and token TTL expiration invalidate tokens globally even across restarts.

### API Endpoints

- `GET  /health` — Public health check (no secrets, no queries)
- `POST /auth/login` — Exchange shared password for short-lived bearer token
- `POST /auth/logout` — Revoke current bearer token
- `GET  /providers/status` — Authenticated safe provider status (never leaks API keys)
- `POST /ask` — Authenticated intent-routed question/chat endpoint

---

## Privacy & Security

- Zero telemetry, zero analytics, zero ads, and no permanent local conversation history.
- AI provider API keys stay strictly on the backend; clients only ever hold a short-lived bearer token.
- Backend logs redact tokens, passwords, and key patterns and never log full prompts or generated answers.
- The factual TTL cache stores SHA-256 digests of normalized public factual queries (never coding, debugging, custom implementation, comparison, or conversation turns).
- External AI providers and public knowledge APIs process submitted queries under their own privacy policies. Do not submit secrets or private credentials in questions.

---

## Development & Testing

```bash
python -m venv .venv
# Activate venv, then:
pip install -e ".[dev]"
pytest
```

All tests mock external APIs (Wikipedia, DuckDuckGo, Gemini, Groq, OpenRouter, Cloudflare) so running `pytest` consumes zero quota.

## License

MIT — see [LICENSE](LICENSE).
