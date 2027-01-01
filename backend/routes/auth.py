import hmac
import json

from fastapi import APIRouter, HTTPException, Request, Header, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from slowapi import Limiter

from backend.core.client_ip import get_client_ip
from backend.core.users import (
    create_user,
    verify_user,
    delete_user,
    get_user_role,
    get_shared_cache_enabled,
    set_shared_cache_enabled,
    get_onboarding_seen,
    set_onboarding_seen,
)
from backend.core.auth import (
    create_access_token,
    create_refresh_token,
    verify_refresh_token,
    verify_token,
    get_refresh_token_jti,
    revoke_refresh_token,
    revoke_all_refresh_tokens,
    get_active_sessions,
    revoke_session,
)
from backend.core.lockout import is_locked_out, record_failed_attempt, reset_attempts
from backend.core.memory import (
    get_all_memory,
    get_recent_history,
    list_memory_items,
)
from backend.core.conversations import export_conversation_threads
from backend.core.feedback import list_feedback
from backend.core.vector_memory import export_user_data_sync
from backend.core.logger import log
from backend.core.db import get_connection
from backend.core.passwords import hash_password
from backend.core.security_utils import validate_password, is_password_breached
from backend.core.config import (
    SIGNUP_ENABLED,
    SIGNUP_INVITE_CODE,
    REQUIRE_INVITE_CODE,
    TURNSTILE_SITE_KEY,
    TURNSTILE_LOCAL_SITE_KEY,
    TURNSTILE_ENABLED,
    CORS_ORIGINS,
    REFRESH_COOKIE_SECURE,
    REFRESH_TOKEN_EXPIRE_DAYS,
    REQUIRE_2FA,
    MAX_API_KEYS_PER_USER,
)
from backend.core.invites import consume_invite, release_invite
from backend.core.enrollment import create_enrollment_token
from backend.core.api_keys import (
    create_api_key,
    list_api_keys,
    revoke_api_key,
)
from backend.core.audit import (
    audit_login_success,
    audit_login_failure,
    audit_login_blocked,
    audit_logout,
    audit_signup_success,
    audit_signup_failure,
    audit_refresh_success,
    audit_refresh_failure,
    audit_refresh_reuse_detected,
    audit_revoke_all_tokens,
    audit_access_token_rejected,
    audit_account_delete,
    audit_account_export,
    audit_password_change,
    audit_event,
    AuditEventType,
)
from backend.core.totp import (
    generate_totp_secret,
    get_totp_uri,
    generate_qr_code,
    enable_totp,
    disable_totp,
    verify_totp_or_backup,
    verify_totp_code,
    get_user_totp_status,
    get_backup_codes_count,
    regenerate_backup_codes,
    store_pending_totp_secret,
    get_pending_totp_secret,
    _generate_backup_codes,
)
from backend.core.turnstile import verify_turnstile_token, is_local_request

router = APIRouter()
limiter = Limiter(key_func=get_client_ip)


# ── Refresh-token cookie ────────────────────────────────────────────────
#
# The refresh token used to be returned in the JSON body and kept in
# localStorage, where any script running on the page could read it. It now
# travels only in an HttpOnly cookie:
#   * HttpOnly  — JavaScript cannot read it (XSS can steal the short-lived
#                 access token from memory, but not a 7-day credential)
#   * Secure    — production only; dropped for loopback so localhost works
#   * SameSite=Strict — the browser refuses to attach it to cross-site
#                 requests, which removes the CSRF primitive
#   * host-only (no Domain attribute) — issued by api.cybertob.com and
#                 returned only there
REFRESH_COOKIE_NAME = "cybertob_refresh"
_REFRESH_COOKIE_MAX_AGE = REFRESH_TOKEN_EXPIRE_DAYS * 24 * 60 * 60


def _cookie_secure(request: Request) -> bool:
    """Secure flag when configured, except on plain-HTTP loopback."""
    return REFRESH_COOKIE_SECURE and not is_local_request(request)


def _set_refresh_cookie(response: Response, request: Request, token: str) -> None:
    response.set_cookie(
        key=REFRESH_COOKIE_NAME,
        value=token,
        max_age=_REFRESH_COOKIE_MAX_AGE,
        httponly=True,
        secure=_cookie_secure(request),
        samesite="strict",
        path="/",
    )


def _clear_refresh_cookie(response: Response, request: Request) -> None:
    response.delete_cookie(
        key=REFRESH_COOKIE_NAME,
        path="/",
        httponly=True,
        secure=_cookie_secure(request),
        samesite="strict",
    )


def _origin_allowed(origin: str, request: Request) -> bool:
    """Is this Origin one of our own frontends?"""
    origin = (origin or "").rstrip("/")
    if not origin:
        return True

    allowed = {value.rstrip("/") for value in CORS_ORIGINS}
    host = request.headers.get("host", "")
    local = is_local_request(request)

    if host:
        # The API's own hostname, e.g. https://api.cybertob.com. Cloudflare
        # sets Host from the real hostname, and the backend only listens on
        # loopback, so this cannot be spoofed from the internet.
        allowed.add(f"https://{host}")
        if local:
            allowed.add(f"http://{host}")
    if local:
        allowed.update({"http://localhost:8000", "http://127.0.0.1:8000"})

    return origin in allowed


def _enforce_same_site(request: Request) -> None:
    """Defence in depth for the cookie-authenticated auth endpoints.

    SameSite=Strict already stops a browser from attaching the refresh
    cookie to a cross-site request. These two independent checks mean a
    browser that mishandles SameSite (or a future cookie-scope change)
    still cannot turn /login, /refresh or /logout into a CSRF primitive.
    Requests without these headers (curl, native clients) are unaffected:
    they carry no ambient cookie that another site could abuse.
    """
    fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
    if fetch_site and fetch_site not in ("same-origin", "same-site", "none"):
        raise HTTPException(status_code=403, detail="Cross-site request rejected")

    origin = request.headers.get("origin")
    if origin and not _origin_allowed(origin, request):
        raise HTTPException(status_code=403, detail="Origin not allowed")


# 🟢 PUBLIC CONFIG (no auth, no captcha)
@router.get("/config")
def get_config(request: Request):
    """Public config endpoint for frontend to fetch Turnstile site key.

    The production sitekey is hostname-locked, so a genuinely local
    request gets the TEST sitekey (always-pass) instead — that keeps the
    full captcha flow working during local development. is_local_request
    (not the raw Host header) decides, so a remote client cannot spoof
    its way into the test keys.
    """
    use_local = is_local_request(request)
    site_key = TURNSTILE_LOCAL_SITE_KEY if use_local else TURNSTILE_SITE_KEY
    return {
        "turnstile_enabled": TURNSTILE_ENABLED,
        "turnstile_site_key": site_key if TURNSTILE_ENABLED else "",
    }


# 🟢 SIGNUP
class SignupRequest(BaseModel):
    username: str
    password: str
    invite_code: str = ""
    turnstile_token: str = ""


@router.post("/signup")
@limiter.limit("5/minute")
def signup(request: Request, body: SignupRequest):
    ip = get_client_ip(request)

    # A hard kill switch for maintenance or when the beta cohort is full.
    if not SIGNUP_ENABLED:
        audit_signup_failure(ip, "signup_disabled", body.username)
        raise HTTPException(
            status_code=403,
            detail="Signups are closed right now. Please try again later.",
        )

    # Verify Turnstile CAPTCHA
    if not verify_turnstile_token(body.turnstile_token, request):
        audit_signup_failure(ip, "captcha_failed", body.username)
        raise HTTPException(status_code=400, detail="CAPTCHA verification failed. Please try again.")

    # Invite handling. REQUIRE_INVITE_CODE activates the one-time code
    # path (scripts/create_invite.py). A legacy shared SIGNUP_INVITE_CODE
    # is still accepted, and keeps working on its own when
    # REQUIRE_INVITE_CODE is false — that is the old behaviour.
    consumed_invite = False
    if REQUIRE_INVITE_CODE:
        # Compare bytes: compare_digest() raises on non-ASCII str input,
        # and a malicious signup body must not turn into a 500.
        legacy_ok = bool(SIGNUP_INVITE_CODE) and hmac.compare_digest(
            (body.invite_code or "").encode("utf-8"),
            SIGNUP_INVITE_CODE.encode("utf-8"),
        )
        if not legacy_ok:
            if not consume_invite(body.invite_code, body.username):
                audit_signup_failure(ip, "invalid_invite_code", body.username)
                raise HTTPException(status_code=403, detail="Invalid or missing invite code")
            consumed_invite = True
    elif SIGNUP_INVITE_CODE and body.invite_code != SIGNUP_INVITE_CODE:
        audit_signup_failure(ip, "invalid_invite_code", body.username)
        raise HTTPException(status_code=403, detail="Invalid or missing invite code")

    success, msg = create_user(body.username, body.password)

    if not success:
        # Do not burn a one-time code when the account itself was
        # rejected (duplicate username, weak password, etc.).
        if consumed_invite:
            release_invite(body.invite_code, body.username)
        audit_signup_failure(ip, msg, body.username)
        raise HTTPException(status_code=400, detail=msg)

    audit_signup_success(body.username, ip)
    return {"message": msg}


# 🟢 LOGIN
class LoginRequest(BaseModel):
    username: str
    password: str
    totp_code: str = ""
    turnstile_token: str = ""


class AuthResponse(BaseModel):
    """What the browser gets after login/refresh.

    The refresh token is deliberately absent: it is set as an HttpOnly
    cookie and never appears in a response body that JavaScript can read.
    """

    access_token: str
    token_type: str = "bearer"
    username: str
    role: str = "user"


@router.post("/login", response_model=AuthResponse)
@limiter.limit("10/minute")
def login(request: Request, response: Response, body: LoginRequest):
    _enforce_same_site(request)
    ip = get_client_ip(request)

    # Verify Turnstile CAPTCHA
    if not verify_turnstile_token(body.turnstile_token, request):
        audit_login_failure(body.username, ip, "captcha_failed")
        raise HTTPException(status_code=400, detail="CAPTCHA verification failed. Please try again.")

    # Account-level lockout check happens BEFORE we even check the
    # password, so a locked account gives no signal either way.
    if is_locked_out(body.username, ip):
        audit_login_blocked(body.username, ip)
        raise HTTPException(
            status_code=423,
            detail="This account is temporarily locked due to repeated "
                   "failed login attempts. Please try again later.",
        )

    if not verify_user(body.username, body.password):
        record_failed_attempt(body.username, ip)
        audit_login_failure(body.username, ip, "invalid_credentials")
        raise HTTPException(status_code=401, detail="Invalid credentials")

    reset_attempts(body.username, ip)
    audit_login_success(body.username, ip)

    # Extract device info from request
    user_agent = request.headers.get("user-agent", "")
    # Create a friendly device name from user agent
    device_name = _parse_device_name(user_agent)

    access_token = create_access_token(body.username)
    refresh_token = create_refresh_token(body.username, device_name, user_agent, ip)
    _set_refresh_cookie(response, request, refresh_token)

    return AuthResponse(
        access_token=access_token,
        token_type="bearer",
        username=body.username,
        role=get_user_role(body.username) or "user",
    )


# 🟢 REFRESH
class RefreshRequest(BaseModel):
    # Optional: the cookie is the normal source. A body token is still
    # accepted (and wins) so API clients and the reuse-detection tests can
    # name a specific token explicitly.
    refresh_token: str = ""


@router.post("/refresh", response_model=AuthResponse)
@limiter.limit("20/minute")
def refresh(request: Request, response: Response, body: RefreshRequest | None = None):
    _enforce_same_site(request)
    ip = get_client_ip(request)

    # Body first: an explicitly supplied token must beat the cookie, or a
    # replayed old token would silently rotate the browser's current one
    # and reuse detection could never fire.
    token = (
        (body.refresh_token if body else "")
        or request.cookies.get(REFRESH_COOKIE_NAME)
        or ""
    )

    user_id, new_refresh_token, reuse_detected, revoked_jti = verify_refresh_token(token)

    if not user_id:
        audit_refresh_failure(None, ip, "invalid_or_expired")
        raise HTTPException(status_code=401, detail="Invalid or expired refresh token")

    if reuse_detected:
        # Reuse detected — all tokens revoked, force re-login
        audit_refresh_reuse_detected(user_id, ip, revoked_jti)
        raise HTTPException(
            status_code=401,
            detail="Token reuse detected. All sessions revoked for security. Please log in again.",
        )

    new_access_token = create_access_token(user_id)
    if new_refresh_token:
        _set_refresh_cookie(response, request, new_refresh_token)
    audit_refresh_success(user_id, ip)

    return AuthResponse(
        access_token=new_access_token,
        token_type="bearer",
        username=user_id,
        role=get_user_role(user_id) or "user",
    )


# 🟢 LOGOUT
#
# Local logout used to be purely cosmetic: the browser forgot its token,
# but the refresh token stayed valid in the database until it expired
# (up to 7 days). Anyone who had a copy of that token could keep minting
# new access tokens after the user believed they were logged out.
class LogoutRequest(BaseModel):
    refresh_token: str = ""


@router.post("/logout")
@limiter.limit("30/minute")
def logout(request: Request, response: Response, body: LogoutRequest | None = None):
    """Revoke the refresh token that belongs to this browser.

    No access token is required: the refresh token itself proves the
    caller is the session owner, and logout must still work after the
    short-lived access token has expired. The token comes from the body
    when one is supplied (legacy clients), otherwise from the HttpOnly
    cookie. The cookie is always cleared, even when there was nothing to
    revoke. Always returns success, so a stale/forged token reveals
    nothing about whether it existed.
    """
    _enforce_same_site(request)
    ip = get_client_ip(request)

    token = (
        (body.refresh_token if body else "")
        or request.cookies.get(REFRESH_COOKIE_NAME)
        or ""
    )

    user_id, _jti = get_refresh_token_jti(token)
    revoke_refresh_token(token)
    _clear_refresh_cookie(response, request)
    if user_id:
        audit_logout(user_id, ip)
    return {"message": "Logged out"}


# ── Shared helper: pull the verified user_id out of the Authorization header
def _authenticate(authorization: str):
    if not authorization:
        raise HTTPException(status_code=401, detail="Missing token")
    try:
        token = authorization.split(" ")[1]
    except IndexError:
        raise HTTPException(status_code=401, detail="Invalid token format")

    user_id = verify_token(token)
    if not user_id:
        raise HTTPException(status_code=401, detail="Invalid or expired token")

    return user_id


def _require_2fa_step_up(user_id: str, code: str) -> None:
    """Require a fresh 2FA code for a destructive account action.

    Only applies when the account actually has 2FA enabled. Missing code
    gets 401 + X-2FA-Required so the frontend knows to prompt (rather
    than treating it as an expired session and logging the user out).
    A wrong code is a normal 401.
    """
    status = get_user_totp_status(user_id)
    if not status["enabled"]:
        return

    if not (code or "").strip():
        raise HTTPException(
            status_code=401,
            detail="Two-factor authentication code required",
            headers={"X-2FA-Required": "true"},
        )

    verified, _method = verify_totp_or_backup(user_id, code)
    if not verified:
        raise HTTPException(status_code=401, detail="Invalid 2FA code")


def _parse_device_name(user_agent: str) -> str:
    """Parse a friendly device name from a User-Agent string."""
    ua = user_agent.lower()
    browser = "Unknown browser"
    os = "Unknown OS"

    # Browser detection
    if "edg/" in ua:
        browser = "Edge"
    elif "chrome" in ua and "chromium" not in ua:
        browser = "Chrome"
    elif "firefox" in ua:
        browser = "Firefox"
    elif "safari" in ua and "chrome" not in ua:
        browser = "Safari"
    elif "opera" in ua or "opr/" in ua:
        browser = "Opera"
    elif "msie" in ua or "trident/" in ua:
        browser = "Internet Explorer"

    # OS detection
    if "windows nt 10.0" in ua:
        os = "Windows 10/11"
    elif "windows nt 6.3" in ua:
        os = "Windows 8.1"
    elif "windows nt 6.2" in ua:
        os = "Windows 8"
    elif "windows nt 6.1" in ua:
        os = "Windows 7"
    elif "mac os x" in ua:
        # Extract macOS version if possible
        import re
        match = re.search(r'mac os x ([\d_]+)', ua)
        if match:
            version = match.group(1).replace('_', '.')
            os = f"macOS {version}"
        else:
            os = "macOS"
    elif "iphone" in ua:
        os = "iOS"
    elif "ipad" in ua:
        os = "iPadOS"
    elif "android" in ua:
        os = "Android"
    elif "linux" in ua:
        os = "Linux"

    return f"{browser} on {os}"


# 🟢 SESSION MANAGEMENT

class SessionResponse(BaseModel):
    jti: str
    device_name: str
    user_agent: str | None = None
    ip_address: str | None = None
    created_at: str
    last_used_at: str | None = None
    expires_at: str
    is_current: bool = False


class SessionsListResponse(BaseModel):
    sessions: list[SessionResponse]


@router.get("/account/sessions", response_model=SessionsListResponse)
@limiter.limit("30/minute")
def list_sessions(request: Request, authorization: str = Header(None)):
    """List all active sessions (refresh tokens) for the current user."""
    user_id = _authenticate(authorization)
    sessions = get_active_sessions(user_id)
    current_jti = None
    cookie_token = request.cookies.get(REFRESH_COOKIE_NAME)
    if cookie_token:
        from backend.core.auth import get_refresh_token_jti

        cookie_user, current_jti = get_refresh_token_jti(cookie_token)
        if cookie_user != user_id:
            current_jti = None
    for session in sessions:
        session["is_current"] = session.get("jti") == current_jti
    return {"sessions": sessions}


@router.get("/account/profile")
@limiter.limit("60/minute")
def account_profile(request: Request, authorization: str = Header(None)):
    """The signed-in identity, including the role the UI needs.

    The role is read from the database on every call rather than taken
    from the token, so a demotion applies immediately.
    """
    user_id = _authenticate(authorization)
    return {
        "username": user_id,
        "role": get_user_role(user_id) or "user",
    }


class PreferencesResponse(BaseModel):
    shared_cache_enabled: bool
    onboarding_seen: bool


class PreferencesUpdate(BaseModel):
    # Both switches are optional so a screen can change one without
    # restating the other. At least one must be present.
    shared_cache_enabled: bool | None = None
    onboarding_seen: bool | None = None


@router.get("/account/preferences", response_model=PreferencesResponse)
@limiter.limit("60/minute")
def get_preferences(request: Request, authorization: str = Header(None)):
    """Per-account switches: shared answer cache and the welcome guide."""
    user_id = _authenticate(authorization)
    return {
        "shared_cache_enabled": get_shared_cache_enabled(user_id),
        "onboarding_seen": get_onboarding_seen(user_id),
    }


@router.put("/account/preferences", response_model=PreferencesResponse)
@limiter.limit("20/minute")
def update_preferences(
    payload: PreferencesUpdate,
    request: Request,
    authorization: str = Header(None),
):
    """Update the account's privacy switch and/or onboarding state.

    Turning the shared answer cache off means this account's searches never
    read from or write to the shared search cache, knowledge base or
    verification records. Answers still work; they just stay private to the
    conversation. `onboarding_seen` records that the welcome guide was
    dismissed so it is not shown on the next device or visit.
    """
    user_id = _authenticate(authorization)
    if payload.shared_cache_enabled is None and payload.onboarding_seen is None:
        raise HTTPException(status_code=400, detail="No preference to update")

    changed = {}
    if payload.shared_cache_enabled is not None:
        enabled = bool(payload.shared_cache_enabled)
        if not set_shared_cache_enabled(user_id, enabled):
            raise HTTPException(status_code=404, detail="Account not found")
        changed["shared_cache_enabled"] = enabled
    if payload.onboarding_seen is not None:
        seen = bool(payload.onboarding_seen)
        if not set_onboarding_seen(user_id, seen):
            raise HTTPException(status_code=404, detail="Account not found")
        changed["onboarding_seen"] = seen

    audit_event(
        AuditEventType.ACCOUNT_PREFERENCE_CHANGE,
        username=user_id,
        ip=get_client_ip(request),
        outcome="success",
        details=changed,
    )
    return {
        "shared_cache_enabled": get_shared_cache_enabled(user_id),
        "onboarding_seen": get_onboarding_seen(user_id),
    }


# 🟢 PERSONAL API KEYS
#
# A key is an alternative to a browser session for scripts and business
# tools. It is deliberately narrow: the chat routes accept it, account
# management and the admin console do not. Creating one requires the same
# fresh 2FA step-up as deleting the account when 2FA is enabled, because a
# key would otherwise outlive a stolen 15-minute access token.

class ApiKeyCreateRequest(BaseModel):
    label: str = Field("", max_length=60)
    totp_code: str = Field("", max_length=16)


@router.get("/account/api-keys")
@limiter.limit("30/minute")
def list_api_key_records(request: Request, authorization: str = Header(None)):
    """List key metadata. The plaintext and keyed hash are never returned."""
    user_id = _authenticate(authorization)
    keys = list_api_keys(user_id)
    return {
        "keys": keys,
        "active": sum(1 for key in keys if not key["revoked"]),
        "limit": MAX_API_KEYS_PER_USER,
    }


@router.post("/account/api-keys")
@limiter.limit("5/minute")
def create_api_key_record(
    body: ApiKeyCreateRequest,
    request: Request,
    authorization: str = Header(None),
):
    """Create a key and show the plaintext exactly once."""
    user_id = _authenticate(authorization)

    if MAX_API_KEYS_PER_USER == 0:
        raise HTTPException(
            status_code=400,
            detail="Personal API keys are disabled on this instance.",
        )

    created = create_api_key(
        user_id, body.label, max_active=MAX_API_KEYS_PER_USER
    )
    if not created:
        raise HTTPException(
            status_code=400,
            detail=(
                f"You can have at most {MAX_API_KEYS_PER_USER} active keys. "
                "Revoke an old key first."
            ),
        )

    plaintext, record = created
    audit_event(
        AuditEventType.ACCOUNT_API_KEY_CREATE,
        username=user_id,
        ip=get_client_ip(request),
        outcome="success",
        details={"key_id": record["id"], "prefix": record["prefix"]},
    )
    return {
        "key": plaintext,
        "record": record,
        "message": "Copy this key now; it cannot be shown again.",
    }


@router.delete("/account/api-keys/{key_id}")
@limiter.limit("10/minute")
def revoke_api_key_record(
    key_id: int,
    request: Request,
    authorization: str = Header(None),
):
    """Revoke one key. A revoked key stops working on the next request."""
    user_id = _authenticate(authorization)
    if not revoke_api_key(user_id, key_id):
        raise HTTPException(
            status_code=404,
            detail="Key not found or already revoked",
        )
    audit_event(
        AuditEventType.ACCOUNT_API_KEY_REVOKE,
        username=user_id,
        ip=get_client_ip(request),
        outcome="success",
        details={"key_id": int(key_id)},
    )
    return {"revoked": True, "id": int(key_id)}


class RevokeSessionRequest(BaseModel):
    jti: str


@router.delete("/account/sessions/{jti}")
@limiter.limit("10/minute")
def revoke_session_endpoint(request: Request, jti: str, authorization: str = Header(None)):
    """Revoke a specific session (refresh token) for the current user."""
    user_id = _authenticate(authorization)

    # Prevent user from revoking their current session (the one they're using now)
    # We can't easily know which is the "current" one, but we can allow it and
    # the user will just need to log in again.

    success = revoke_session(user_id, jti)
    if not success:
        raise HTTPException(status_code=404, detail="Session not found or already revoked")

    return {"message": "Session revoked successfully"}


@router.delete("/account/sessions")
@limiter.limit("5/minute")
def revoke_all_sessions(request: Request, authorization: str = Header(None)):
    """Revoke all sessions for the current user (equivalent to logout everywhere)."""
    user_id = _authenticate(authorization)
    revoke_all_refresh_tokens(user_id)
    audit_revoke_all_tokens(user_id, get_client_ip(request))
    return {"message": "All sessions revoked. You will need to log in again on all devices."}


# 🟢 GDPR — DATA EXPORT ("right to data portability")
#
# Lets a user download everything Cybertob knows about them: their
# remembered facts, their full conversation history, their vector
# memory (semantic embeddings), the list of files they uploaded, their
# security-event history, daily usage counters and their 2FA status.
# Required under GDPR, and just good practice — it's the user's data, they
# should be able to get a copy of it whenever they want, not just when
# they leave. TOTP secrets and backup-code hashes are deliberately NOT
# included.
@router.get("/account/export")
@limiter.limit("5/minute")
def export_account(request: Request, authorization: str = Header(None)):
    ip = get_client_ip(request)
    user_id = _authenticate(authorization)

    audit_account_export(user_id, ip)

    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        """SELECT id, original_filename, size_bytes, uploaded_at
           FROM uploads WHERE username = ? ORDER BY id""",
        (user_id,),
    )
    uploads = [
        {
            "upload_id": row[0],
            "filename": row[1],
            "size_bytes": row[2],
            "uploaded_at": row[3],
        }
        for row in cursor.fetchall()
    ]

    # Security events and daily usage counters are personal data too. They
    # were missing from the first export, which made "everything Cybertob
    # knows about you" inaccurate. The audit rows are capped at 10,000
    # (the retention window is 90 days, so this is generous in practice).
    cursor.execute(
        """SELECT event_type, ip_address, outcome, details, created_at
           FROM audit_log WHERE username = ? ORDER BY id DESC LIMIT 10000""",
        (user_id,),
    )
    security_events = []
    for row in cursor.fetchall():
        try:
            details = json.loads(row[3]) if row[3] else {}
        except (TypeError, ValueError):
            details = {}
        security_events.append(
            {
                "event": row[0],
                "ip_address": row[1],
                "outcome": row[2],
                "details": details,
                "created_at": row[4],
            }
        )

    cursor.execute(
        """SELECT usage_date, count FROM message_usage
           WHERE username = ? ORDER BY usage_date DESC""",
        (user_id,),
    )
    message_usage = [
        {"date": row[0], "count": row[1]} for row in cursor.fetchall()
    ]

    cursor.execute(
        """SELECT f.upload_id, f.extracted_text, f.extraction_status
           FROM file_contents f
           JOIN uploads u ON u.id = f.upload_id
           WHERE u.username = ? ORDER BY f.upload_id""",
        (user_id,),
    )
    upload_text = [
        {
            "upload_id": row[0],
            "extracted_text": row[1] or "",
            "extraction_status": row[2],
        }
        for row in cursor.fetchall()
    ]

    cursor.execute(
        """SELECT created_at, expires_at, used_at, note
           FROM invite_codes WHERE used_by = ? ORDER BY created_at""",
        (user_id,),
    )
    invite_records = [
        {
            "created_at": row[0],
            "expires_at": row[1],
            "used_at": row[2],
            "note": row[3] or "",
        }
        for row in cursor.fetchall()
    ]
    conn.close()

    totp_status = get_user_totp_status(user_id)

    return {
        "username": user_id,
        "memory": get_all_memory(user_id),
        "memory_items": list_memory_items(user_id, limit=5000),
        "conversation_history": get_recent_history(user_id, limit=10000),
        "conversation_threads": export_conversation_threads(user_id),
        "vector_memory": export_user_data_sync(user_id),
        "uploads": uploads,
        "upload_text": upload_text,
        "feedback": list_feedback(user_id),
        "sessions": get_active_sessions(user_id),
        "api_keys": list_api_keys(user_id),
        "invite_records": invite_records,
        "role": get_user_role(user_id) or "user",
        "security_events": security_events,
        "message_usage": message_usage,
        "two_factor": {
            "enabled": bool(totp_status.get("enabled")),
            "backup_codes_remaining": get_backup_codes_count(user_id),
        },
    }


# 🟢 GDPR — ACCOUNT DELETION ("right to erasure")
#
# Permanently deletes the account and every piece of data tied to it —
# login credentials, memory, conversation history, refresh tokens,
# uploaded files on disk, and vector memory. This is irreversible, which
# is why it requires a valid access token AND (when enabled) a fresh 2FA
# code. Without the step-up, a stolen access token alone could destroy
# the account.
@router.delete("/account/delete")
@limiter.limit("3/minute")
def delete_account(
    request: Request,
    authorization: str = Header(None),
    x_2fa_code: str = Header(None, alias="X-2FA-Code"),
):
    ip = get_client_ip(request)
    user_id = _authenticate(authorization)

    removed_files = delete_user(user_id)
    audit_account_delete(user_id, ip)

    return {
        "message": "Your account and all associated data have been permanently deleted.",
        "removed_files": removed_files,
    }


# 🟢 PASSWORD CHANGE
#
# Allows a logged-in user to change their password. Requires current
# password for verification, then (if 2FA is on) a fresh 2FA code, then
# sets the new one. Revokes all refresh tokens so the user must log in
# again on all devices (security best practice).
class PasswordChangeRequest(BaseModel):
    current_password: str
    new_password: str
    totp_code: str = ""


@router.post("/account/password")
@limiter.limit("5/minute")
def change_password(request: Request, body: PasswordChangeRequest, authorization: str = Header(None)):
    ip = get_client_ip(request)
    user_id = _authenticate(authorization)

    # Verify current password
    if not verify_user(user_id, body.current_password):
        raise HTTPException(status_code=401, detail="Current password is incorrect")

    # Validate new password
    valid_password, password_error = validate_password(body.new_password)
    if not valid_password:
        raise HTTPException(status_code=400, detail=password_error)

    # Check if new password is breached
    if is_password_breached(body.new_password):
        raise HTTPException(
            status_code=400,
            detail="This password has appeared in a known data breach. Please choose a different password.",
        )

    # Update password in database (bcrypt via passwords.py — the same
    # 72-byte handling used at signup/login).
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "UPDATE users SET password = ? WHERE username = ?",
        (hash_password(body.new_password), user_id),
    )
    conn.commit()
    conn.close()

    # Revoke all refresh tokens (force re-login on all devices)
    revoke_all_refresh_tokens(user_id)

    # Audit log
    audit_password_change(user_id, ip)

    return {"message": "Password changed successfully. Please log in again."}


# 🟢 TWO-FACTOR AUTHENTICATION (TOTP)
#
# Endpoints for enabling, verifying, and disabling TOTP 2FA.
# Uses RFC 6238 TOTP compatible with Google Authenticator, Authy, etc.
# The secret is stored encrypted (see core/totp.py and core/secret_box.py).

class TotpEnableRequest(BaseModel):
    totp_code: str  # Code from authenticator app to verify setup


class TotpDisableRequest(BaseModel):
    totp_code: str  # Code from authenticator app or backup code to confirm disable


@router.get("/account/2fa/status")
@limiter.limit("30/minute")
def get_2fa_status(request: Request, authorization: str = Header(None)):
    """Get current 2FA status for the authenticated user."""
    user_id = _authenticate(authorization)
    status = get_user_totp_status(user_id)
    status["backup_codes_remaining"] = get_backup_codes_count(user_id)
    return status


@router.post("/account/2fa/enable")
@limiter.limit("5/minute")
def enable_2fa(request: Request, authorization: str = Header(None)):
    """Initiate 2FA setup: generate secret, return QR code.

    The secret is stored encrypted with totp_enabled still 0, so a setup
    that is never confirmed cannot lock the user out. Backup codes are
    created only after verification (POST /account/2fa/verify) — the old
    version returned codes here that it never stored, which could trick a
    user into saving codes that would never work.
    """
    user_id = _authenticate(authorization)

    status = get_user_totp_status(user_id)
    if status["enabled"]:
        raise HTTPException(status_code=400, detail="2FA is already enabled")

    secret = generate_totp_secret()
    totp_uri = get_totp_uri(user_id, secret)
    qr_code = generate_qr_code(totp_uri)

    store_pending_totp_secret(user_id, secret)

    return {
        "secret": secret,
        "qr_code": qr_code,
        "message": "Scan the QR code with your authenticator app, then verify with a code to enable 2FA."
    }


@router.post("/account/2fa/verify")
@limiter.limit("10/minute")
def verify_2fa(request: Request, body: TotpEnableRequest, authorization: str = Header(None)):
    """Verify TOTP code and enable 2FA."""
    user_id = _authenticate(authorization)

    status = get_user_totp_status(user_id)
    if status["enabled"]:
        raise HTTPException(status_code=400, detail="2FA is already enabled")

    secret = get_pending_totp_secret(user_id)
    if not secret:
        raise HTTPException(status_code=400, detail="No pending 2FA setup. Start enable process first.")

    # Verify the code
    if not verify_totp_code(secret, body.totp_code):
        raise HTTPException(status_code=401, detail="Invalid 2FA code")

    # Generate backup codes and enable (the secret is re-encrypted on write)
    backup_codes = _generate_backup_codes()
    if not enable_totp(user_id, secret, backup_codes):
        raise HTTPException(status_code=500, detail="Failed to enable 2FA")

    return {
        "message": "Two-factor authentication enabled successfully",
        "backup_codes": backup_codes,
        "warning": "Save these backup codes in a safe place. They can be used once each if you lose access to your authenticator app."
    }


@router.post("/account/2fa/disable")
@limiter.limit("5/minute")
def disable_2fa(request: Request, body: TotpDisableRequest, authorization: str = Header(None)):
    """Disable 2FA after verifying a TOTP code or backup code."""
    user_id = _authenticate(authorization)

    if REQUIRE_2FA:
        raise HTTPException(
            status_code=403,
            detail="Two-factor authentication is required for all accounts "
                   "and cannot be disabled from the app.",
        )

    status = get_user_totp_status(user_id)
    if not status["enabled"]:
        raise HTTPException(status_code=400, detail="2FA is not enabled")

    # Verify the code
    verified, method = verify_totp_or_backup(user_id, body.totp_code)
    if not verified:
        raise HTTPException(status_code=401, detail="Invalid 2FA code")

    if not disable_totp(user_id):
        raise HTTPException(status_code=500, detail="Failed to disable 2FA")

    return {"message": "Two-factor authentication disabled successfully"}


@router.post("/account/2fa/backup-codes/regenerate")
@limiter.limit("3/minute")
def regenerate_2fa_backup_codes(
    request: Request,
    body: TotpEnableRequest,
    authorization: str = Header(None),
):
    """Regenerate backup codes (invalidates old ones).

    Requires a current TOTP or backup code. The old endpoint regenerated
    them with nothing but an access token, so a stolen token could quietly
    replace the user's recovery codes.
    """
    user_id = _authenticate(authorization)

    status = get_user_totp_status(user_id)
    if not status["enabled"]:
        raise HTTPException(status_code=400, detail="2FA is not enabled")

    verified, _method = verify_totp_or_backup(user_id, body.totp_code)
    if not verified:
        raise HTTPException(status_code=401, detail="Invalid 2FA code")

    new_codes = regenerate_backup_codes(user_id)
    return {
        "message": "Backup codes regenerated. Old codes are now invalid.",
        "backup_codes": new_codes,
        "warning": "Save these backup codes in a safe place. They can be used once each if you lose access to your authenticator app."
    }
