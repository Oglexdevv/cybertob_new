from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.middleware.cors import CORSMiddleware
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware
from contextlib import asynccontextmanager

import threading

# 🧠 routes
from backend.routes.chat import router as chat_router
from backend.routes.auth import router as auth_router
from backend.routes.enrollment import router as enrollment_router
from backend.routes.upload import router as upload_router
from backend.routes.legal import router as legal_router
from backend.routes.admin import router as admin_router
from backend.routes.knowledge import router as knowledge_router

# 🧠 database init
from backend.core.db import init_db
from backend.core.knowledge_base import ensure_verification_columns
from backend.core.config import (
    AI_MODE,
    ALLOWED_ORIGINS,
    API_DOMAIN,
    CORS_ORIGINS,
    DEBUG,
    GLOBAL_IP_RATE_LIMIT_PER_MINUTE,
    MAX_REQUEST_BODY_MB,
    OLLAMA_KEEP_ALIVE,
    OLLAMA_MODEL,
    OLLAMA_URL,
    OLLAMA_WARMUP_ENABLED,
    PRIVATE_BETA_NOINDEX,
    SECURITY_CONTACT_EMAIL,
)
from backend.core.client_ip import get_client_ip
from backend.core.logger import log
from backend.core.turnstile import is_local_request

import os
import re
_FRONTEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "frontend"))


def _start_model_warmup() -> None:
    """Load the chat model in the background after startup.

    A cold qwen2.5:7b load costs about 30 seconds on this laptop. Paying
    that at startup means the first real question (often the only one a
    new visitor asks) is not the one that waits for it. Best effort: in
    offline test mode, or with Ollama down, startup is unaffected.
    """
    if not OLLAMA_WARMUP_ENABLED or AI_MODE != "ollama":
        return

    def warm() -> None:
        try:
            import httpx

            httpx.post(
                f"{OLLAMA_URL}/api/generate",
                json={
                    "model": OLLAMA_MODEL,
                    "prompt": "ready",
                    "stream": False,
                    "keep_alive": OLLAMA_KEEP_ALIVE,
                    "options": {"num_predict": 1},
                },
                timeout=300.0,
            )
            log("Local model warm-up finished")
        except Exception as e:
            log(f"Local model warm-up skipped: {type(e).__name__}")

    threading.Thread(target=warm, name="ollama-warmup", daemon=True).start()


# ── Lifespan (replaces deprecated @app.on_event) ─────────────────────────
@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan handler for startup/shutdown."""
    _initialized_queue = False

    init_db()
    ensure_verification_columns()

    # Only initialize if not already set (tests override this with mock processor)
    from backend.core.request_queue import init_request_queue, shutdown_request_queue, get_queue

    try:
        get_queue()
        log("Request queue already initialized (test override)")
    except RuntimeError:
        from backend.core.brain import generate_response, generate_response_stream

        async def _queue_processor(
            message: str,
            user_id: str,
            is_streaming: bool,
            conversation_id=None,
            regenerate_from_message_id=None,
            model=None,
            persona=None,
            tier=None,
            local_only=False,
        ):
            """Async wrapper forwarding thread scope to the brain."""
            if is_streaming:
                def sync_gen():
                    for chunk in generate_response_stream(
                        message,
                        user_id,
                        conversation_id=conversation_id,
                        regenerate_from_message_id=regenerate_from_message_id,
                        model=model,
                        persona=persona,
                        tier=tier,
                        local_only=local_only,
                    ):
                        yield chunk
                for chunk in sync_gen():
                    yield chunk
            else:
                import concurrent.futures

                def run_generate():
                    try:
                        import asyncio
                        asyncio.set_event_loop(None)
                    except RuntimeError:
                        pass
                    return generate_response(
                        message,
                        user_id,
                        conversation_id=conversation_id,
                        regenerate_from_message_id=regenerate_from_message_id,
                        model=model,
                        persona=persona,
                        tier=tier,
                        local_only=local_only,
                    )

                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
                    future = executor.submit(run_generate)
                    result = future.result()
                    yield result

        init_request_queue(_queue_processor)
        _initialized_queue = True
        log("Request queue initialized")

    _start_model_warmup()

    yield

    if _initialized_queue:
        shutdown_request_queue()
        from backend.core.vector_memory import shutdown as shutdown_vector_memory
        shutdown_vector_memory()
        log("Request queue shut down")


# 🧠 create app
app = FastAPI(
    title="Cybertob API",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

from fastapi.staticfiles import StaticFiles
app.mount("/static", StaticFiles(directory=_FRONTEND_DIR), name="static")

# ── Global IP rate limiter ──
global_limiter = Limiter(key_func=get_client_ip, default_limits=[f"{GLOBAL_IP_RATE_LIMIT_PER_MINUTE}/minute"])
app.state.limiter = global_limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
app.add_middleware(SlowAPIMiddleware)

# ── Global request body size limit ──
MAX_BODY_BYTES = MAX_REQUEST_BODY_MB * 1024 * 1024


class _BodyTooLarge(Exception):
    """Internal signal: the client sent more bytes than the configured cap."""


class BodySizeLimitMiddleware:
    """ASGI middleware enforcing MAX_REQUEST_BODY_MB on the real body."""

    def __init__(self, app, max_bytes: int, max_mb: int):
        self.app = app
        self.max_bytes = max_bytes
        self.max_mb = max_mb

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        for name, value in scope.get("headers", []):
            if name == b"content-length":
                try:
                    if int(value) > self.max_bytes:
                        await self._reject(scope, receive, send)
                        return
                except ValueError:
                    pass
                break

        received = 0
        response_started = False

        async def limited_receive():
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b"") or b"")
                if received > self.max_bytes:
                    raise _BodyTooLarge()
            return message

        async def send_tracking_start(message):
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, send_tracking_start)
        except _BodyTooLarge:
            if not response_started:
                await self._reject(scope, receive, send)

    async def _reject(self, scope, receive, send):
        response = JSONResponse(
            status_code=413,
            content={"detail": f"Request body too large. Maximum size is {self.max_mb}MB."},
        )
        await response(scope, receive, send)


app.add_middleware(
    BodySizeLimitMiddleware,
    max_bytes=MAX_BODY_BYTES,
    max_mb=MAX_REQUEST_BODY_MB,
)

# ── Security headers ──
import secrets
from backend.core.config import TURNSTILE_ENABLED


class SecurityHeadersMiddleware:
    """Security headers middleware that wraps all responses including CORS preflight."""

    _NO_STORE_PATHS = (
        "/account",
        "/chat",
        "/upload",
        "/uploads",
        "/login",
        "/logout",
        "/refresh",
        "/signup",
        "/config",
        "/admin",
        "/knowledge",
    )

    def __init__(self, app):
        self.app = app

    def _is_no_store_path(self, path: str) -> bool:
        if self._is_root_path(path):
            return True
        return any(
            path == prefix or path.startswith(prefix + "/")
            for prefix in self._NO_STORE_PATHS
        )

    def _is_static_path(self, path: str) -> bool:
        return path.startswith("/static/") or path.startswith("/favicon") or path == "/robots.txt"

    def _is_root_path(self, path: str) -> bool:
        return path == "/" or path == ""

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        from backend.core.config import DEBUG, API_DOMAIN, TURNSTILE_ENABLED

        nonce = secrets.token_urlsafe(16)
        if "state" not in scope:
            scope["state"] = {}
        scope["state"]["csp_nonce"] = nonce

        is_static = self._is_static_path(scope.get("path", ""))
        is_root = self._is_root_path(scope.get("path", ""))

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                headers = [
                    (name, value)
                    for name, value in headers
                    if name.lower() not in (b"server", b"x-powered-by")
                ]
                headers.append((b"x-content-type-options", b"nosniff"))
                headers.append((b"x-frame-options", b"DENY"))
                headers.append((b"x-permitted-cross-domain-policies", b"none"))
                headers.append((b"x-xss-protection", b"0"))
                headers.append((b"referrer-policy", b"no-referrer"))

                if PRIVATE_BETA_NOINDEX:
                    headers.append((b"x-robots-tag", b"noindex, nofollow, noarchive"))

                headers.append((b"cross-origin-opener-policy", b"same-origin"))
                headers.append((b"cross-origin-resource-policy", b"same-origin"))
                headers.append((b"permissions-policy",
                    b"geolocation=(), microphone=(), camera=(), payment=(), usb=(), bluetooth=(), accelerometer=(), gyroscope=(), magnetometer=()"))

                if scope["method"] != "OPTIONS" and not is_static:
                    connect_src = "'self'"
                    if API_DOMAIN:
                        connect_src += f" {API_DOMAIN}"
                    if DEBUG:
                        connect_src += " http://localhost:8000 http://127.0.0.1:8000"
                    turnstile_domains = "https://challenges.cloudflare.com" if TURNSTILE_ENABLED else ""

                    if is_root:
                        csp_parts = [
                            "default-src 'self'",
                            f"script-src 'self' 'nonce-{nonce}'" + (f" {turnstile_domains}" if turnstile_domains else ""),
                            f"style-src 'self' 'nonce-{nonce}'",
                            "img-src 'self' data:",
                            "font-src 'self' data:",
                            f"connect-src {connect_src}" + (f" {turnstile_domains}" if turnstile_domains else ""),
                            f"frame-src 'self' {turnstile_domains}" if turnstile_domains else "frame-src 'self'",
                            "frame-ancestors 'none'",
                            "base-uri 'self'",
                            "form-action 'self'"
                        ]
                    else:
                        csp_parts = [
                            "default-src 'self'",
                            f"script-src 'self' 'nonce-{nonce}'" + (f" {turnstile_domains}" if turnstile_domains else ""),
                            f"style-src 'self' 'nonce-{nonce}'",
                            "img-src 'self' data:",
                            "font-src 'self'",
                            f"connect-src {connect_src}" + (f" {turnstile_domains}" if turnstile_domains else ""),
                            f"frame-src {turnstile_domains}" if turnstile_domains else "frame-src 'none'",
                            "frame-ancestors 'none'",
                            "base-uri 'self'",
                            "form-action 'self'"
                        ]
                    csp = "; ".join(csp_parts)
                    headers.append((b"content-security-policy", csp.encode()))

                if not DEBUG:
                    headers.append((b"strict-transport-security",
                        b"max-age=31536000; includeSubDomains; preload"))

                if self._is_no_store_path(scope.get("path", "")):
                    headers = [
                        (name, value)
                        for name, value in headers
                        if name.lower() not in (b"cache-control", b"pragma", b"expires")
                    ]
                    headers.append((b"cache-control", b"no-store"))
                    headers.append((b"pragma", b"no-cache"))

                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_with_headers)


# 🛡️ Global exception handler
@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    log(f"Unhandled exception on {request.url.path}: {exc}", level="error")
    return JSONResponse(
        status_code=500,
        content={"detail": "Something went wrong on our end. Please try again."},
    )


# 🌐 CORS Middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "OPTIONS", "DELETE"],
    allow_headers=["Content-Type", "Authorization", "X-2FA-Code", "X-Client-UTC-Offset"],
    expose_headers=["X-2FA-Required", "X-2FA-Enrollment-Required"],
)
app.add_middleware(SecurityHeadersMiddleware)


# 🧠 register routes
app.include_router(chat_router)
app.include_router(auth_router)
app.include_router(enrollment_router)
app.include_router(upload_router)
app.include_router(legal_router)
app.include_router(admin_router)
app.include_router(knowledge_router)


# 🧠 Frontend serving with nonce injection
from fastapi.responses import HTMLResponse


@app.get("/", response_class=HTMLResponse)
async def serve_frontend(request: Request):
    """Serve the frontend HTML with CSP nonce injected."""
    nonce = request.scope.get("state", {}).get("csp_nonce", secrets.token_urlsafe(16))
    index_path = os.path.join(_FRONTEND_DIR, "index.html")
    with open(index_path, "r", encoding="utf-8") as f:
        html = f.read()

    html, style_hits = re.subn(
        r'<link rel="stylesheet" href="(/static/[^"]+)"',
        rf'<link rel="stylesheet" href="\1" nonce="{nonce}"',
        html,
    )
    html, app_hits = re.subn(
        r'<script src="(/static/[^"]+)"',
        rf'<script src="\1" nonce="{nonce}"',
        html,
    )
    html, turnstile_hits = re.subn(
        r'(<script id="turnstile-script" src="[^"]*")',
        rf'\1 nonce="{nonce}"',
        html,
        count=1,
    )
    if not (style_hits and app_hits and turnstile_hits):
        log(
            "CSP nonce injection missed a tag "
            f"(style={style_hits}, app={app_hits}, turnstile={turnstile_hits}) "
            "- the page will not load its scripts under the strict CSP.",
            "warning",
        )

    if is_local_request(request):
        api_domain = ""
    else:
        api_domain = API_DOMAIN or ""
    html = html.replace('</head>',
                       f'<meta name="csp-nonce" content="{nonce}">\n'
                       f'<meta name="api-domain" content="{api_domain}">\n'
                       f'</head>')

    return HTMLResponse(content=html, headers={"Cache-Control": "no-store"})


@app.get("/health")
def health_check():
    return {"status": "Cybertob is running", "version": "1.0"}


@app.get("/robots.txt", response_class=PlainTextResponse)
def robots_txt():
    # Public pages (landing, legal, static assets) may be read by people and
    # by AI assistants. Everything that needs a session stays uncrawlable.
    # Indexing is still prevented by the X-Robots-Tag header above, so this
    # exposes no account data and adds no search-engine visibility.
    body = (
        "User-agent: *\n"
        "Allow: /$\n"
        "Allow: /privacy\n"
        "Allow: /terms\n"
        "Allow: /about\n"
        "Allow: /static/\n"
        "Allow: /favicon.ico\n"
        "Disallow: /chat\n"
        "Disallow: /account\n"
        "Disallow: /admin\n"
        "Disallow: /knowledge\n"
        "Disallow: /upload\n"
        "Disallow: /uploads\n"
        "Disallow: /login\n"
        "Disallow: /signup\n"
        "Disallow: /logout\n"
        "Disallow: /refresh\n"
        "Disallow: /config\n"
        "Disallow: /v1\n"
        "Disallow: /health\n"
        "Disallow: /docs\n"
        "Disallow: /redoc\n"
        "Disallow: /openapi.json\n"
    )
    return PlainTextResponse(
        body,
        media_type="text/plain; charset=utf-8",
        headers={"Cache-Control": "public, max-age=3600"},
    )


@app.get("/.well-known/security.txt", response_class=PlainTextResponse)
def security_txt():
    if not SECURITY_CONTACT_EMAIL:
        return PlainTextResponse(
            "Not found",
            status_code=404,
            media_type="text/plain; charset=utf-8",
        )
    body = (
        f"Contact: mailto:{SECURITY_CONTACT_EMAIL}\n"
        "Expires: 2027-11-02T00:00:00.000Z\n"
        "Preferred-Languages: en\n"
        "Canonical: https://cybertob.com/.well-known/security.txt\n"
    )
    return PlainTextResponse(
        body,
        media_type="text/plain; charset=utf-8",
        headers={"Cache-Control": "public, max-age=86400"},
    )
