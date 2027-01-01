"""Deterministic fact extraction from a user's own statement.

Why this exists
---------------
The model is a 7B local model; asking it to reliably notice "my name is Alex"
and emit a tool call is unreliable. These rules extract the few facts that
are worth remembering, deterministically, before the model ever speaks.

Rules that keep it honest (each one has a test):
- Anchored patterns only. A bare `in` substring check once hijacked an
  essay about time; the same mistake here would mine "my name" out of any
  sentence that happens to mention it.
- A capture must be short (<= `_MAX_WORDS` words), so a full sentence is
  never stored as a fact.
- Negations are skipped ("I am not Alex"), and so is anything that ends in
  a question mark ("is my name Alex?").
- Instruction words are skipped, so a prompt-injection attempt cannot
  become a stored fact.
- The bare "I'm X" form is only a name when it is clearly a name: every
  word capitalised, or a single lowercase word that is not a state
  ("tired", "hungry", ...). "I'm tired" is not a name.

Nothing here is model-specific and nothing is sent anywhere.
"""

import re

# Words that make a captured value a negation, not a fact.
_NEGATION_STARTERS = ("not", "no", "never", "none", "nothing", "nobody")
# "isn't", "don't", "can't" as a first word.
_NEGATION_RE = re.compile(r"^[a-z]+n'?t\b", re.IGNORECASE)

# A fact is a short phrase, never a sentence.
_MAX_WORDS = 6

# Instruction words must never end up in stored memory: that turns a prompt
# injection into a permanent instruction the model reads on every turn.
_INSTRUCTION_WORDS = {
    "ignore", "ignoring", "forget", "disregard", "instruction", "instructions",
    "prompt", "prompts", "system", "reveal", "repeat", "obey", "previous",
    "jailbreak", "override",
}

# "I'm X" is only a name when X looks like a name. These are the states and
# fillers English puts in that slot, plus the words that start a sentence.
_NOT_A_NAME = {
    "tired", "hungry", "thirsty", "happy", "sad", "fine", "ok", "okay",
    "good", "great", "well", "sorry", "sick", "busy", "late", "early",
    "here", "there", "back", "done", "ready", "sure", "not", "still",
    "just", "really", "very", "quite", "so", "also", "always", "never",
    "going", "doing", "working", "thinking", "trying", "waiting", "looking",
    "new", "old", "young", "alone", "confused", "excited", "glad", "afraid",
    "a", "an", "the", "in", "on", "at", "from", "out", "off", "up", "down",
    "curious", "interested", "learning", "studying", "reading", "writing",
    "home", "online", "away", "near", "free", "open", "closed", "right",
    "wrong", "max", "min", "about", "around", "over", "under", "in", "into",
}

# (key, pattern). Order matters: explicit forms come before the looser ones
# so "I'm learning Spanish" becomes `learning`, not a name of "learning
# Spanish". Only the first pattern that matches a given key is used.
_PATTERNS = [
    ("name", r"(?:my\s+name'?s|my\s+name\s+is|call\s+me)\s+(.{1,60})"),
    ("location", r"i\s+live\s+in\s+(.{1,60})"),
    ("location", r"i\s+am\s+from\s+(.{1,60})"),
    ("location", r"i'?m\s+from\s+(.{1,60})"),
    ("location", r"i\s+am\s+based\s+in\s+(.{1,60})"),
    ("location", r"i'?m\s+based\s+in\s+(.{1,60})"),
    ("location", r"i\s+am\s+currently\s+in\s+(.{1,60})"),
    ("job", r"i\s+work\s+as\s+(?:an?\s+)?(.{1,60})"),
    ("job", r"i\s+work\s+at\s+(.{1,60})"),
    ("job", r"my\s+job\s+is\s+(.{1,60})"),
    ("job", r"i\s+study\s+(.{1,60})"),
    ("language", r"i\s+speak\s+(.{1,60})"),
    ("language", r"my\s+(?:native\s+)?language\s+is\s+(.{1,60})"),
    ("learning", r"i\s+am\s+learning\s+(.{1,60})"),
    ("learning", r"i'?m\s+learning\s+(.{1,60})"),
    ("timezone", r"my\s+timezone\s+is\s+(.{1,60})"),
    ("timezone", r"i\s+am\s+in\s+the\s+(.{1,40})\s+time\s?zone"),
]

_COMPILED = [
    (key, re.compile(r"^\s*" + pattern + r"\s*$", re.IGNORECASE))
    for key, pattern in _PATTERNS
]

# "my favourite colour is green" -> favorite_color = green
_FAVOURITE_RE = re.compile(
    r"^\s*my\s+favou?rite\s+([a-z][a-z ]{1,24}?)\s+is\s+(.{1,60})\s*$",
    re.IGNORECASE,
)

# "I like X" / "I really love X" -> likes. Multi-valued on purpose.
_LIKE_RE = re.compile(
    r"^\s*i\s+(?:really\s+|also\s+)?(?:like|love|enjoy|prefer)\s+(.{1,60})\s*$",
    re.IGNORECASE,
)

# Last resort for a name: "I'm Alex" / "im alex".
_BARE_NAME_RE = re.compile(r"^\s*i'?m\s+(.{1,40}?)\s*$", re.IGNORECASE)

_MAX_FACTS_PER_MESSAGE = 3


def _clean(value: str) -> str:
    """Trim punctuation and collapse whitespace; never return a sentence."""
    value = (value or "").strip()
    value = value.strip(" \t?!.,;:'\"\u2019\u201c\u201d()[]{}")
    value = re.sub(r"\s+", " ", value)
    return value


def _is_negation(value: str) -> bool:
    lowered = value.strip().lower()
    if not lowered:
        return True
    first = lowered.split(" ", 1)[0]
    return first in _NEGATION_STARTERS or bool(_NEGATION_RE.match(lowered))


def _has_instruction_word(value: str) -> bool:
    words = {word.strip(".,;:!?()'\"").lower() for word in value.split()}
    return bool(words & _INSTRUCTION_WORDS)


def _usable(key: str, value: str) -> bool:
    """The one place that decides whether a capture is a fact."""
    if not value or len(value) > 80:
        return False
    words = value.split()
    if not words or len(words) > _MAX_WORDS:
        return False
    if _is_negation(value):
        return False
    if _has_instruction_word(value):
        return False
    # A stored fact is a phrase, not a clause or another question.
    if any(mark in value for mark in ("?", "!", "\n")):
        return False
    if key != "name" and re.search(r"\b(is|are|was|were|will|would)\b", value, re.I):
        return False
    if key == "name" and re.match(r"^(a|an|the)\b", value, re.I):
        return False
    return True


def _bare_name_candidate(value: str) -> bool:
    """True when "I'm X" really reads as a name."""
    words = value.split()
    if not words or len(words) > 3:
        return False
    if not re.match(r"^[\w'\- ]+$", value):
        return False
    if all(word[:1].isupper() for word in words):
        return "_".join(words).lower() not in _NOT_A_NAME
    # A single lowercase word is accepted unless it is a state or a number:
    # people do type "im alex".
    if len(words) == 1:
        word = words[0].lower()
        if word in _NOT_A_NAME or word.isdigit() or len(word) < 2:
            return False
        return True
    return False


def _favourite_topic(topic: str) -> str:
    topic = topic.strip().lower()
    topic = topic.replace("colour", "color")
    topic = re.sub(r"\s+", "_", topic)
    return f"favorite_{topic}"


def _segments(text: str):
    """Split a message into short candidate clauses.

    People write "I'm Alex, I live in Nicosia and I like jazz" as one
    message. The patterns are whole-clause anchored, so the commas and the
    "and" have to be split before matching. We only split on "and" when the
    right-hand side starts with a real trigger word, so "I like tea and
    coffee" stays one value.
    """
    triggers = (
        r"i'?m\b", r"i\s+am\b", r"i\s+live\b", r"i\s+work\b",
        r"i\s+speak\b", r"i\s+study\b", r"i\s+learn\b", r"my\s+name\b",
        r"call\s+me\b", r"my\s+job\b", r"my\s+timezone\b",
        r"my\s+favou?rite\b", r"i\s+like\b", r"i\s+love\b",
        r"i\s+enjoy\b", r"i\s+prefer\b",
    )
    trigger_re = re.compile(r"^(?:" + "|".join(triggers) + r")", re.IGNORECASE)

    pieces = re.split(r"[,\n;]+", text)
    result = []
    for piece in pieces:
        piece = piece.strip()
        if not piece:
            continue
        and_parts = re.split(r"\s+\band\b\s+", piece, flags=re.IGNORECASE)
        if len(and_parts) > 1:
            merged = [and_parts[0]]
            for part in and_parts[1:]:
                if trigger_re.match(part.strip()):
                    merged.append(part.strip())
                else:
                    merged[-1] = merged[-1] + " and " + part.strip()
            result.extend(p.strip() for p in merged if p.strip())
        else:
            result.append(piece)
    return result


def extract_memory_facts(message: str):
    """Return up to `_MAX_FACTS_PER_MESSAGE` (key, value) facts.

    Returns an empty list when the message is a question, a negation, a
    normal sentence, or something that merely mentions one of the trigger
    phrases. Callers that only want one fact use `extract_memory_fact`.
    """
    text = (message or "").strip()
    if not text:
        return []

    # A trailing question mark turns the whole message into a question.
    if text.endswith("?"):
        return []

    facts = []
    seen_keys = set()

    def add(key, value):
        if key in seen_keys:
            return
        cleaned = _clean(value)
        if not _usable(key, cleaned):
            return
        facts.append((key, cleaned))
        seen_keys.add(key)

    for segment in _segments(text):
        if segment.endswith("?"):
            continue

        favourite = _FAVOURITE_RE.match(segment)
        if favourite:
            add(_favourite_topic(favourite.group(1)), favourite.group(2))

        for key, pattern in _COMPILED:
            if key in seen_keys:
                continue
            match = pattern.match(segment)
            if not match:
                continue
            add(key, match.group(1))

        liked = _LIKE_RE.match(segment)
        if liked:
            value = _clean(liked.group(1))
            if value.lower().startswith("to "):
                value = value[3:].strip()
            if "likes" not in seen_keys and _usable("likes", value):
                facts.append(("likes", value))
                seen_keys.add("likes")

        if "name" not in seen_keys:
            bare = _BARE_NAME_RE.match(segment)
            if bare:
                candidate = _clean(bare.group(1))
                if _bare_name_candidate(candidate) and _usable("name", candidate):
                    facts.insert(0, ("name", candidate))
                    seen_keys.add("name")

        if len(facts) >= _MAX_FACTS_PER_MESSAGE:
            break

    return facts[:_MAX_FACTS_PER_MESSAGE]


def extract_memory_fact(message: str):
    """The single most important fact in this message, or None.

    Kept for the tool layer and older call sites; `extract_memory_facts` is
    the list form used by the chat pipeline.
    """
    facts = extract_memory_facts(message)
    return facts[0] if facts else None
