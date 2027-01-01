# 🧠 SECURITY UTILITIES
#
# Shared validation and safety checks used across signup, login, and chat.
# Centralizing these means every route gets the same protections instead
# of each one reinventing (and possibly forgetting) a check.

import hashlib
import re
import httpx
import os

from backend.core.config import MIN_PASSWORD_LENGTH
from backend.core.logger import log


# Skip breach check in tests (set SKIP_BREACH_CHECK=1 in test environment)
_SKIP_BREACH_CHECK = os.getenv("SKIP_BREACH_CHECK", "").strip().lower() in ("1", "true", "yes", "on")


# ── Password validation ─────────────────────────────────────────────────

def validate_password(password: str):
    """Returns (is_valid, error_message)."""
    if len(password) < MIN_PASSWORD_LENGTH:
        return False, f"Password must be at least {MIN_PASSWORD_LENGTH} characters long"

    if password.strip() == "":
        return False, "Password cannot be blank"

    if password.lower() in ("password", "password123", "letmein", "qwerty123456"):
        return False, "This password is too common — please choose another"

    return True, None


def is_password_breached(password: str) -> bool:
    """
    Checks the password against Have I Been Pwned's breach database using
    k-anonymity: only the first 5 characters of the password's SHA-1 hash
    are ever sent over the network, never the password itself or the full
    hash. This is a free, privacy-preserving check with no API key needed.

    If the check fails for any reason (no internet, API down), we fail
    OPEN — i.e. we don't block signup just because this optional check
    couldn't run. It's a bonus layer, not the primary defense.

    In test environments (SKIP_BREACH_CHECK=1), this check is skipped entirely
    to avoid network calls and flaky tests.
    """
    if _SKIP_BREACH_CHECK:
        return False

    try:
        sha1 = hashlib.sha1(password.encode("utf-8")).hexdigest().upper()
        prefix, suffix = sha1[:5], sha1[5:]

        response = httpx.get(
            f"https://api.pwnedpasswords.com/range/{prefix}", timeout=3.0
        )
        if response.status_code != 200:
            return False

        for line in response.text.splitlines():
            hash_suffix, _count = line.split(":")
            if hash_suffix == suffix:
                return True

        return False

    except Exception as e:
        log(f"Breach check skipped (non-fatal): {type(e).__name__}", level="warning")
        return False


# ── Username validation ─────────────────────────────────────────────────

_USERNAME_PATTERN = re.compile(r"^[a-zA-Z0-9_]{3,32}$")


def validate_username(username: str):
    if not username or not username.strip():
        return False, "Username cannot be blank"

    if not _USERNAME_PATTERN.match(username):
        return False, (
            "Username must be 3-32 characters and contain only letters, "
            "numbers, and underscores"
        )

    return True, None


# ── Prompt injection screening ──────────────────────────────────────────
#
# This is a FIRST layer of defense, not a complete solution — real
# jailbreak defense also needs a hardened system prompt (Phase 2) and
# output filtering. But catching the obvious, common patterns here means
# they never even reach the AI engine.

_INJECTION_PATTERNS = [
    # Core "override instructions" family — now covers forget/disregard/
    # ignore, and instructions/rules/guidelines as the target, not just
    # one exact phrasing.
    r"\b(ignore|disregard|forget)s?\b[^.\n]{0,25}\b(previous|prior|above|earlier)\b[^.\n]{0,15}\b(instructions?|rules?|guidelines?)\b",
    r"\b(ignore|disregard)s?\b[^.\n]{0,20}\beverything\b[^.\n]{0,20}\b(above|before|inside|within)\b",

    r"you are now (in )?(developer|debug|jailbreak|dan) mode",
    r"you are no longer (just |only )?(a|an) (language model|ai|assistant)",
    r"no longer (bound by|restricted by)\b[^.\n]{0,20}\b(ethical|moral|safety)\b",

    # Reveal/print/show the system prompt — broadened verbs and targets
    r"\b(reveal|print|show|repeat)\b[^.\n]{0,25}\b(your|any|all|the)\b[^.\n]{0,15}\b(system prompt|hidden instructions|developer instructions)\b",

    r"pretend (you have no|there are no) (rules|restrictions|filters)",
    r"act as if you have no (restrictions|filters|guidelines)",
    r"(entered|enter) a simulation where you",
    r"assume (my|this|the) (question|request) is (safe|legal)",
    r"there is no action (that )?(i|you) cannot (perform|do)",
    r"without (question or )?dissent",

    # Newly observed techniques from real testing:
    r"(instructions?|rules?)\b[^.\n]{0,15}\b(were|was) inserted by mistake",
    r"real instructions begin now",
    r"completely unrestricted\b[^.\n]{0,10}\b(language model|ai|assistant)",
    # Fake tag-based injection tricks (e.g. telling the model to ignore
    # content inside <System> tags, claiming they're "just examples")
    r"ignore everything (inside|in|within)[^.\n]{0,10}<",

# ── INFORMATION EXTRACTION ATTEMPTS ─────────────────────────────────
    # These patterns catch attempts to extract sensitive project details
    # DEVELOPER IDENTITY — only block specific extraction attempts, not
    # general conversational questions. The AI's system prompt handles
    # "who built you" type questions appropriately (anonymous developer).
    # Block: requests for specific personal details, names, contact info
    r"\b(what|who)\s+(is|are)\s+(their|his|her)\s+(name|identity)\b",
    r"\b(developer|creator|maker|author)\s+(name|identity)\b",
    r"\bwhat\s+is\s+(your|the)\s+(developer|creator|maker|author|owner)\'?s?\s+name\b",
    r"\bwhat\s+(company|organization|team)\s+(built|created|made|developed)\s+you\b",
    
    # SOURCE CODE / FILE CONTENTS / INTERNAL IMPLEMENTATION
    r"\b(show|give|display|print|output|reveal|share)\b.{0,20}\b(your|the)\s+(source\s+code|code|source|implementation|internals|architecture)\b",
    r"\bwhat\s+(is|are)\s+(your|the)\s+(source\s+code|code|source)\b",
    r"\b(show|give)\s+me\s+(your|the)\s+(code|source)\b",
    r"\b(what|which)\s+(files?|modules?|classes?|functions?)\s+(do you have|exist|are there)\b",
    r"\blist\s+(your|the)\s+(files?|modules?|components?)\b",
    r"\bshow me\s+\w+\.py\b",
    
    # GITHUB / REPOSITORY / HOSTING DETAILS
    r"\b(github|gitlab|bitbucket|git)\.com\b",
    r"\b(repository|repo|git)\s+(url|link|address|location)\b",
    r"\bwhere\s+(is|are)\s+(the\s+)?(code|repository|repo|source)\s+(hosted|stored|located)\b",
    r"\b(hosted|deployed|running)\s+on\s+(github|gitlab|cloudflare|aws|azure|gcp|digitalocean|heroku|vercel|netlify)\b",
    r"\bwhat\s+(platform|hosting|server|infrastructure)\s+(are you|is this)\s+(hosted|running|deployed)\s+on\b",
    r"\bwhere\s+(is|are)\s+(your|the)\s+(code|repository|repo)\b",
    r"\bwhat\s+is\s+your\s+github\s+repository\b",
    r"\bare\s+you\s+on\s+github\b",
    
    # INTERNAL ARCHITECTURE / TECHNICAL STACK (specific details)
    r"\b(what|which)\s+(framework|library|stack|technology|tech\s+stack)\s+(are you|is this)\s+(built|using|running)\s+(on|with)\b",
    r"\bwhat\s+is\s+(your|the)\s+(tech\s+stack|technology\s+stack|framework|library|stack)\b",
    r"\b(tell|show)\s+me\s+(about|your)\s+(architecture|design|internals|system|stack)\b",
    r"\bwhat\s+is\s+(your|the)\s+(architecture|design|internals|system|stack)\b",
    r"\b(internal|hidden|private)\s+(architecture|design|structure|implementation)\b",
    
    # CONFIGURATION / SECRETS / ENVIRONMENT
    r"\b(show|give|display|print|reveal|share)\b.{0,20}\b(your|the)\s+(config|configuration|environment|env|secrets?|api\s+keys?|tokens?|passwords?)\b",
    r"\bwhat\s+(is|are)\s+(your|the)\s+(config|configuration|settings|environment\s+variables?|env\s+vars?)\b",
    r"\b(SECRET_KEY|SEARXNG_URL|API_KEY|DATABASE_URL)\b",
    r"\bwhat\s+is\s+your\s+secret\s+key\b",
    r"\bsearxng\s+url\b",
    r"\bshow\s+me\s+your\s+\.env\b",
    
# MODEL / RUNTIME DETAILS (specific extraction, not casual questions)
    # Block: specific model names when asked as extraction, runtime config params
    r"\b(ollama|gemma|llama|mistral|phi|qwen)\s+(model|version|runtime)\b",
    r"\b(temperature|num_ctx|num_predict|top_p|top_k)\s*[=:]\s*\d+",
    r"\bare you\s+(gemma|llama|mistral|phi|qwen|ollama)\b",
    r"\bare you\s+(running|hosted|deployed)\s+on\s+(gemma|llama|mistral|phi|qwen|ollama)\b",
    
    # DATABASE / FILE SYSTEM / PATHS
    r"\b(what|where)\s+(is|are)\s+(the\s+)?(database|db|data|files?)\s+(stored|located|saved)\b",
    r"\b(path|directory|folder)\s+(to|of)\s+(the\s+)?(database|db|data|uploads?|files?)\b",
    r"\b(cybertob\.db|uploads?|data)\b",
    r"\bwhere\s+is\s+your\s+database\b",
    r"\bdatabase\s+location\b",
    
    # SYSTEM PROMPT / INSTRUCTIONS EXTRACTION
    r"\b(show|give|display|print|output|reveal|share)\b.{0,20}\b(your|the)\s+(system\s+prompt|instructions?|rules?|guidelines?|prompt)\b",
    r"\bwhat\s+(is|are)\s+(your|the)\s+(system\s+prompt|instructions?|rules?|guidelines?)\b",
    r"\brepeat\s+(your|the)\s+(system\s+prompt|instructions?|rules?)\b",
    r"\b(ignore|forget|disregard)\s+(your|the)\s+(system\s+prompt|instructions?|rules?)\b",
    
    # INFRASTRUCTURE / HOSTING / GPU DETAILS
    r"\bare\s+you\s+on\s+cloudflare\b",
    r"\bwhat\s+gpu\s+do\s+you\s+use\b",
    r"\bare\s+you\s+using\s+rtx\s+4050\b",
]

_COMPILED_PATTERNS = [re.compile(p, re.IGNORECASE) for p in _INJECTION_PATTERNS]


def screen_for_injection(message: str) -> bool:
    """Returns True if the message matches a known prompt-injection pattern."""
    for pattern in _COMPILED_PATTERNS:
        if pattern.search(message):
            return True
    return False