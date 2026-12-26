# Changelog

All notable changes to **ASK CLI** are documented in this file.

This project follows [Semantic Versioning](https://semver.org/).

## [2.0.0] — 2026-12-26

ASK CLI v2 preserves every working v1 feature while upgrading installation security, distribution, intent routing, file-saving controls, diagnostics, and local developer utilities.

### Added
- **SHA-256-verified pure-client artifact distribution:**
  - Backend endpoints `GET /artifact/ask-cli.zip` and `GET /artifact/ask-cli.sha256` serving only the pure-stdlib `ask_cli/` package (~26.7 KB compressed, 0 external packages).
  - Reproducible release builder (`scripts/build_release.py`) generating `dist/ask-cli-2.0.0.zip`, `dist/ask-cli-2.0.0.zip.sha256`, and `dist/release-manifest.json`.
- **Upgraded `/win` and `/sh` installers:**
  - Detect existing installed version and skip redundant reinstalls.
  - Download the pure-client artifact (~26.7 KB) instead of cloning/downloading the entire repo.
  - Verify SHA-256 checksum before installing and roll back cleanly on failure.
  - Preserve existing `config.json`, `credentials.json`, and `manifest.json` during upgrades.
- **Explicit update & version commands:**
  - `ask version`
  - `ask update` (explicit only — never checks automatically on startup; verifies SHA-256, checks for path traversal, and rolls back automatically on failure).
- **File-saving controls & clearer notification:**
  - `ask --save "question"` forces saving even short answers.
  - `ask --no-save "question"` disables automatic saving for that request.
  - Supported on `ask chat` as well (`ask chat --save` / `ask chat --no-save`).
  - Notification now displays full saved path (`Saved to: <full_path>`), `Format`, and `Size: X,XXX characters`.
- **Native offline developer utilities (pure stdlib, no API calls, no `eval()`):**
  - `ask calc "25 * 40"` (safe AST arithmetic evaluator)
  - `ask uuid`
  - `ask hash "hello" [--algo sha256|sha512|sha1|md5|blake2b]`
  - `ask encode "hello" [--codec base64|url|hex]`
  - `ask decode "aGVsbG8=" [--codec base64|url|hex]`
- **Diagnostics & transparency commands:**
  - `ask status` (version, Python, OS, config, auth status, backend health — never prints tokens/keys)
  - `ask providers` (configured/ready providers and free-only status)
  - `ask usage` + backend `GET /usage` (honestly distinguishes known cache stats, estimated session requests, and unknown live provider quotas)
- **Expanded v2 intent classification:**
  - Added `conceptual_explanation`, `current_information`, and `calculation_utility` intents.
- **Cache key versioning & invalidation:**
  - Cache keys now include `routing_version` (`v2`) and `language`.
  - Added safe `AnswerTTLCache.invalidate(question)`.
- **Safe modified-file handling in `ask uninstall`:**
  - Modified files are skipped by default with an explicit separate confirmation prompt.

### Changed
- **Stricter fallback rules in provider router:** Stops immediately (no blind fallback) on `BAD_REQUEST` (HTTP 400) and `AUTH_ERROR` (HTTP 503 `provider_auth_error`).
- **Default Gemini model:** Uses `gemini-3.5-flash-lite` with `gemini-flash-lite-latest` fallback (reflecting Google AI Studio availability for new keys).

### Fixed
- Prevented `_CONCEPT_LEAD_RE` from overriding standalone conversational follow-ups such as `"Explain more about that"`.
- Prevented single-word queries (e.g. `"python"`) from falsely matching unrelated multi-word Wikipedia proper nouns (e.g. `"Monty Python"`).
- Fixed Windows PowerShell 5.1 UTF-8 BOM in `config.json` and self-uninstall file-lock/PATH cleanup.

### Preserved from v1
- Pure Python standard-library CLI (`ask_cli/`, 0 pip dependencies, ~22 ms in-process import).
- Knowledge-first routing (Wikipedia REST API + DuckDuckGo Instant Answer API) with confidence checks and 500-entry / 6-hour factual TTL cache.
- Automatic `.md`/`.txt` saving in `Path.cwd()` with exclusive collision-safe `"xb"` creation and metadata-only manifest.
- Argon2id password verification, HMAC-SHA256 revocable bearer tokens bound to password version, HTTPS enforcement, rate limiting, and secret redaction.
- Free-only enforcement across Gemini, Groq, OpenRouter (`openrouter/free` / `:free` only), and Cloudflare Workers AI.

## [1.0.0] — 2026-12-25

- Initial public release of ASK CLI with zero-dependency stdlib client, FastAPI backend on Vercel, Argon2id auth, knowledge-first routing, automatic `.md`/`.txt` file saving, interactive `ask chat`, and manifest-verified `ask uninstall`.
