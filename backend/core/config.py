# 🧠 CENTRAL CYBERTOB CONFIG
#
# Every setting Cybertob needs lives here, and here alone.
# Nothing else in the codebase should read an environment variable directly —
# they all come through this file.

import os
from dotenv import load_dotenv

load_dotenv()


def _get_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _get_int(name: str, default: int) -> int:
    value = os.getenv(name)
    if value is None:
        return default
    try:
        return int(value)
    except ValueError:
        return default


def _get_float(name: str, default: float) -> float:
    value = os.getenv(name)
    if value is None:
        return default
    try:
        return float(value)
    except ValueError:
        return default


def _get_list(name: str, default: list) -> list:
    value = os.getenv(name)
    if value is None:
        return default
    return [item.strip() for item in value.split(",") if item.strip()]


# ── Security: tokens ────────────────────────────────────────────────────
SECRET_KEY = os.getenv("SECRET_KEY")
if not SECRET_KEY:
    raise RuntimeError(
        "SECRET_KEY is not set. Copy .env.example to .env and set a real "
        "secret key before running Cybertob."
    )

ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = _get_int("ACCESS_TOKEN_EXPIRE_MINUTES", 15)
REFRESH_TOKEN_EXPIRE_DAYS = _get_int("REFRESH_TOKEN_EXPIRE_DAYS", 7)
# Maximum number of live sessions (devices) one account may have at once.
# When a new login pushes the account over the cap, the oldest session is
# revoked. A stolen laptop therefore cannot stay signed in indefinitely.
# 0 disables the cap.
MAX_ACTIVE_SESSIONS_PER_USER = _get_int("MAX_ACTIVE_SESSIONS_PER_USER", 10)

# Personal API keys let an external script or a business tool ask questions
# without a browser session. They are account-scoped and intentionally
# limited: a key can use the chat and model-list endpoints, never account
# management or the admin console. Revoking a key takes effect on the next
# request. 0 disables personal keys.
MAX_API_KEYS_PER_USER = _get_int("MAX_API_KEYS_PER_USER", 10)

# The refresh token is delivered in an HttpOnly cookie so page JavaScript
# (including anything injected by an XSS bug) can never read it. "Secure"
# is required in production and is dropped automatically for loopback
# requests, so http://localhost:8000 keeps working during development.
REFRESH_COOKIE_SECURE = os.getenv("REFRESH_COOKIE_SECURE", "true").lower() == "true"

# ── Security: audit log retention ──────────────────────────────────────
# Security events (logins, token refreshes, uploads, deletions) are kept
# in the audit_log table for this many days, then pruned by the daily
# cleanup task. 0 keeps everything forever. 90 days is enough to
# investigate a recent incident without retaining a permanent record of
# every login time and IP address. The hash chain keeps the retained
# window verifiable; see cleanup_old_audit_events() in core/audit.py.
AUDIT_LOG_RETENTION_DAYS = _get_int("AUDIT_LOG_RETENTION_DAYS", 90)

# ── Privacy: retention for shared search-derived data ──────────────────
# Web searches produce three shared caches. They are not linked to a
# username, but the query text can still identify a person ("what is
# <name>'s address"), so they must not live forever:
#   * search_cache   — raw results, valid for SEARCH_CACHE_HOURS (24h)
#   * knowledge_base — synthesized answers, 7 days
#   * verification_results — claim checks, 90 days
# The daily cleanup task prunes expired/old rows. 0 disables that prune.
KNOWLEDGE_BASE_RETENTION_DAYS = _get_int("KNOWLEDGE_BASE_RETENTION_DAYS", 7)
VERIFICATION_RETENTION_DAYS = _get_int("VERIFICATION_RETENTION_DAYS", 90)
# Per-account daily counters are only needed for the quota history. They
# are deleted with the account and pruned after 35 days in any case.
MESSAGE_USAGE_RETENTION_DAYS = _get_int("MESSAGE_USAGE_RETENTION_DAYS", 35)

# ── Security: passwords & accounts ─────────────────────────────────────
MIN_PASSWORD_LENGTH = _get_int("MIN_PASSWORD_LENGTH", 12)
# After this many wrong password attempts in a row, the account is
# temporarily locked — separate from the per-IP rate limit, since a
# botnet can spread guesses across many IPs but still targets one account.
LOGIN_LOCKOUT_THRESHOLD = _get_int("LOGIN_LOCKOUT_THRESHOLD", 8)
LOGIN_LOCKOUT_MINUTES = _get_int("LOGIN_LOCKOUT_MINUTES", 15)
# A single attacker who knows a username must not be able to lock the
# real owner out. Lockout is therefore scoped to (username, IP); this
# much higher account-wide ceiling still catches a distributed botnet.
LOGIN_LOCKOUT_ACCOUNT_THRESHOLD = _get_int("LOGIN_LOCKOUT_ACCOUNT_THRESHOLD", 50)

# ── Security: TOTP 2FA ──────────────────────────────────────────────────
# TOTP issuer name shown in authenticator apps (Google Authenticator, Authy, etc.)
TOTP_ISSUER = os.getenv("TOTP_ISSUER", "Cybertob")
# When true, an account without 2FA cannot log in or mint new access tokens.
# Enroll existing accounts first (`py scripts/enroll_2fa.py`), or they are
# locked out by design. Tests force this off in conftest.py.
REQUIRE_2FA = os.getenv("REQUIRE_2FA", "false").lower() == "true"

# ── Security: Cloudflare Turnstile CAPTCHA ──────────────────────────────
# Get keys from https://dash.cloudflare.com/ → Turnstile
# Leave blank to disable CAPTCHA (not recommended for production)
TURNSTILE_SITE_KEY = os.getenv("TURNSTILE_SITE_KEY", "").strip()
TURNSTILE_SECRET_KEY = os.getenv("TURNSTILE_SECRET_KEY", "").strip()
# Verify Turnstile token on signup/login (set false to disable check but keep UI)
TURNSTILE_ENABLED = os.getenv("TURNSTILE_ENABLED", "false").lower() == "true"
# ── Turnstile LOCAL testing override ───────────────────────────────────
# The production sitekey is hostname-locked (e.g., cybertob.com), so on
# http://localhost:8000 the real widget refuses to validate. When a
# request arrives on localhost/127.0.0.1, the app automatically uses
# these keys instead. Defaults are Cloudflare's official always-passing
# TEST keys (they accept only the dummy token and verify always-pass).
# Leave TURNSTILE_LOCAL_SECRET_KEY blank to force real keys everywhere.
TURNSTILE_LOCAL_SITE_KEY = os.getenv(
    "TURNSTILE_LOCAL_SITE_KEY", "1x00000000000000000000AA"
).strip() or "1x00000000000000000000AA"
TURNSTILE_LOCAL_SECRET_KEY = os.getenv(
    "TURNSTILE_LOCAL_SECRET_KEY", "1x0000000000000000000000000000000AA"
).strip() or "1x0000000000000000000000000000000AA"

# ── Security: chat abuse prevention ────────────────────────────────────
CHAT_RATE_LIMIT_PER_MINUTE = _get_int("CHAT_RATE_LIMIT_PER_MINUTE", 30)
# Token bucket burst allowance for chat (allows short bursts above sustained rate)
CHAT_RATE_LIMIT_BURST = _get_int("CHAT_RATE_LIMIT_BURST", 5)
# Daily message caps. One RTX 4050 answers every beta user through a
# single sequential queue, so these keep one heavy account from making
# the app unusable for everyone else. 0 means unlimited. Counts reset at
# 00:00 UTC.
USER_DAILY_MESSAGE_LIMIT = _get_int("USER_DAILY_MESSAGE_LIMIT", 40)
GLOBAL_DAILY_MESSAGE_LIMIT = _get_int("GLOBAL_DAILY_MESSAGE_LIMIT", 300)
# How many messages one account may have waiting or processing at once.
# Without this, a user could enqueue dozens of requests (up to the
# per-minute rate limit) and leave everyone else staring at the queue.
MAX_PENDING_REQUESTS_PER_USER = _get_int("MAX_PENDING_REQUESTS_PER_USER", 3)
# Hard ceiling for the whole instance. One RTX 4050 serves everyone
# through a single sequential queue, so a large backlog is not a "wait a
# bit" situation: it means the machine is effectively down for hours. At
# the cap, new messages get a clear "busy, try again in a few minutes"
# answer instead of silently lengthening everyone's wait. 0 disables it.
MAX_PENDING_REQUESTS_GLOBAL = _get_int("MAX_PENDING_REQUESTS_GLOBAL", 25)

# ── Security: global IP rate limit (catches abuse before auth) ──────────
# Applied to ALL routes including health check. Default 100/min per IP.
GLOBAL_IP_RATE_LIMIT_PER_MINUTE = _get_int("GLOBAL_IP_RATE_LIMIT_PER_MINUTE", 100)

# ── Security: upload abuse prevention (per-user) ───────────────────────
UPLOAD_RATE_LIMIT_PER_MINUTE = _get_int("UPLOAD_RATE_LIMIT_PER_MINUTE", 10)
UPLOAD_LIST_RATE_LIMIT_PER_MINUTE = _get_int("UPLOAD_LIST_RATE_LIMIT_PER_MINUTE", 30)
UPLOAD_DOWNLOAD_RATE_LIMIT_PER_MINUTE = _get_int("UPLOAD_DOWNLOAD_RATE_LIMIT_PER_MINUTE", 30)
UPLOAD_DELETE_RATE_LIMIT_PER_MINUTE = _get_int("UPLOAD_DELETE_RATE_LIMIT_PER_MINUTE", 30)
# Token bucket burst allowance for upload endpoints
UPLOAD_RATE_LIMIT_BURST = _get_int("UPLOAD_RATE_LIMIT_BURST", 3)
UPLOAD_LIST_RATE_LIMIT_BURST = _get_int("UPLOAD_LIST_RATE_LIMIT_BURST", 5)
UPLOAD_DOWNLOAD_RATE_LIMIT_BURST = _get_int("UPLOAD_DOWNLOAD_RATE_LIMIT_BURST", 5)
UPLOAD_DELETE_RATE_LIMIT_BURST = _get_int("UPLOAD_DELETE_RATE_LIMIT_BURST", 5)

# ── Security: file uploads ─────────────────────────────────────────────
MAX_UPLOAD_MB = _get_int("MAX_UPLOAD_MB", 10)
# A per-account file count keeps one person from filling the laptop's
# disk (each upload is stored twice: original + extracted text). The
# limit is generous for normal use and easy for the owner to raise.
MAX_UPLOADS_PER_USER = _get_int("MAX_UPLOADS_PER_USER", 50)
# Cap the display/storage name so a pathological multipart filename can
# not bloat the database, logs or audit records.
MAX_UPLOAD_FILENAME_LENGTH = _get_int("MAX_UPLOAD_FILENAME_LENGTH", 200)
# ── Security: text extraction limits ───────────────────────────────────
# Extraction runs inside the server process, so an enormous PDF or a
# zip-bomb .docx could otherwise exhaust the laptop's memory. These are
# ceilings, not targets: normal documents are far below them.
MAX_EXTRACT_CHARS = _get_int("MAX_EXTRACT_CHARS", 2_000_000)
MAX_EXTRACT_PDF_PAGES = _get_int("MAX_EXTRACT_PDF_PAGES", 500)
MAX_EXTRACT_DOCX_UNCOMPRESSED_MB = _get_int("MAX_EXTRACT_DOCX_UNCOMPRESSED_MB", 200)

# ── Security: global request body limit ────────────────────────────────
# Maximum request body size in MB for ALL endpoints (not just uploads).
# Prevents memory exhaustion from large JSON payloads, etc.
MAX_REQUEST_BODY_MB = _get_int("MAX_REQUEST_BODY_MB", 10)
ALLOWED_UPLOAD_EXTENSIONS = _get_list(
    "ALLOWED_UPLOAD_EXTENSIONS",
    [".pdf", ".txt", ".md", ".png", ".jpg", ".jpeg", ".docx"],
)

# ── CORS ────────────────────────────────────────────────────────────────
# Only the real frontend domains. Local development does not need an
# entry: the local site and API are the same origin (localhost:8000).
# Never leave this as "*" once real users are involved.
# Used by CORSMiddleware for cross-origin requests (frontend → API).
CORS_ORIGINS = _get_list(
    "CORS_ORIGINS",
    ["https://cybertob.com", "https://www.cybertob.com"],
)

# Legacy ALLOWED_ORIGINS for backward compatibility (CSP, etc.)
ALLOWED_ORIGINS = CORS_ORIGINS

# ── API Domain (for CSP connect-src) ────────────────────────────────────
# The domain where the API is hosted (e.g., https://api.cybertob.com).
# Used in CSP connect-src to allow the frontend to make fetch requests to the API.
# If not set, defaults to the first ALLOWED_ORIGINS entry (for same-origin deployments).
API_DOMAIN = os.getenv("API_DOMAIN", "")

# ── Database ────────────────────────────────────────────────────────────
DB_PATH = os.getenv("DB_PATH", "backend/data/cybertob.db")
UPLOAD_DIR = os.getenv("UPLOAD_DIR", "backend/data/uploads")
# Application log. Tests point this at a throwaway file so pytest output
# never lands in the live backend/data/cybertob.log.
LOG_FILE = os.getenv("LOG_FILE", "backend/data/cybertob.log")
# Total local application/watchdog log budget. The daily cleanup trims the
# oldest content when the combined files exceed this (about 20 MB by default).
LOG_TOTAL_MAX_MB = _get_int("LOG_TOTAL_MAX_MB", 20)
# ── Backups ─────────────────────────────────────────────────────────────
# 32-byte URL-safe base64 key used by scripts/backup_db.py to encrypt the
# nightly archive (AES-256-GCM). Empty means "no encrypted backup" — the
# script refuses to create a plaintext one. Keep a copy in a password
# manager: losing this key makes existing backups unrecoverable.
BACKUP_ENCRYPTION_KEY = os.getenv("BACKUP_ENCRYPTION_KEY", "").strip()

# ── AI Engine ───────────────────────────────────────────────────────────
# All model/provider-specific choices live here. AIEngine reads these values;
# the rest of the application is model-agnostic. On the RTX 4050 laptop the
# defaults favour a moderate context and factual, deterministic answers.
AI_MODE = os.getenv("AI_MODE", "offline_rules")
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5:7b")
OLLAMA_TEMPERATURE = _get_float("OLLAMA_TEMPERATURE", 0.3)
# Leave at 1.0 unless the configured model actually loops. A modest 1.03-1.08
# can then be tried without making repetition avoidance a model requirement.
OLLAMA_REPEAT_PENALTY = _get_float("OLLAMA_REPEAT_PENALTY", 1.0)
OLLAMA_MAX_TOKENS = _get_int("OLLAMA_MAX_TOKENS", 512)
# 4096 is deliberate for a 7B model on roughly 6 GB VRAM. Raise it only after
# measuring memory use with the evaluation script, not just because a model
# advertises a larger window.
OLLAMA_NUM_CTX = _get_int("OLLAMA_NUM_CTX", 4096)
# Keep the chat model loaded between questions. Ollama's default of five
# minutes means a user who reads an answer for a while pays a cold reload
# (about 30 seconds on this laptop) on the next question. "30m" is long
# enough to cover a normal session without holding VRAM overnight.
OLLAMA_KEEP_ALIVE = os.getenv("OLLAMA_KEEP_ALIVE", "30m").strip() or "30m"
# Load the model once in the background after the backend starts, so the
# first real question is not the one that pays the cold-load cost. Has no
# effect in offline test mode.
OLLAMA_WARMUP_ENABLED = _get_bool("OLLAMA_WARMUP_ENABLED", True)
# Optional per-request model picker. Models are always validated against the
# locally installed Ollama list; this never enables a remote model/provider.
MODEL_PICKER_ENABLED = _get_bool("MODEL_PICKER_ENABLED", False)
# ── Friendly model tiers ─────────────────────────────────────────────────
# The composer offers Fast / Balanced / Deep instead of raw model names.
# Each tier maps to an installed local model plus an answer-length budget.
# Empty model values fall back to OLLAMA_MODEL, so a fresh install needs no
# extra pulls. Point a tier at another installed model only after measuring
# it with scripts/evaluate_models.py.
MODEL_TIERS_ENABLED = _get_bool("MODEL_TIERS_ENABLED", True)
MODEL_TIER_FAST_MODEL = os.getenv("MODEL_TIER_FAST_MODEL", "").strip() or OLLAMA_MODEL
MODEL_TIER_BALANCED_MODEL = (
    os.getenv("MODEL_TIER_BALANCED_MODEL", "").strip() or OLLAMA_MODEL
)
MODEL_TIER_DEEP_MODEL = os.getenv("MODEL_TIER_DEEP_MODEL", "").strip() or OLLAMA_MODEL
MODEL_TIER_FAST_MAX_TOKENS = _get_int("MODEL_TIER_FAST_MAX_TOKENS", 256)
MODEL_TIER_BALANCED_MAX_TOKENS = _get_int(
    "MODEL_TIER_BALANCED_MAX_TOKENS", OLLAMA_MAX_TOKENS
)
MODEL_TIER_DEEP_MAX_TOKENS = _get_int("MODEL_TIER_DEEP_MAX_TOKENS", 1024)
# ── Conversation personas / local-only mode ──────────────────────────────
# Personas are an allowlisted tone layer on top of the immutable base
# prompt (backend/core/personas.py). They cannot change security, privacy,
# honesty or citation rules.
PERSONAS_ENABLED = _get_bool("PERSONAS_ENABLED", True)
DEFAULT_PERSONA = os.getenv("DEFAULT_PERSONA", "assistant").strip().lower()
# A per-conversation switch that removes web search and weather from the
# model's tools, so a turn can be guaranteed to stay on this machine.
LOCAL_ONLY_MODE_ENABLED = _get_bool("LOCAL_ONLY_MODE_ENABLED", True)
# The editable system prompt is data, not Python code.
SYSTEM_PROMPT_PATH = os.getenv(
    "SYSTEM_PROMPT_PATH", "backend/prompts/system.md"
)
# Optional grounded two-step flow for search/file answers. One extraction
# call selects the useful facts, then the answer call uses only those facts.
EXTRACT_THEN_ANSWER = _get_bool("EXTRACT_THEN_ANSWER", False)
# Caps how many characters of conversation HISTORY get sent per
# request, trimming the oldest messages first if exceeded — a second,
# independent safeguard alongside num_ctx, so total prompt size stays
# predictable regardless of which model is configured.
HISTORY_CHAR_BUDGET = _get_int("HISTORY_CHAR_BUDGET", 6000)

# ── Retrieval budgets ───────────────────────────────────────────────────
# Search sends a few short passages, never fetched pages. Files are chunked
# and only the chunks relevant to the question are supplied. These budgets
# are independent so a future model upgrade can tune them in one place.
SEARCH_RESULT_COUNT = _get_int("SEARCH_RESULT_COUNT", 4)
SEARCH_PASSAGE_CHARS = _get_int("SEARCH_PASSAGE_CHARS", 600)
FILE_CHUNK_SIZE = _get_int("FILE_CHUNK_SIZE", 1200)
FILE_CHUNK_OVERLAP = _get_int("FILE_CHUNK_OVERLAP", 150)
FILE_MAX_CHUNKS = _get_int("FILE_MAX_CHUNKS", 3)
MEMORY_FACT_LIMIT = _get_int("MEMORY_FACT_LIMIT", 4)

# ── Web page reading (search evidence) ──────────────────────────────────
# Search results are snippets only. When enabled, the top few result
# pages are fetched and their main text is extracted and cited. This is
# the single largest factual-quality improvement for a small model, but it
# does cost network time and bandwidth, so it defaults to off until the
# owner opts in. Tests force it off (conftest).
SEARCH_FETCH_PAGES = _get_bool("SEARCH_FETCH_PAGES", False)
SEARCH_FETCH_PAGE_COUNT = _get_int("SEARCH_FETCH_PAGE_COUNT", 2)
SEARCH_DEEP_PAGE_COUNT = _get_int("SEARCH_DEEP_PAGE_COUNT", 3)
SEARCH_PAGE_MAX_BYTES = _get_int("SEARCH_PAGE_MAX_BYTES", 1_000_000)
SEARCH_PAGE_TIMEOUT_SECONDS = _get_int("SEARCH_PAGE_TIMEOUT_SECONDS", 10)
SEARCH_PAGE_CACHE_HOURS = _get_int("SEARCH_PAGE_CACHE_HOURS", 24)
# Enable tool/function calling when using Ollama. Requires a model that
# supports tools. Verified working models:
#   - llama3.2 (latest, 3b/1b)
#   - llama3.1 (8b/70b)
#   - mistral (7b, latest)
#   - qwen2.5 (7b/14b/32b)
#   - gemma2 (9b/27b)
# Other models may work but are untested. If using a non-tool model,
# set OLLAMA_TOOL_CALLING_ENABLED=false to fall back to simple chat.
OLLAMA_TOOL_CALLING_ENABLED = _get_bool("OLLAMA_TOOL_CALLING_ENABLED", True)
# Maximum number of tool-calling iterations (model calls tool -> gets result -> calls again).
# Prevents infinite loops if the model keeps calling tools.
TOOL_CALL_MAX_ITERATIONS = _get_int("TOOL_CALL_MAX_ITERATIONS", 5)
# Timeout for one Ollama request in seconds. This is a "no data for N
# seconds" timeout, not a cap on the whole answer: a model that is
# streaming is never interrupted. 60 seconds was too short on this
# laptop: a cold qwen2.5:7b load alone takes about 30 seconds, and
# prompt processing can take another 30, so the first question after a
# restart died before producing a single token. 180 leaves room for a
# cold load plus a slow prompt while still failing eventually.
TOOL_TIMEOUT_SECONDS = _get_int("TOOL_TIMEOUT_SECONDS", 180)
# ── Web search (SearXNG — self-hosted metasearch, free, no API key) ──────
# Set to your SearXNG instance URL (e.g., http://localhost:8080 or https://searxng.example.com).
# Leave blank to disable web search entirely — Cybertob will gracefully
# tell the user search isn't configured rather than erroring.
SEARXNG_URL = os.getenv("SEARXNG_URL", "")
# Comma-separated SearXNG engine names to restrict to, e.g. "google_cse".
# Empty means "use every engine the instance has enabled". Restricting is
# useful because some engines (Bing, DuckDuckGo) return CAPTCHA or
# off-topic results on a laptop IP; Google CSE is the reliable one.
SEARXNG_ENGINES = [
    name.strip() for name in os.getenv("SEARXNG_ENGINES", "").split(",")
    if name.strip()
]

SEARCH_CACHE_HOURS = _get_int("SEARCH_CACHE_HOURS", 24)
# Caps real SearXNG searches per day (cache hits don't count against
# this). Default of 30 keeps daily usage reasonable for self-hosted instances.
SEARCH_DAILY_LIMIT = _get_int("SEARCH_DAILY_LIMIT", 30)

# ── Weather (Open-Meteo — free, no API key) ───────────────────────────
# Weather is OFF by default: the actual forecast request still goes to
# Open-Meteo. Place names are resolved locally (backend/core/geocoding.py)
# and only rounded coordinates are sent, so the city/country text never
# leaves this machine. Set WEATHER_ENABLED=true to opt in.
WEATHER_ENABLED = _get_bool("WEATHER_ENABLED", False)
# How long a cached weather result stays valid before being re-fetched.
WEATHER_CACHE_MINUTES = _get_int("WEATHER_CACHE_MINUTES", 30)
# If a place is not in the bundled GeoNames dataset, allow the old
# Open-Meteo geocoding lookup as a fallback. OFF by default because that
# sends the place name to a third party; the weather tool then simply
# says it could not find the location.
WEATHER_REMOTE_GEOCODING = _get_bool("WEATHER_REMOTE_GEOCODING", False)

# ── Fact Verification System ──────────────────────────────────────────
# Enable cross-source fact verification before saving to knowledge base.
# When enabled, searches multiple sources and checks for consensus before
# storing answers in the knowledge base. Disabled = store answers directly.
VERIFICATION_ENABLED = _get_bool("VERIFICATION_ENABLED", True)
# Minimum number of independent sources that must agree for a claim to be
# considered "verified" (higher = stricter, but more searches needed).
VERIFICATION_MIN_SOURCES = _get_int("VERIFICATION_MIN_SOURCES", 2)
# Minimum agreement ratio (agreeing_sources / total_sources) to consider
# a claim "verified". Below this = "conflicted" or "insufficient_sources".
# 0.6 = 60% agreement needed. Set higher for stricter verification.
VERIFICATION_CONSENSUS_THRESHOLD = float(os.getenv("VERIFICATION_CONSENSUS_THRESHOLD", "0.6"))
# Minimum confidence score (0.0-1.0) to auto-save verified answers to
# knowledge base. Below this = "uncertain", won't auto-save.
VERIFICATION_MIN_CONFIDENCE = float(os.getenv("VERIFICATION_MIN_CONFIDENCE", "0.7"))
# How many additional search variations to run for cross-checking a claim.
# 1 = original query + 1 variation (total 2 searches). 2 = 3 total searches.
VERIFICATION_SEARCH_VARIATIONS = _get_int("VERIFICATION_SEARCH_VARIATIONS", 1)
# Maximum time (seconds) to wait for verification searches before giving up
# and falling back to the original single-source answer.
VERIFICATION_TIMEOUT_SECONDS = _get_int("VERIFICATION_TIMEOUT_SECONDS", 15)
# ── General ─────────────────────────────────────────────────────────────
# ── Vector Memory (Local Semantic Search) ───────────────────────────────
# ChromaDB local vector database for semantic conversation search
VECTOR_DB_PATH = os.getenv("VECTOR_DB_PATH", "backend/data/chroma")
# Embedding model via Ollama - must be pulled locally (e.g., ollama pull nomic-embed-text)
EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "nomic-embed-text")
# Dimensions for nomic-embed-text (768). Update if changing model.
EMBEDDING_DIMENSIONS = 768
# How many similar past messages to retrieve for semantic context
VECTOR_SEARCH_LIMIT = _get_int("VECTOR_SEARCH_LIMIT", 3)
# Max characters of semantic context to include in prompt (separate from history budget)
VECTOR_CONTEXT_CHAR_BUDGET = _get_int("VECTOR_CONTEXT_CHAR_BUDGET", 2000)
# Minimum similarity score (0.0-1.0) for vector search results to be considered relevant.
# ChromaDB returns cosine distance (lower = more similar). This threshold converts to
# similarity = 1 - distance. Results below this similarity are filtered out.
# 0.3 = moderate similarity; 0.5 = high similarity; adjust based on embedding model behavior.
VECTOR_SIMILARITY_THRESHOLD = float(os.getenv("VECTOR_SIMILARITY_THRESHOLD", "0.3"))

# ── Access control ──────────────────────────────────────────────────────
# Master switch for the public signup endpoint. Even with invites, an
# owner can close the door completely during maintenance or after the
# beta cohort is full.
SIGNUP_ENABLED = _get_bool("SIGNUP_ENABLED", True)
# If set, new signups must provide this exact legacy shared code. Kept
# for compatibility; new deployments should use one-time invite codes
# (scripts/create_invite.py) instead, because a shared code can be
# forwarded to anyone.
SIGNUP_INVITE_CODE = os.getenv("SIGNUP_INVITE_CODE", "")
# When true, signup requires either the legacy code above or an unused,
# unexpired one-time invite. Tests leave this false so they can create
# accounts freely; the live .env sets it true.
REQUIRE_INVITE_CODE = _get_bool("REQUIRE_INVITE_CODE", False)
# How long a newly generated one-time invite remains usable.
INVITE_CODE_EXPIRE_DAYS = _get_int("INVITE_CODE_EXPIRE_DAYS", 14)

# ── Trusted proxy configuration ──────────────────────────────────────────
# When running behind a reverse proxy (Cloudflare Tunnel, nginx, etc.),
# the real client IP is in headers, not request.client.host.
# Enable this and set the header name(s) your proxy uses.
# Common values:
#   - Cloudflare: "CF-Connecting-IP"
#   - nginx/standard: "X-Forwarded-For" (first IP in list) or "X-Real-IP"
TRUSTED_PROXY_ENABLED = _get_bool("TRUSTED_PROXY_ENABLED", False)
TRUSTED_PROXY_HEADERS = _get_list(
    "TRUSTED_PROXY_HEADERS",
    ["CF-Connecting-IP", "X-Forwarded-For", "X-Real-IP"]
)

# Debug mode is OFF by default so a missing/typo'd .env cannot silently
# disable HSTS or relax the CSP. Local development can opt in with
# DEBUG=true, but production must leave it false.
DEBUG = _get_bool("DEBUG", False)

# Private beta: keep the whole site out of search indexes. This sends
# X-Robots-Tag on every response and serves a disallow-all robots.txt.
# Set to false only when you deliberately want cybertob.com indexed.
PRIVATE_BETA_NOINDEX = _get_bool("PRIVATE_BETA_NOINDEX", True)
# Optional public security contact for /.well-known/security.txt. The
# beta currently has no public mailbox, so this stays empty and the
# endpoint returns 404. Set it only when a real address exists; an
# advertised address that bounces is worse than none.
SECURITY_CONTACT_EMAIL = os.getenv("SECURITY_CONTACT_EMAIL", "").strip()
