# Cybertob — Architecture Walkthrough

This document explains what every file does and, more importantly, *how
they connect*. Reading it top to bottom should give you a mental map of
the whole backend without having to hold 20 files in your head at once.

The single most important rule in this codebase, mentioned throughout:
**only `ai_engine.py` is allowed to know which AI model is running.**
Everything else — routes, Brain, memory — works the same regardless of
whether the AI is a pile of if/else rules or a real local LLM. Keep this
rule in mind as you read; it's why the files are organized the way they
are.

---

## The big picture — how a chat message travels through the system

This is the most useful thing to understand first. When a user sends a
chat message, here's the exact path it takes:

```
1. Browser (frontend/index.html)
        ↓  POST /chat with {"message": "..."} and a Bearer token
2. backend/main.py
        ↓  routes the request to...
3. backend/routes/chat.py
        ↓  checks: is there a token? is it valid? is this user under
        ↓  their rate limit? is the message under 4000 characters?
        ↓  if all pass, hands off to...
4. backend/core/brain.py
        ↓  screens for prompt injection first, then tries in order:
        ↓  memory extraction → tools (time/date/calculator) →
        ↓  memory lookup → the AI engine → a fallback message
5. backend/core/ai_engine.py   (only reached if nothing above matched)
        ↓  AI mode comes from .env: currently `ollama` with qwen2.5:7b
        ↓  (native tool calling, streamed); `offline_rules` exists as a
        ↓  deterministic fallback used by the test suite
6. Response flows back up through brain → chat.py → the browser (SSE
   streaming for /chat/stream)
```

Every message is also saved to the `conversations` table (via
`core/memory.py`) both on the way in and the way out, so there's always a
full transcript — this is what `core/ai_engine.py` feeds back to Ollama
as conversation context on each new turn. In production the request
first passes through `core/request_queue.py`, which processes AI
requests one at a time (SSE status updates keep the UI informed about
queue position).

---

## `backend/main.py` — the entry point

This is the file that actually starts the app. Its jobs:
- Creates the FastAPI application object
- Registers CORS rules (which frontend domains are allowed to call this API)
- Registers the global exception handler (the safety net that stops raw
  error details from ever reaching a user)
- Calls `init_db()` once on startup so all database tables exist
- Registers the route modules (`chat`, `auth`, `enrollment`, `upload`,
  `legal`) so their endpoints actually become reachable URLs
- Mounts `frontend/` at `/static` so CSS/JS/fonts load, and serves the
  frontend itself at `/` with CSP nonce injection
- Registers security middleware (body-size cap, CORS, security headers)
- Defines `/health`, `/robots.txt`, `/.well-known/security.txt`,
  `/privacy` and `/terms`; `/v1/models` lives in routes/chat.py
- Adds `X-Robots-Tag: noindex` while `PRIVATE_BETA_NOINDEX=true`
- Serves the root CSP with a per-request nonce and no `'unsafe-inline'`

If you run `uvicorn backend.main:app`, this is the file being pointed at.

---

## `backend/core/` — the brain and its supporting organs

### `config.py`
Every setting Cybertob needs (secret key, token expiry times, password
rules, upload limits, allowed CORS origins, AI mode) lives here and reads
from your `.env` file. Nothing else in the codebase reads an environment
variable directly — they all go through this file. Change a setting once,
here, and it's consistent everywhere.

### `db.py`
Owns the SQLite connection and defines every table's schema:
`users`, `memory`, `conversations`, `conversation_threads`, `login_attempts`,
`uploads`, `file_contents`, `message_usage`, `search_cache`,
`knowledge_base`, `verification_results`, `invite_codes`, plus the security
tables (`refresh_tokens`, `api_keys`, `audit_log`, `audit_retention_state`).
`init_db()` runs once at startup and creates any table that doesn't exist
yet, including small in-place migrations — this is why you never have to
manually set up the database. Slice 2 added
`conversations.conversation_id` plus the `conversation_threads` table; a
one-time backfill moves every pre-existing flat message into one legacy
thread per username, and never creates a second one on a later restart.
Slice 3 added `conversations.meta_json` (the answer's sources, verification
and follow-ups); Slice 4 added `users.role`. Those two columns are added by
`core/schema_extensions.py`, which runs at the end of `init_db()` and also
promotes the oldest existing account to administrator exactly once.
`login_attempts` is keyed by `(username, ip)` so one attacker cannot lock
an account for everyone; `users.last_totp_counter` remembers the newest
accepted TOTP step; `invite_codes` stores only an HMAC of each one-time
code; `api_keys` stores only a keyed HMAC of each personal key plus a safe
display prefix; `message_usage` stores one `(UTC date, username) -> count` row for
the daily chat quota. `audit_retention_state` holds one row: the id/hash
of the last audit entry pruned by retention, so the remaining hash chain
still verifies.

### `auth.py`
Creates and verifies JWT tokens. Three kinds exist: **access tokens**
(short-lived, sent with every request), **refresh tokens** (long-lived,
used only to get a new access token without re-entering a password), and
**enrollment tokens** (10 minutes, only accepted by the two 2FA setup
endpoints). Each token is tagged with its type so one can't be used in
place of another. The route layer delivers the refresh token in an
`HttpOnly` cookie, so page JavaScript never sees it.

### `enrollment.py`
Creates and verifies the short-lived `type: "enroll"` JWT that `/login`
hands to an account without TOTP. `verify_token()` only accepts
`type: "access"`, so an enrollment token is useless on `/chat`,
`/account/*` and every other protected route. A real session is issued
only after `/login/enroll/verify` proves a valid authenticator code.

### `quotas.py`
Daily chat quotas for the single-GPU deployment. Counts live in
`message_usage`; `reserve_message()` claims a slot inside
`BEGIN IMMEDIATE`, so concurrent requests cannot both take the last one.
`release_message()` refunds a slot when the queue rejects the request.
Limits are `USER_DAILY_MESSAGE_LIMIT` (40) and
`GLOBAL_DAILY_MESSAGE_LIMIT` (300) per UTC day; `0` disables a limit.
`get_message_usage()` is the read-only snapshot behind
`/account/usage`.

### `retention.py`
Bounded cleanup for data that is not tied to one account: raw search
cache (`SEARCH_CACHE_HOURS`), shared synthesized answers
(`KNOWLEDGE_BASE_RETENTION_DAYS`), verification records
(`VERIFICATION_RETENTION_DAYS`), old daily usage counters
(`MESSAGE_USAGE_RETENTION_DAYS`), the operational
`backend/data/watchdog.log` (trimmed to 1 MB / the newest 2,000 lines)
and the application/watchdog log files as a shared `LOG_TOTAL_MAX_MB`
budget (old rotations deleted first, then the oldest bytes trimmed).
The daily `scripts/cleanup_tokens.py` task calls
`run_retention_cleanup()`; a setting of `0` disables that individual
prune. The watchdog log is plain operational text, never chat content.

### `users.py`
The user account logic: `create_user()` (validates the username/password,
checks for breaches, hashes the password, inserts the row),
`verify_user()` (checks a login attempt against the stored hash), and
`delete_user()` (the GDPR erasure function — wipes a user from every
table, not just `users`, removes uploads from disk and Chroma, deletes
daily usage rows and personal API keys, and clears the invite
`used_by`/`note` link).
Slice 4 added roles: `get_user_role()`, `set_user_role()`, `count_admins()`
and `list_accounts()`. The role is a database column, never a token claim,
so a demotion applies on the very next request. The first account on a
fresh database becomes the administrator atomically; later signups stay
ordinary users.

### `schema_extensions.py`
Small idempotent migrations applied after the base tables in `init_db()`.
Currently adds `users.role` and `conversations.meta_json` on older
databases and promotes the oldest account to admin if no admin exists.

### `sources.py`
Slice 3 provenance. `record_tool_source()` is called by the central tool
executor (and the offline-rule branches) and records what a tool actually
consulted: the search query and its URLs, the filename, the weather place,
or the verification verdict. Raw model output is never parsed for links.
`build_answer_meta()` turns that into the JSON stored on the assistant
row, and `suggest_followups()` builds up to three deterministic next
questions without spending another model call.

### `security_utils.py`
Shared safety checks used across the app:
- `validate_password()` / `validate_username()` — format rules
- `is_password_breached()` — the Have I Been Pwned check (k-anonymity, so
  the real password never leaves the server)
- `screen_for_injection()` — the first-layer prompt injection detector
  Brain runs before touching a message

### `lockout.py`
Tracks failed login attempts per `(username, IP)` and locks only that
source temporarily after too many in a row. A second, much higher
account-wide ceiling catches a distributed attack without letting one
attacker lock the real owner out. Independent of the per-IP rate limiting
in `routes/auth.py`.

### `invites.py`
One-time beta invite codes. Only a keyed HMAC (domain-separated from
backup codes) is stored, never the plaintext; a code can be consumed once,
expires, is revocable, and is released if account creation fails. The
owner manages codes with `scripts/create_invite.py` or, as an
administrator, from the in-app console (`revoke_invite_by_id()` revokes by
the short hash prefix the list displays, so the plaintext is never needed).

### `api_keys.py`
Personal API keys for scripts and business tools. `create_api_key()`
returns the plaintext once and stores only a keyed HMAC-SHA256 (purpose
`api-keys`), a 12-character display prefix, a label and dates. The active
count and insert share one `BEGIN IMMEDIATE` transaction, so the
per-account cap cannot be exceeded by a race. `authenticate_api_key()`
joins `users` (a key cannot outlive its account), returns the username,
and refreshes `last_used_at` at most once a minute to avoid a write on
every turn. Revocation is a flag checked on every request. Chat routes opt
in to keys; account and admin routes never do.

### `geocoding.py`
Resolves a city or country name to coordinates using the bundled GeoNames
dataset (`backend/data/geo/cities.json.gz`). No network call, so a weather
question never sends the place name to a third party. Common exonyms such
as "New York" and "Munich" are mapped to their GeoNames spelling. A short
supplement covers well-known Cyprus towns below the dataset's 15,000
population threshold (Paralimni, Ayia Napa, Polis, Peyia, Pissouri,
Latchi).

### `weather_intent.py`
Parses a whole weather question into `(place, when)` without a model
round-trip. `when` is `now`, `today`, `tomorrow`, `day_after_tomorrow`,
`weekend` or a weekday name. Both request shapes are understood:
"what's the weather in Nicosia tomorrow" and "Nicosia weather". The
place-first form is only accepted when the candidate resolves locally, so
"Write a paragraph about weather" still reaches the model. Every pattern
is anchored on the whole message; an essay that mentions weather is never
hijacked.

### `rate_limiter.py`
A simple per-user (not per-IP) limiter used only on `/chat`. Keeps a
rolling 60-second window of timestamps per user in memory.

### `memory.py`
The persistence layer for two different kinds of memory:
- **Structured facts** (`remember()`, `recall()`, `get_all_memory()`,
  `list_memory_items()`, `delete_memory_item()`) — e.g. "name = Alex".
  A repeated identical value is not stored twice.
- **Conversation history** (`save_message()`, `get_recent_history()`,
  `replace_assistant_message()`) — the raw back-and-forth transcript,
  used to give the AI engine context. History reads can be scoped to one
  thread and stopped `before_id`, so the current user turn is not sent to
  the model twice. Regeneration replaces the stored assistant row in
  place instead of appending a second answer, and the memory-write guard
  (`memory_write_policy`) stops a regenerated turn from re-learning a fact.
  `save_message()` and `replace_assistant_message()` also accept the
  assistant `meta` dict and serialise it to `conversations.meta_json`, so
  the sources and follow-ups survive reopening the thread.

### `conversations.py`
Owner-scoped thread metadata and the richer message records used by the
UI and the GDPR export: create/list/rename/delete threads, literal
substring search across titles and messages, message lookup, and the
"latest exchange only" check behind Regenerate. Every query includes
`username`; a numeric thread or message ID is never treated as proof of
ownership. Message dicts include the parsed `meta_json` (sources,
verification, follow-ups). `get_latest_answer_meta()` supplies the same
receipts to the non-streaming `/chat` reply. Deleting a thread removes the
vector-memory copies first, so a failure leaves the SQL thread in place to
retry rather than reporting a cleanup that did not happen.

### `memory_rules.py`
Pattern-matches a message against a small set of regexes ("my name is...",
"I like... color", etc.) to decide if it contains a fact worth
remembering. Includes negation filtering so "I am not ready" isn't
mistaken for a name.

### `brain.py`
The orchestrator — this is the file that decides what happens to a
message, in order: save it to history → screen for injection → try
memory extraction → try tools → try memory lookup → try the AI engine →
fall back to a generic reply. Nothing talks to the AI engine except this
file.

### `ai_engine.py`
The only file that knows which AI is actually running. Reads `AI_MODE`
from config and dispatches accordingly. `offline_rules` is a
deterministic rule-matching fallback (no Ollama needed) used by the
test suite. Generation options come from config
(`OLLAMA_TEMPERATURE`, `OLLAMA_REPEAT_PENALTY`, `OLLAMA_MAX_TOKENS`,
`OLLAMA_NUM_CTX`); the system prompt comes from
`backend/prompts/system.md` through `core/prompts.py`. There are no
hardcoded chat templates or special tokens — Ollama applies the
configured model's own template. `EXTRACT_THEN_ANSWER` adds an optional
evidence-extraction step before the answer.

When a message names an uploaded file, `_file_grounding()` appends the
matching file passages (bounded by `FILE_MAX_CHUNKS`, chosen with
`core/retrieval.select_relevant_chunks`) as a system message. The
`read_file` tool is still offered, but a small model that skips it can no
longer invent file contents; the receipt is recorded as file-sourced.

### `prompts.py`
Loads the editable system prompt (`SYSTEM_PROMPT_PATH`, default
`backend/prompts/system.md`) on each engine construction. A missing or
empty file raises instead of silently falling back to a second
hardcoded prompt, so the configured file is genuinely the one used.

### `retrieval.py`
Deterministic, model-neutral helpers: `chunk_text()` splits long
documents on paragraph/sentence/word boundaries with overlap,
`select_relevant_chunks()` ranks chunks by the question's terms,
`trim_search_results()` keeps only the configured number of short
passages, `select_relevant_facts()` keeps a few relevant stored facts,
and `grounded_prompt()` puts the question after the evidence. Budgets
come from config (`SEARCH_RESULT_COUNT`, `SEARCH_PASSAGE_CHARS`,
`FILE_CHUNK_SIZE`, `FILE_CHUNK_OVERLAP`, `FILE_MAX_CHUNKS`,
`MEMORY_FACT_LIMIT`).

### `feedback.py`
Opt-in answer feedback (`message_feedback`): one row per assistant
message and user, rating ±1, optional note and consent. Every query is
owner-scoped. `save_feedback()` refuses non-consenting or invalid
ratings; `list_feedback()` is used by the thread view and the GDPR
export; `delete_feedback_for_conversation()`/`delete_feedback_for_user()`
keep deletion complete. Feedback is never training data.

### `models.py`
Installed-model discovery for the optional model picker. It asks the
local Ollama `/api/tags`, returns only locally installed names, and
falls back to the configured default when the picker is disabled or
Ollama is unreachable. `model_is_allowed()` is the server-side gate for
the optional `model` field on `/chat`.

### `error_handler.py`
`safe_run()` wraps risky function calls (like the AI engine) so a crash
gets logged in full detail server-side but never leaks its message to the
user — Brain just treats a failure as "move on to the fallback."

### `logger.py`
A drop-in `log()` function that writes to both the console and a rotating
file (`config.LOG_FILE`, default `backend/data/cybertob.log`, capped at
5MB × 3 backups) instead of just `print()`-ing into a terminal that
eventually closes. The test suite sets `LOG_FILE` to a throwaway path, so
test runs never append to the live log. Every line goes through a
redaction filter (IPs, emails, tokens, passwords, card numbers), and
`text_fingerprint()` gives callers a way to log *that* a private
search/location/claim failed without logging its text.

### `response.py`
A small helper, `format_response()`, that builds the standard
`{user_id, message, response}` reply shape. Worth knowing: `routes/chat.py`
currently builds this dict inline rather than calling this helper — not
wrong, just a minor inconsistency you could clean up by having `chat.py`
call `format_response()` instead of duplicating the shape.

---

## `backend/routes/` — the actual URLs

### `auth.py`
Defines `/signup`, `/login`, `/refresh`, `/logout`, `/account/export`, and
`/account/delete`. This is also where the per-IP rate limiter
(`slowapi`) is defined and where account lockout gets checked before a
password is even verified. Login and refresh set the refresh token as an
`HttpOnly`, `SameSite=Strict` cookie; `/login`, `/refresh` and `/logout`
also enforce an Origin/`Sec-Fetch-Site` guard as CSRF defence in depth.
When `REQUIRE_2FA` is on and the password is correct but the account has
no TOTP yet, `/login` returns `202` with a 10-minute enrollment token
instead of a session. The export includes conversations, memory, vector
memory, upload metadata, security events, daily usage and 2FA status;
deletion requires a fresh 2FA code when 2FA is on.
`GET/PUT /account/preferences` carries the two per-account switches: the
shared-answer-cache opt-out and `onboarding_seen` (the one-time welcome
guide). Both update fields are optional and an empty update is a `400`.

### `enrollment.py`
Defines the only two routes that accept an enrollment token:
`POST /login/enroll/start` (creates a pending TOTP secret and returns the
QR code) and `POST /login/enroll/verify` (checks the 6-digit code,
enables TOTP, returns 10 backup codes, and starts the first real
session). The verified code's time-step is claimed, so it cannot be
replayed at `/login`.

### `chat.py`
Defines `/chat` and `/chat/stream`. Handles token extraction/verification,
the per-user rate limit, the pending-request cap
(`MAX_PENDING_REQUESTS_PER_USER`), the daily message quota, and the
message length cap, then hands off to `core/brain.py`. Both endpoints
accept an optional `conversation_id` and a `regenerate_from_message_id`;
ownership is checked before a quota slot is claimed. The stream ends with
a `done` event carrying the conversation and message IDs plus the answer's
sources, verification and follow-ups, so the page can show receipts and
offer Regenerate without a second round-trip. The non-streaming reply
includes the same fields, read back from the stored assistant row. The
same router serves the thread list (`GET/POST /chat/conversations`,
`POST /chat/conversations/{id}/rename`, `DELETE /chat/conversations/{id}`,
`GET /chat/conversations/{id}/messages`), editing the newest user turn
(`PATCH /chat/conversations/{id}/messages/{message_id}`), answer feedback
(`GET /chat/conversations/{id}/feedback`, `PUT`/`DELETE
/chat/messages/{id}/feedback`), the local model list (`GET /chat/models`),
the memory viewer (`GET /account/memory`, `DELETE /account/memory/{id}`),
today's counters (`GET /account/usage`) and the legacy flat history
(`GET /chat/history`). Feedback requires explicit consent, is
owner-scoped, and is cleared when its answer is regenerated.

### `upload.py`
Defines `/upload`, `/uploads`, `/uploads/{id}` (GET and DELETE). Every
endpoint re-checks that the requesting user actually owns the file being
accessed — this is what stops one user from reading another's uploads.

### `legal.py`
Defines the public `/privacy` and `/terms` pages. The text lives in
`PRIVACY_POLICY.md` and `TERMS_OF_SERVICE.md` at the repository root and is
rendered with the pinned `markdown` package, so there is one source of
truth for the browser, a lawyer and a diff. Both pages are public,
cacheable, and contain no session data.

### `admin.py`
Slice 4's administrator console API. `/admin/overview`, `/admin/activity`,
`/admin/users`, `POST /admin/users/{username}/role`,
`DELETE /admin/users/{username}/sessions`, invite create/list/revoke,
`GET/DELETE /admin/knowledge` and `/admin/audit`. `/admin/activity` returns
today's messages against the global limit, queue depth, searches and one
row per account (usage, sessions, files, active keys, last login) without
message text or secrets. Every route calls
`_require_admin()`, which re-reads `users.role` from the database on each
request. A non-admin gets `403`; the last administrator cannot be demoted.
Responses are `no-store`, and none of them returns password hashes, TOTP
secrets, backup codes or API-key hashes. An invite's plaintext is returned
exactly once.

### `knowledge.py`
`GET /knowledge/search` for every signed-in user. It returns only
knowledge-base rows marked `verified` at or above
`VERIFICATION_MIN_CONFIDENCE`; unverified or low-confidence rows never
leave the server through this route. Admins see and delete all rows via
`routes/admin.py`.

---

## `backend/tools/basic_tools.py`

Deterministic helpers Brain can call before ever involving the AI:
`get_time()`, `get_date()`, and `calculator()`. The calculator parses
expressions into a syntax tree rather than using `eval()`, so it can't be
tricked into running arbitrary code.

## `backend/tools/weather_tool.py`

Resolves the place locally with `core/geocoding.py`, rounds the coordinates
to two decimals, and sends only those to Open-Meteo's free forecast API.
The old remote geocoder is opt-in (`WEATHER_REMOTE_GEOCODING=true`) and
off by default. Unknown places fail gracefully instead of sending the
location text to a third party.

The single request also asks for `forecast_days=8` with `timezone=auto`,
so `current` and the daily series arrive together and a date question
costs no extra call. `get_weather(query, when)` accepts `now`, `today`,
`tomorrow`, `day_after_tomorrow`, `weekend` or a weekday name;
`format_weather_response()` prints a current reading with
"As of HH:MM local time" or the matching day(s) from the daily series.
`observed_at` is the observation time reported by Open-Meteo. A request
for a day that is not in the returned series says so instead of reusing
the current temperature. The cache stores the whole payload
(`WEATHER_CACHE_MINUTES`, default 30) and returns a shallow copy; every
successful answer contains `°C`, which is the marker `core/sources.py`
uses to record a real weather receipt.

---

## `backend/models/chat_models.py`

Currently empty. It exists as a placeholder for Pydantic request/response
models if you want to formalize the chat request/response shape the way
`routes/auth.py` does inline with `SignupRequest`, `LoginRequest`, etc.
Not used yet, not broken — just unclaimed space for future structure.

---

## `frontend/index.html`, `app.js` and `style.css`

The frontend is still no-build, but it is split into three first-party
files: markup (`index.html`), behaviour (`app.js`) and styles
(`style.css`). `index.html` contains the auth screen — including the
first-login 2FA QR panel and the backup-code modal — and the chat screen,
both toggled via CSS classes; `app.js` handles session bootstrap (access
token in memory, refresh token in an `HttpOnly` cookie), the enrollment
flow, API refresh, message rendering, the conversation sidebar (a scrollable
list of chats with search, new chat, rename and delete), the memory
viewer, Regenerate, the security panel and uploads. Slice 3 added the
per-answer receipts (source chips with safe `http(s)` links, a verification
line, and follow-up buttons that only fill the composer). Slice 4 added
the shared-knowledge browser and the admin console, both body-level
modals; the Admin link is shown only when the server reports
`role: "admin"` in the login/refresh/profile response. Slice 5 added
thumbs-up/down feedback, editing the newest user turn, a Copy button on
code blocks, and an optional local-model picker that stays hidden unless
`MODEL_PICKER_ENABLED=true` and at least two models exist. Follow-up
chips render through a locally vendored OpenUI bundle
(`frontend/vendor/openui`, MIT) with a plain DOM fallback; there is no CDN
or third-party runtime fetch. The chat screen carries a persistent
"Cybertob is an AI assistant and can be wrong" disclosure above the
composer; keep it when changing the layout. If you want to change the
visual design, the `:root { }` CSS variables at the top of `style.css`
control almost everything. CSP still forbids inline handlers and
`style="…"` attributes, and the cache-bust query is bumped on every
frontend change (currently `?v=20261109a`).

---

## `scripts/` — the owner-facing tools

These are run by hand or by Windows Task Scheduler; they are not imported
by the web app at request time.

- `doctor.py` — read-only PASS/WARN/FAIL health check. It verifies the
  keys and beta flags, the local and public endpoints, loopback-only
  binding, disk, the SQLite database and audit chain, backup freshness
  and encryption, the three scheduled tasks (including battery settings
  and working directory), Ollama, SearXNG and log size. `--offline`
  skips the public checks. Exit code `1` means a real failure. It never
  prints a secret or chat content.
- `backup_db.py` — builds one encrypted archive of the database, uploads
  and Chroma. The database is read through `sqlite3.Connection.backup()`,
  so the archive gets a transactionally consistent snapshot even while
  the server is writing. A missing `BACKUP_ENCRYPTION_KEY` aborts rather
  than writing plaintext.
- `decrypt_backup.py` — lists and decrypts archives for a restore drill.
- `cleanup_tokens.py` — daily token cleanup plus
  `run_retention_cleanup()` (including the shared `LOG_TOTAL_MAX_MB` log
  budget).
- `evaluate_models.py` — runs the fixed 50-case set in
  `evaluation/questions.json` against one or more installed Ollama models,
  records response time and `ollama ps` VRAM output, and writes
  `evaluation/results/latest.json` + `.md`. It uses a throwaway database,
  uploads and vector directory, never live data.
- `ensure_backend_running.vbs` — the windowless watchdog the scheduled
  task calls every five minutes.
- `fix_daily_tasks.ps1` — one-shot **Administrator** repair for the two
  daily tasks' battery settings, catch-up and working directory.
- `create_invite.py`, `reset_password.py`, `reset_2fa.py`,
  `enroll_2fa.py`, `list_accounts.py` — account and invite management.
- `delete_account.py` — owner-side erasure for one account.
- `purge_orphan_data.py` — removes rows/files/vector memory belonging to
  usernames with no `users` row (leftovers from pre-cleanup test
  accounts). `--dry-run` counts, `--yes` deletes; audit rows are kept for
  their 90-day retention window.
- `build_geo_dataset.py` — rebuilds the local GeoNames city data.

The plain-language operator runbook for all of this is kept private and is not part of this repository.

---

## `tests/` and `.github/workflows/tests.yml`

`conftest.py` sets up an isolated, throwaway test database so tests never
touch real data, and disables rate limiting globally (since the test
client shares one fake IP across all tests) — except in
`test_rate_limiting.py`, which deliberately re-enables it just to prove
the limiter itself works. It also forces the quota settings to unlimited
so ordinary chat tests are unaffected; `test_message_quotas.py`
monkeypatches the limits explicitly. `test_auth.py` and `test_chat.py`
cover the actual behavior: signups, logins, lockouts, memory, the
calculator security fix, prompt injection screening, and GDPR
export/delete. `test_self_service_2fa.py` covers the enrollment token and
QR flow, and `test_message_quotas.py` covers the counts, refunds, global
cap and history scoping. `test_privacy_tier2.py` covers the public legal
pages, shared-cache retention, account-deletion cleanup and the expanded
export. The GitHub Actions workflow runs all of this automatically on every
push.

---

## Suggested reading order if you want to go file-by-file with me

1. `main.py` — the shape of the whole app
2. `core/config.py` — every setting that exists
3. `core/db.py` — the data model
4. `routes/auth.py` + `core/auth.py` + `core/lockout.py` — the full login story
5. `routes/enrollment.py` + `core/enrollment.py` — first-login 2FA setup
6. `routes/chat.py` + `core/quotas.py` + `core/brain.py` + `core/ai_engine.py` — the full chat story and the daily limits
7. `routes/upload.py` — file handling
8. `routes/legal.py` + `core/retention.py` — published policies and retention
9. `frontend/index.html` — how the browser side ties it all together

Tell me which one you want to go through line-by-line and we'll do that
file in depth.
