"""Short-lived tokens for first-login 2FA enrollment.

An account that has a password but no TOTP secret cannot receive a normal
session while REQUIRE_2FA is on. Instead, /login proves the password and
returns one of these tokens. It is accepted ONLY by the two enrollment
endpoints in routes/enrollment.py; verify_token() rejects it everywhere
else because its type is "enroll", not "access".

Why this exists: before self-service enrollment, every invited beta user
had to wait for the owner to run scripts/enroll_2fa.py on the laptop
before they could log in at all. That does not scale to 15-20 people.

The token is deliberately short-lived and single-purpose. It carries no
refresh token and cannot be exchanged for one until TOTP is actually
enabled and a valid code has been verified.
"""

from datetime import datetime, timedelta, timezone

import jwt

from backend.core.config import ALGORITHM, SECRET_KEY

# Long enough to scan a QR code and type a code, short enough that a
# stolen token is not a durable credential.
ENROLLMENT_TOKEN_EXPIRE_MINUTES = 10

_TOKEN_TYPE = "enroll"


def create_enrollment_token(user_id: str) -> str:
    """Create a token that may only be used for 2FA enrollment."""
    expire = datetime.now(timezone.utc) + timedelta(
        minutes=ENROLLMENT_TOKEN_EXPIRE_MINUTES
    )
    payload = {
        "user_id": user_id,
        "type": _TOKEN_TYPE,
        "exp": expire,
    }
    return jwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)


def verify_enrollment_token(token: str):
    """Return the username for a valid enrollment token, else None.

    Expired, tampered, wrong-algorithm and wrong-type tokens all look the
    same to the caller: "not a valid enrollment token".
    """
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
    except jwt.PyJWTError:
        return None

    if payload.get("type") != _TOKEN_TYPE:
        return None

    return payload.get("user_id")
