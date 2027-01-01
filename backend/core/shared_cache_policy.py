"""Decide whether a query may touch the shared search caches.

The shared search cache and the shared knowledge base make repeat
questions instant for everyone, but they are not linked to an account.
That is only acceptable while nothing in them can identify the person
who asked, so this module is deliberately conservative: a query that
looks personal is answered normally, but it never reads from or writes
to a shared cache. It stays in that person's own conversation.

The same rule protects a user who turned the shared cache off in
Settings: their searches bypass both caches entirely.

Detection is pattern based, not perfect. That is why the filter errs
towards "personal": a shared-cache hit is a convenience, while a leaked
sentence about someone's address or account is a privacy incident.
"""

import re

# First-person phrasing is the strongest practical signal that a query
# carries personal context. It covers "my", "our", "I am", "I need",
# "remind me" and "what did I ask". Generic third-person questions
# ("what is the capital of France", "best laptop for programming") pass.
_PERSONAL_PATTERN = re.compile(
    r"\b(?:"
    r"my|mine|myself|our|ours|"
    r"i'm|i've|i'd|i'll|"
    r"i\s+(?:am|have|was|were|will|need|want|live|work|feel|think|"
    r"believe|know|remember|forgot|asked|said)|"
    r"remind\s+me|"
    r"remember\s+that|"
    r"what\s+did\s+i|"
    r"who\s+am\s+i"
    r")\b",
    re.IGNORECASE,
)

# Direct identifiers: an email address or a long digit run (phone,
# account, card, order number). A date like 2026-11-17 has only eight
# digits and does not match.
_EMAIL_PATTERN = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_LONG_NUMBER_PATTERN = re.compile(r"\b\d{10,}\b")


def is_shareable_query(query: str) -> bool:
    """True only when this question is safe for a shared, account-less cache."""
    text = (query or "").strip()
    if not text:
        return False
    if _PERSONAL_PATTERN.search(text):
        return False
    if _EMAIL_PATTERN.search(text):
        return False
    if _LONG_NUMBER_PATTERN.search(text):
        return False
    return True
