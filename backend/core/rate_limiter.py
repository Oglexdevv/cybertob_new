# 🧠 PER-USER RATE LIMITER (Token Bucket with Burst Support)
#
# The auth routes are rate-limited per IP address (via slowapi). But
# /chat is different: it's called by an already-logged-in user, and we
# want to limit per ACCOUNT, not per IP — otherwise many users behind
# the same office/university/carrier-grade NAT IP would all share one
# limit, and one leaked token could still hammer the server from a
# different IP than usual.
#
# This implements a token bucket algorithm:
# - Each user has a bucket with `burst` capacity (max tokens)
# - Tokens refill at `rate_per_minute / 60` tokens per second
# - Each request consumes 1 token
# - If bucket is empty, request is rejected
# - This allows short bursts up to `burst` size, then enforces sustained rate
#
# It's intentionally simple — fine for a beta with one server process. If
# Cybertob ever runs across multiple server processes/machines, this should
# move to Redis so all processes share the same counters.

import time
from collections import defaultdict
from backend.core.config import (
    CHAT_RATE_LIMIT_PER_MINUTE,
    CHAT_RATE_LIMIT_BURST,
    UPLOAD_RATE_LIMIT_PER_MINUTE,
    UPLOAD_LIST_RATE_LIMIT_PER_MINUTE,
    UPLOAD_DOWNLOAD_RATE_LIMIT_PER_MINUTE,
    UPLOAD_DELETE_RATE_LIMIT_PER_MINUTE,
    UPLOAD_RATE_LIMIT_BURST,
    UPLOAD_LIST_RATE_LIMIT_BURST,
    UPLOAD_DOWNLOAD_RATE_LIMIT_BURST,
    UPLOAD_DELETE_RATE_LIMIT_BURST,
)

# Token bucket state: {user_id: {"tokens": float, "last_refill": float}}
_chat_buckets = defaultdict(lambda: {"tokens": CHAT_RATE_LIMIT_BURST, "last_refill": time.time()})
_upload_buckets = defaultdict(lambda: {"tokens": UPLOAD_RATE_LIMIT_BURST, "last_refill": time.time()})
_upload_list_buckets = defaultdict(lambda: {"tokens": UPLOAD_LIST_RATE_LIMIT_BURST, "last_refill": time.time()})
_upload_download_buckets = defaultdict(lambda: {"tokens": UPLOAD_DOWNLOAD_RATE_LIMIT_BURST, "last_refill": time.time()})
_upload_delete_buckets = defaultdict(lambda: {"tokens": UPLOAD_DELETE_RATE_LIMIT_BURST, "last_refill": time.time()})


def _refill_bucket(bucket: dict, rate_per_minute: int, burst: int) -> float:
    """Refill bucket based on time elapsed. Returns current token count."""
    now = time.time()
    elapsed = now - bucket["last_refill"]
    # Refill rate: tokens per second
    refill_rate = rate_per_minute / 60.0
    bucket["tokens"] = min(burst, bucket["tokens"] + elapsed * refill_rate)
    bucket["last_refill"] = now
    return bucket["tokens"]


def check_chat_rate_limit(user_id: str) -> bool:
    """Returns True if the request is allowed, False if the user has hit
    their limit. Uses token bucket with burst allowance."""
    bucket = _chat_buckets[user_id]
    tokens = _refill_bucket(bucket, CHAT_RATE_LIMIT_PER_MINUTE, CHAT_RATE_LIMIT_BURST)

    if tokens >= 1.0:
        bucket["tokens"] -= 1.0
        return True
    return False


def _check_upload_limit(user_id: str, rate_per_minute: int, burst: int, storage: dict) -> bool:
    """Generic token bucket check for upload operations."""
    bucket = storage[user_id]
    tokens = _refill_bucket(bucket, rate_per_minute, burst)

    if tokens >= 1.0:
        bucket["tokens"] -= 1.0
        return True
    return False


def check_upload_rate_limit(user_id: str) -> bool:
    """Check rate limit for file uploads (POST /upload)."""
    return _check_upload_limit(user_id, UPLOAD_RATE_LIMIT_PER_MINUTE, UPLOAD_RATE_LIMIT_BURST, _upload_buckets)


def check_upload_list_rate_limit(user_id: str) -> bool:
    """Check rate limit for listing uploads (GET /uploads)."""
    return _check_upload_limit(user_id, UPLOAD_LIST_RATE_LIMIT_PER_MINUTE, UPLOAD_LIST_RATE_LIMIT_BURST, _upload_list_buckets)


def check_upload_download_rate_limit(user_id: str) -> bool:
    """Check rate limit for downloading uploads (GET /uploads/{id})."""
    return _check_upload_limit(user_id, UPLOAD_DOWNLOAD_RATE_LIMIT_PER_MINUTE, UPLOAD_DOWNLOAD_RATE_LIMIT_BURST, _upload_download_buckets)


def check_upload_delete_rate_limit(user_id: str) -> bool:
    """Check rate limit for deleting uploads (DELETE /uploads/{id})."""
    return _check_upload_limit(user_id, UPLOAD_DELETE_RATE_LIMIT_PER_MINUTE, UPLOAD_DELETE_RATE_LIMIT_BURST, _upload_delete_buckets)