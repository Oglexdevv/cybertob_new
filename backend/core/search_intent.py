# Searching when the question is unmistakably about current events.
#
# A 7B local model sometimes forgets to call `search_web`, and on a cold
# start its first call can use up the whole answer budget. Both failures
# end with an outdated or empty answer to a question that the web can
# answer. For a small, deliberately narrow set of whole-message patterns
# we run the search before the model speaks, hand it the passages, and
# take search out of its tool list for that turn.
#
# The rules are anchored on purpose (the project's old lesson: a bare
# "in" substring check hijacked unrelated essays). A question must look
# like news, concern a place or topic, not be about the user's own files
# or life, and a year (if present) must be recent. Everything else falls
# through to the model and its normal tool calling.
#
# On top of the anchored patterns there is a BROAD fallback: if the
# message contains a current-events topic keyword (stock market, crypto,
# news, ...) or a recency word (recently, latest, now, today, ...), we
# search anyway, using the user's own words as the query. This is what
# makes search feel natural instead of keyword-triggered: "Man I was
# wondering what happened recently with the stock market?" searches even
# though it matches no anchored pattern.

import re
from typing import Optional, Tuple

_MAX_SUBJECT_WORDS = 12

# Possessives and everyday attachments mean this is not a news question.
_EXCLUDED = re.compile(
    r"\b(?:my|our|your|his|her|their|me|you|"
    r"files?|documents?|uploads?|pdf|code|scripts?|projects?|apps?|"
    r"servers?|databases?|chats?|conversations?|stor(?:y|ies)|books?|"
    r"movies?|films?|games?|dreams?|life|relationship|"
    r"meetings?|chapters?|paragraphs?|lectures?|lessons?|classes?|"
    r"exams?|tests?|matches?|episodes?|videos?|articles?)\b",
    re.IGNORECASE,
)

_YEAR_RE = re.compile(r"\b(1[0-9]{3}|20[0-9]{2})\b")

# Words that, on their own, make a short question a current-events one.
_CURRENT_TOPICS = re.compile(
    r"\b(?:stock\s*market|stocks?|shares?|crypto(?:currency)?|bitcoin|"
    r"ethereum|forex|nasdaq|dow|s&p|indices|inflation|interest\s*rates?|"
    r"elections?|politics|news|headlines?|scores?|standings|weather|"
    r"prices?|rates?|earnings|ipo|recession|gdp|unemployment|nvidia|"
    r"apple|microsoft|google|amazon|tesla|meta|openai|ai|tech|technology)\b",
    re.IGNORECASE,
)

_HISTORICAL = re.compile(
    r"\b(?:world\s*war|history|ancient|medieval|renaissance|century|"
    r"decade|victorian|byzantine|roman\s*empire)\b",
    re.IGNORECASE,
)

# Trigger words the user can say to force a search. The rest of the
# message becomes the query.
_SEARCH_TRIGGER = re.compile(
    r"\b(?:search|look\s*up|google|find\s*out|check\s*online|"
    r"search\s*the\s*web|search\s*for|look\s*it\s*up)\b",
    re.IGNORECASE,
)

# (pattern, time_sensitive). time_sensitive=True asks SearXNG for the last
# week, which is right for "latest news" and wrong for "in 2026".
_PATTERNS = [
    (
        re.compile(
            r"^what(?:'s| is)?\s+(?:happening|going on)\s+in\s+"
            r"(?P<subject>.+?)\s*[?!.]*$",
            re.IGNORECASE,
        ),
        True,
    ),
    (
        re.compile(
            r"^what(?:'s| is)?\s+happening\s+with\s+"
            r"(?P<subject>.+?)\s*[?!.]*$",
            re.IGNORECASE,
        ),
        True,
    ),
    (
        re.compile(
            r"^what\s+happened\s+in\s+(?P<subject>.+?)\s*[?!.]*$",
            re.IGNORECASE,
        ),
        False,
    ),
    (
        re.compile(
            r"^what\s+happened\s+with\s+(?P<subject>.+?)\s*[?!.]*$",
            re.IGNORECASE,
        ),
        False,
    ),
    (
        re.compile(
            r"^(?:what(?:'s| is)?\s+the\s+)?(?:latest|recent|current)\s+"
            r"(?:news|events?|updates?)\s+(?:about|on|in|from|for)\s+"
            r"(?P<subject>.+?)\s*[?!.]*$",
            re.IGNORECASE,
        ),
        True,
    ),
    (
        re.compile(
            r"^(?:latest|recent|current)\s+(?P<subject>.+?)\s*[?!.]*$",
            re.IGNORECASE,
        ),
        True,
    ),
    (
        re.compile(
            r"^(?:news|updates?)\s+(?:about|on|in|from|for)\s+"
            r"(?P<subject>.+?)\s*[?!.]*$",
            re.IGNORECASE,
        ),
        True,
    ),
    (
        re.compile(
            r"^(?P<subject>.+?)\s+(?:news|update|updates)\s*[?!.]*$",
            re.IGNORECASE,
        ),
        True,
    ),
    (
        re.compile(
            r"^tell\s+me\s+(?:about|what\s+happened\s+in)\s+"
            r"(?P<subject>.+?)(?:\s+(?:today|recently|now|right\s*now))?\s*[?!.]*$",
            re.IGNORECASE,
        ),
        False,
    ),
    (
        re.compile(
            r"^tell\s+me\s+(?:about|what\s+happened\s+in)\s+"
            r"(?P<subject>.+?\s+(?:in|during)\s+20(?:2[4-9]|3[0-9]))\s*[?!.]*$",
            re.IGNORECASE,
        ),
        False,
    ),
    (
        re.compile(
            r"^how(?:'s| is)\s+(?P<subject>.+?)\s+doing\s*[?!.]*$",
            re.IGNORECASE,
        ),
        True,
    ),
    (
        re.compile(
            r"^how\s+are\s+(?P<subject>.+?)\s+doing\s*[?!.]*$",
            re.IGNORECASE,
        ),
        True,
    ),
    (
        re.compile(
            r"^what\s+are\s+(?P<subject>.+?)\s+doing\s*[?!.]*$",
            re.IGNORECASE,
        ),
        True,
    ),
    (
        re.compile(
            r"^is\s+(?P<subject>.+?)\s+(?:up|down|rising|falling)\s*(?:today|now|recently)?\s*[?!.]*$",
            re.IGNORECASE,
        ),
        True,
    ),
    (
        re.compile(
            r"^(?P<subject>.+?)\s+today\s*[?!.]*$",
            re.IGNORECASE,
        ),
        True,
    ),
]

# Words that make an otherwise-neutral question clearly about "now".
_IMMEDIATE = re.compile(
    r"\b(?:latest|recent|recently|lately|currently|current|now|today|tonight|"
    r"this week|this month|this year|these days|nowadays|"
    r"news|happening|going on|update|updates|doing|just)\b",
    re.IGNORECASE,
)

# Filler words stripped when extracting a query from a natural sentence.
_FILLER = re.compile(
    r"\b(?:i|me|my|you|your|we|us|our|he|she|it|they|them|their|"
    r"was|were|am|are|is|be|been|being|have|has|had|do|does|did|"
    r"will|would|could|should|can|may|might|shall|"
    r"a|an|the|of|in|on|at|to|for|with|by|from|as|into|through|about|"
    r"and|or|but|if|then|so|because|while|when|where|how|what|which|who|"
    r"that|this|these|those|it's|its|there|here|"
    r"man|well|hey|hi|hello|please|thanks|thank|just|really|very|any|some|"
    r"wondering|wondered|curious|thinking|thought|"
    r"happened|happening|recently|lately)\b",
    re.IGNORECASE,
)


def _clean_subject(subject: str) -> str:
    text = " ".join((subject or "").split()).strip(" .,!?:;")
    text = re.sub(r"^(?:the|a|an)\s+", "", text, flags=re.IGNORECASE)
    return text.strip()


def _is_shareable_subject(subject: str) -> bool:
    if not subject:
        return False
    if len(subject.split()) > _MAX_SUBJECT_WORDS:
        return False
    if _EXCLUDED.search(subject):
        return False
    years = [int(year) for year in _YEAR_RE.findall(subject)]
    if years and max(years) < 2024:
        return False
    if _HISTORICAL.search(subject) and not years:
        return False
    return True


def _extract_query(message: str) -> str:
    """Pull the meaningful words out of a natural sentence."""
    cleaned = _FILLER.sub(" ", message)
    cleaned = re.sub(r"[^\w\s]", " ", cleaned)
    words = [w for w in cleaned.split() if len(w) >= 2]
    return " ".join(words).strip()


def detect_current_events_query(message: str) -> Optional[Tuple[str, bool]]:
    """Return (search query, time_sensitive) for clear news questions.

    Returns None for everything else, including historical dates, the
    user's own files or life, and long sentences that merely mention a
    place or year.
    """
    if not message:
        return None

    text = " ".join(message.split())

    # Explicit "search" request: the user's words are the query.
    trigger_match = _SEARCH_TRIGGER.search(text)
    if trigger_match and len(text.split()) >= 2:
        query = _SEARCH_TRIGGER.sub("", text).strip(" .,!?:;")
        query = " ".join(query.split())
        if len(query.split()) >= 1 and len(query) >= 3:
            sensitive = bool(_IMMEDIATE.search(text))
            return query, sensitive

    # Anchored patterns first (cleaner queries).
    for pattern, sensitive in _PATTERNS:
        match = pattern.match(text)
        if not match:
            continue

        subject = _clean_subject(match.group("subject"))
        if not _is_shareable_subject(subject):
            continue

        if "tell" in pattern.pattern:
            is_proper = bool(subject) and subject[0].isupper()
            recent_year = any(int(y) >= 2024 for y in _YEAR_RE.findall(subject))
            if _HISTORICAL.search(subject) and not recent_year:
                continue
            if not (
                _CURRENT_TOPICS.search(subject)
                or recent_year
                or len(subject.split()) >= 2
                or is_proper
            ):
                continue

        query = subject
        if sensitive and "news" not in query.lower():
            query = f"{query} news"

        return query, bool(sensitive or _IMMEDIATE.search(text))

    # Broad fallback: if the message contains a current-events topic or a
    # recency word, search using the user's own words. This is what makes
    # search feel natural instead of keyword-triggered.
    has_topic = bool(_CURRENT_TOPICS.search(text))
    has_recency = bool(_IMMEDIATE.search(text))
    if not (has_topic or has_recency):
        return None

    # Exclude personal/file questions unless a strong topic is present.
    if _EXCLUDED.search(text) and not has_topic:
        return None

    # Historical without recency: skip.
    if _HISTORICAL.search(text) and not has_recency:
        return None

    query = _extract_query(text)
    if len(query) < 3:
        return None

    return query, has_recency