"""First-login two-factor enrollment.

These two endpoints are the only thing an enrollment token can call.
They let an invited user finish setting up TOTP by themselves instead of
waiting for the owner to run scripts/enroll_2fa.py on the laptop.

Security notes:
* The start endpoint never issues a session. It only creates a pending
  TOTP secret and returns the QR code.
* The verify endpoint enables TOTP, claims the code's time-step so the
  same code cannot be replayed at /login, and only then mints the normal
  access token + HttpOnly refresh cookie.
* An enrollment token is rejected by every other route (it is not an
  access token), and it stops working the moment 2FA is enabled.
"""

from fastapi import APIRouter, Header, HTTPException, Request, Response
from pydantic import BaseModel

from backend.core.client_ip import get_client_ip
from backend.core.audit import audit_login_success
from backend.core.auth import create_access_token, create_refresh_token
from backend.core.users import get_user_role
from backend.core.enrollment import verify_enrollment_token
from backend.core.logger import log
from backend.core.totp import (
    _generate_backup_codes,
    enable_totp,
    generate_qr_code,
    generate_totp_secret,
    get_pending_totp_secret,
    get_totp_uri,
    get_user_totp_status,
    store_pending_totp_secret,
    verify_totp_code,
    verify_totp_or_backup,
)
from backend.routes.auth import (
    _parse_device_name,
    _set_refresh_cookie,
    limiter,
)

router = APIRouter()


class EnrollmentVerifyRequest(BaseModel):
    totp_code: str = ""


def _enrollment_user(authorization: str) -> str:
    """Resolve the Authorization header to a username via an enroll token."""
    if not authorization:
        raise HTTPException(status_code=401, detail="Missing enrollment token")
    parts = authorization.split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise HTTPException(status_code=401, detail="Invalid enrollment token format")

    user_id = verify_enrollment_token(parts[1])
    if not user_id:
        raise HTTPException(
            status_code=401,
            detail="This 2FA setup link has expired. Please log in again.",
        )
    return user_id


@router.post("/login/enroll/start")
@limiter.limit("5/minute")
def start_enrollment(request: Request, authorization: str = Header(None)):
    """Create a pending TOTP secret and return its QR code.

    Calling this twice simply replaces the previous pending secret; it
    cannot touch an account that already has 2FA enabled.
    """
    user_id = _enrollment_user(authorization)

    status = get_user_totp_status(user_id)
    if status["enabled"]:
        raise HTTPException(status_code=400, detail="2FA is already enabled")

    secret = generate_totp_secret()
    qr_code = generate_qr_code(get_totp_uri(user_id, secret))
    store_pending_totp_secret(user_id, secret)

    log(f"2FA enrollment started for {user_id}", level="info")
    return {
        "username": user_id,
        "secret": secret,
        "qr_code": qr_code,
        "message": (
            "Scan the QR code with your authenticator app, then enter the "
            "6-digit code it shows."
        ),
    }


@router.post("/login/enroll/verify")
@limiter.limit("10/minute")
def verify_enrollment(
    request: Request,
    response: Response,
    body: EnrollmentVerifyRequest,
    authorization: str = Header(None),
):
    """Confirm the code, enable 2FA, and start the first real session."""
    user_id = _enrollment_user(authorization)

    status = get_user_totp_status(user_id)
    if status["enabled"]:
        raise HTTPException(status_code=400, detail="2FA is already enabled")

    secret = get_pending_totp_secret(user_id)
    if not secret:
        raise HTTPException(
            status_code=400,
            detail="No 2FA setup is in progress. Start the setup again.",
        )

    if not verify_totp_code(secret, body.totp_code):
        raise HTTPException(status_code=401, detail="Invalid 2FA code")

    backup_codes = _generate_backup_codes()
    if not enable_totp(user_id, secret, backup_codes):
        raise HTTPException(status_code=500, detail="Failed to enable 2FA")

    # enable_totp() resets last_totp_counter. Claim the code we just
    # verified so it cannot be replayed at /login inside the same
    # 30-second window. If another request somehow used it first, stop:
    # 2FA IS enabled now, but this request must not also get a session.
    claimed, _method = verify_totp_or_backup(user_id, body.totp_code)
    if not claimed:
        raise HTTPException(
            status_code=401,
            detail="That code was just used. Please log in with a fresh code.",
        )

    ip = get_client_ip(request)
    user_agent = request.headers.get("user-agent", "")
    access_token = create_access_token(user_id)
    refresh_token = create_refresh_token(
        user_id,
        _parse_device_name(user_agent),
        user_agent,
        ip,
    )
    _set_refresh_cookie(response, request, refresh_token)
    audit_login_success(user_id, ip, method="2fa_enroll")

    return {
        "access_token": access_token,
        "token_type": "bearer",
        "username": user_id,
        "role": get_user_role(user_id) or "user",
        "backup_codes": backup_codes,
        "message": "Two-factor authentication is on. Save your backup codes.",
    }
