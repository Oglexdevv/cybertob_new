# 🧠 Rate limiting is turned OFF globally in conftest.py (see the comment
# there) so it doesn't interfere with the rest of the test suite sharing
# one fake test IP. This file explicitly re-enables it just long enough
# to prove the limiter itself actually works, then turns it back off.

from backend.routes.auth import limiter


def test_signup_rate_limit_kicks_in(client):
    limiter.enabled = True
    try:
        responses = [
            client.post("/signup", json={"username": f"ratelimit{i}", "password": "a_valid_password_123"})
            for i in range(7)
        ]
        status_codes = [r.status_code for r in responses]
        # First 5 should go through (or fail validation normally); by the
        # 6th/7th, the 5-per-minute signup limit should return 429.
        assert 429 in status_codes
    finally:
        limiter.enabled = False
